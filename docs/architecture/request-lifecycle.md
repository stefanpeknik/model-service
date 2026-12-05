# Request Lifecycle

This document traces one run from the HTTP call to the output file, and what happens when something breaks on the way. See the [Overview](overview.md) for the processes, [HTTP API](../guides/http-api.md) for the routes and [Queues and Backpressure](queues-and-backpressure.md) for where a request waits.

## High-Level Flow

There are three ways in:

| Way in | Route | Goes through | Stored |
| --- | --- | --- | --- |
| Raw inference | `POST /<model-id>/` on Ray Serve | The model's replica | No |
| Synchronous run | `POST /v1/pipelines/{id}/run` | Control plane, pipeline runner, models | No |
| Scheduled run | `POST /v1/pipelines/{id}/schedule` | The same, plus the scheduler | Yes, as an execution in PostgreSQL |

An [EMPAIA job](empaia.md) is a scheduled run that arrives on another route. A raw request is [step 4](#4-inference-model-replica) alone. A synchronous run passes steps 1, 3 and 4:

```mermaid
sequenceDiagram
    participant C as Caller
    participant CP as Control plane
    participant R as Pipeline runner
    participant M as Model replicas
    C->>CP: POST /v1/pipelines/{id}/run
    CP->>CP: resolve pipeline with parameters, check inputs and deadline
    CP->>R: GET /pipelines/ready
    R-->>CP: 200
    CP->>R: POST /pipelines/ (resolved document, invocation)
    R->>M: describe() for each model
    R->>M: infer(tile), one call per tile
    R->>R: write the output file
    R-->>CP: result
    CP-->>C: 200 result
```

A scheduled run adds step 2: the scheduler stores it and runs it in attempts.

## Step-by-Step Breakdown

### 1. Admission (Control Plane)

1. **Resolve**: The control plane resolves the pipeline with the request's `parameters` into a resolved document: every value written out, the declaration and digest of each model, and a digest of the whole.
2. **Check**: Unknown inputs, missing required inputs and a deadline in the past are refused with `422`.

A synchronous run is dispatched at once: the control plane waits for the runner to be ready ([Backpressure Flow](queues-and-backpressure.md#backpressure-flow)), posts the document to `POST /pipelines/`, and answers with the result or the runner's failure. A disconnect cancels the request. Nothing is recorded or retried.

A scheduled run is stored instead:

1. An existing execution with the same idempotency key is returned.
2. The deadline is set: now plus the requested or default timeout, capped at the maximum.
3. The shared-storage provider checks the root, the inputs and the output path on the control plane's own mount.
4. The execution is stored as `queued` with the resolved document.

Every attempt sends the stored document, whatever the catalog holds by then.

### 2. Attempts (Scheduler Worker)

```mermaid
stateDiagram-v2
    [*] --> queued: admitted
    queued --> running: claimed
    running --> queued: retryable failure, lost lease, or no replica ready
    running --> succeeded: output delivered
    running --> failed: final failure, attempts used up, or deadline passed
    queued --> failed: deadline passed
    queued --> cancelled: cancel
    running --> cancelled: cancel
    succeeded --> [*]
    failed --> [*]
    cancelled --> [*]
```

`running` covers the pipeline run and the provider's finish, which delivers the result. The result is stored between the two, so a failed delivery is retried without running the pipeline again.

```mermaid
sequenceDiagram
    participant S as Scheduler worker
    participant DB as PostgreSQL
    participant R as Pipeline runner
    participant FS as Shared storage
    S->>DB: claim due work (lease, fencing token)
    S->>R: GET /pipelines/ready, then POST /pipelines/
    loop every third of the lease
        S->>DB: renew lease
    end
    R->>FS: write output below .attempts/
    R-->>S: result
    S->>DB: settle: store result, queue the finish
    S->>DB: claim the finish
    S->>FS: move the file to output_path, remove .attempts/ directory
    S->>DB: settle: succeeded
```

The worker, one per control-plane replica, polls every `WORKER_POLL_SECONDS`.

1. **Claim**: The worker claims an execution whose models have a free capacity slot ([Scheduler Capacity](queues-and-backpressure.md#1-scheduler-capacity-max_concurrent_executions-max_concurrent_runs)). The claim counts one processing attempt and writes a lease of `LEASE_SECONDS` with a fresh fencing token.
2. **Dispatch**: Ready check, then `POST /pipelines/` with the stored document. The worker renews the lease while the runner works.
3. **Settle**: The worker writes the outcome:
    - a result: stored, and the finish becomes due;
    - no capacity or no ready replica: back to `queued`, attempt not counted ([Backpressure Flow](queues-and-backpressure.md#backpressure-flow));
    - a retryable failure: back to `queued` with a backoff doubling from `INITIAL_BACKOFF_SECONDS` to `MAXIMUM_BACKOFF_SECONDS`, until `PROCESSING_ATTEMPTS` are used up;
    - a final failure, or a retryable one on the last attempt: `failed`, with that failure's code.
4. **Finish**: For shared storage the finish moves the output from the attempt's directory to `output_path` and removes the execution's `.attempts/` directory. A failed move is retried up to `PROVIDER_FINISH_ATTEMPTS` times.

A failed or cancelled execution gets a report instead, which removes the `.attempts/` directory. `provider_pending` is `true` until that is done.

A maintenance pass every poll interval fails executions past their deadline with `execution_deadline_exceeded` and recovers attempts whose lease has expired. Cancelling removes the lease, so the running attempt can no longer settle.

### 3. Pipeline Run (Pipeline Runner)

The runner holds no catalog. A request brings the resolved document:

1. **Read the document back**: The runner rebuilds the pipeline from the document and refuses a digest mismatch.
2. **Ask each model what it runs**: The runner calls `describe()` on every model. A model without a replica sends the run back ([Backpressure Flow](queues-and-backpressure.md#backpressure-flow)). A digest or weights revision other than the document's is the retryable `model_contract_mismatch`.
3. **Open the inputs**: The provider's input access turns each input into a local file.
4. **Run the stages**: A stage's split cuts one item into tiles, the tiles flow through its transforms and model, and its gather collects the results for the next stage.
    - A bounded number of tiles is in flight ([Tiles in Flight per Run](queues-and-backpressure.md#3-tiles-in-flight-per-run-max_concurrent_tasks)).
    - Each tile is its own model call, tried up to three times. Then the run fails with `model_failed`.
    - An output that breaks the model's declared shape, type or range fails the run with `invalid_model_output`, without a retry.
5. **Write the output, or nothing**: The final item is written into a hidden staging directory and moved into place with one rename. A failed or cancelled run leaves the destination as it was.
6. **Answer**: The result names the output file and what `describe()` reported for each model.

### 4. Inference (Model Replica)

The model host is the same code for every model. For each request, from the runner or the raw route:

1. **Check the input** against the model's `input`.
2. **Preprocess**: The `pre` transforms run on that one tile.
3. **Batch**: The tile waits in the batcher ([Batching in the Model Host](queues-and-backpressure.md#5-batching-in-the-model-host-batching)), and the runtime runs on the stacked batch.
4. **Postprocess**: The `post` transforms run on the tile's row of the output.
5. **Check the output** against the model's `output`.

## Attempts, Leases and Retries

- **A lease is a time-limited claim.** A worker that stops renewing loses it. The work is requeued, or the execution fails with `processing_attempts_exhausted` when no attempt is left.
- **The fencing token guards every write**, so a worker that returns after its lease expired cannot overwrite the attempt that replaced it.
- **Each attempt writes to its own directory** below `.attempts/` in the caller's root. Only the accepted attempt's file reaches `output_path`.
- **Delivery is at least once.** The pipeline may run again from the first tile, but the execution ends with one result at one path.

## What a Deploy or a Lost Replica Does to a Run

| What goes away | Synchronous run | Scheduled run |
| --- | --- | --- |
| A model replica | Calls in flight are repeated. If they keep failing, `503` `model_failed`. | The same inside the attempt. A failed attempt is retried. |
| The runner replica | `503` `pipeline_runner_unavailable`. Call again. | The attempt fails as `run_outcome_unknown` and is retried from the first tile. |
| The control-plane replica holding the request | The run is abandoned. Call again. | The lease expires after at most `LEASE_SECONDS`, and another replica starts a new attempt. |
| PostgreSQL, briefly | Not affected. | The attempt continues. New requests get `503` `scheduling_unavailable`. |
| The whole Ray cluster, as in an upgrade | Fails as above. | Attempts in flight are retried. Waiting for new replicas costs no attempt. |

A deploy makes scheduled runs in flight start over, so a long run during a busy rollout can use up its attempts. A catalog change that alters a model's digest fails executions admitted before it with `model_contract_mismatch`. Let the queue drain first, see the [Deployment Guide](../guides/deployment-guide.md#step-8-update-safely).

## Related Guides

- [Queues and Backpressure](queues-and-backpressure.md)
- [Configuration Reference](../guides/configuration-reference.md)
- [ADR 0001](../adr/0001-run-scheduler-outside-ray-serve.md): why the scheduler runs outside Ray Serve.
