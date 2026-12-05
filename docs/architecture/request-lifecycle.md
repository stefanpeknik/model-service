# Request Lifecycle

This page follows one run from the HTTP call to the output file: what each
process does, in which order, and what happens when something breaks on the
way. The processes are introduced in the [Overview](overview.md), the routes
in [HTTP API](../guides/http-api.md).

## The three ways in

| Way in | Route | Goes through | Stored |
| --- | --- | --- | --- |
| Raw inference | `POST /<model-id>/` on Ray Serve | The model's replica only | No |
| Synchronous run | `POST /v1/pipelines/{id}/run` | Control plane, pipeline runner, models | No |
| Scheduled run | `POST /v1/pipelines/{id}/schedule` | Control plane and its scheduler, pipeline runner, models | Yes, as an execution in PostgreSQL |

An EMPAIA job is a scheduled run that arrives on another route and reads its
inputs from EMPAIA instead of shared storage. Everything on this page after
admission applies to it too. [EMPAIA Integration](empaia.md) covers the
differences.

A raw request is the short case: the model replica checks the tile, runs it
and answers. [Inside a model replica](#inside-a-model-replica) below is its
whole lifecycle.

## A synchronous run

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

1. **Resolve.** The control plane looks the pipeline up in its catalog and
   resolves it with the request's `parameters`. Resolving reloads the
   pipeline with those values, so every check a catalog file passes at load
   time runs on what this run will use. The outcome is a resolved document:
   the pipeline with every value written out, the declaration and digest of
   each model it calls, and a digest of the whole.
2. **Check.** Inputs the pipeline does not read, missing required inputs and
   a deadline in the past are refused with `422` before anything is sent.
3. **Wait for the runner.** The control plane asks the runner
   `GET /pipelines/ready` and waits up to `RUNNER_READY_SECONDS` (60) for a
   `200`. The request also makes Ray start a runner replica if none is
   running. No answer in time is a `429` to the caller.
4. **Dispatch.** The control plane posts the resolved document and the
   invocation to `POST /pipelines/`, with the time left until the deadline as
   the timeout.
5. **Run.** The runner does the work, see
   [Inside the pipeline runner](#inside-the-pipeline-runner).
6. **Answer.** The caller gets the result, or the runner's failure mapped to
   a status. If the caller disconnects first, the control plane cancels the
   request.

The control plane keeps no record of a synchronous run and never retries it.

## A scheduled run

### Admission

`POST /v1/pipelines/{id}/schedule` does the following before it answers:

1. A pipeline that is not deployed is a `404`. Then the idempotency key and
   a fingerprint of the request (pipeline, body, timeout) identify the
   submission. If an execution with that key exists, it is returned and
   nothing else happens. The same key with another fingerprint is a `409`.
2. The deadline is set: now plus the requested timeout, capped at the
   maximum, or plus the default.
3. The shared-storage provider checks the request on the control plane's own
   mount of the storage: the root is allowed, each input is an existing file
   below it, and the output path is neither an input nor a directory.
4. The pipeline is resolved with the request's parameters, as for a
   synchronous run.
5. The execution is stored as `queued`, with the resolved document, its
   digest, the invocation and the deadline.

Every attempt later sends the stored document, whatever the catalog holds by
then. A catalog change after admission does not alter what the execution
computes, and a pipeline removed from the catalog still finishes.

### Statuses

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

`running` covers two pieces of work in a row: processing, which is the
pipeline run itself, and the provider's finish, which delivers the result.
The run's result is stored between the two, so a failed delivery is retried
without running the pipeline again.

### One attempt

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

Each control-plane replica runs one scheduler worker. It polls every
`WORKER_POLL_SECONDS` for work that is due and runs up to
`MAX_CONCURRENT_EXECUTIONS` attempts at once.

1. **Claim.** The worker claims an execution whose time has come and whose
   models have a free capacity slot, see
   [Queues and Backpressure](queues-and-backpressure.md#scheduler-capacity).
   The claim counts one processing attempt, sets the status to `running` and
   writes a lease of `LEASE_SECONDS` with a fresh fencing token.
2. **Dispatch.** As for a synchronous run: ready check, then
   `POST /pipelines/` with the stored document. The request also carries the
   attempt's token and the execution ID, which appears in the runner's log
   lines.
3. **Renew.** While the runner works, the worker renews the lease every third
   of its duration.
4. **Settle.** The worker writes the outcome:
    - a result: stored, and the finish becomes due at once;
    - the runner was not ready or a model had no replica: back to `queued`
      with a backoff, and the attempt is not counted;
    - a retryable failure: back to `queued` with a backoff that doubles from
      `INITIAL_BACKOFF_SECONDS` up to `MAXIMUM_BACKOFF_SECONDS`, until
      `PROCESSING_ATTEMPTS` attempts are used up;
    - a final failure, or a retryable one on the last attempt: `failed`, with
      that failure's code.
5. **Finish.** For a shared-storage run the finish moves the output from the
   attempt's directory to the requested `output_path` and removes the
   execution's `.attempts/` directory with whatever failed attempts left
   there. Then the execution is `succeeded`. A failed move is retried up to
   `PROVIDER_FINISH_ATTEMPTS` times.

A failed or cancelled execution gets one more piece of work, a report. For
shared storage the report removes the execution's `.attempts/` directory.
The execution shows `provider_pending: true` until that is done.

### Deadline and cancellation

A maintenance pass runs every poll interval. It fails executions whose
deadline has passed with `execution_deadline_exceeded` and recovers attempts
whose lease has expired.

Cancelling writes `cancelled` and removes the lease in one transaction, so
the running attempt can no longer settle. The control-plane replica that got
the request also cancels its own call to the runner. An attempt running on
another replica stops at its next lease renewal.

## Inside the pipeline runner

One Serve application, `pipeline-runner`, runs every pipeline. It holds no
catalog. A request brings the resolved document, and the runner does this, in
order, all within the deadline:

1. **Read the document back.** The runner rebuilds the pipeline from the
   document with the same loader code as the catalog and compares digests. A
   document that was altered, or that resolves to another digest with the
   runner's components, is refused.
2. **Ask each model what it runs.** The runner calls `describe()` on every
   model the pipeline names and waits up to `model_wait_seconds` (60) for
   each.
    - No answer in time means the model has no replica yet. The runner
      answers `429` `model_not_ready`, and a scheduled run goes back to the
      queue without spending an attempt.
    - A digest that differs from the document's, or weights other than the
      revision the model file pins, is `model_contract_mismatch`. It is
      retryable, since Ray may still be rolling out the catalog the run was
      admitted with.
3. **Open the inputs.** The provider's input access turns each named input
   into a local file and says where the output goes. For shared storage the
   root must lie within the runner's allowed roots, and the same path checks
   run again here.
4. **Run the stages.** The pipeline is cut into stages at its gathers. A
   stage starts from one item, which is the slide for the first stage. Its
   split cuts the item into tiles, the tiles flow through the stage's
   transforms and model, and its gather collects the results into one item
   for the next stage.
    - A bounded number of tiles is in flight at once, see
      [Queues and Backpressure](queues-and-backpressure.md#tiles-in-flight-per-run).
    - Each tile is its own call to the model. A failed call is repeated, up
      to three calls in all. After that the run fails with `model_failed`.
    - Every output is checked against the model's declared shape, type and
      range. A wrong one fails the run with `invalid_model_output`, without a
      retry.
    - Results reach the gather in the split's order, so two runs of the same
      document on the same slide gather in the same order.
5. **Write the output, or nothing.** The final item is written in its data
   format into a hidden staging directory next to the destination and moved
   into place with one rename. The staging directory is removed afterwards
   whether the run succeeded or not. A failed or cancelled run leaves the
   destination as it was.
6. **Answer.** The result names the output file with its media type, and for
   each model the digest, weights revision and execution providers that
   `describe()` reported in step 2.

Progress is the share of tiles done across the stages. The runner logs it
once a minute and passes it to the provider at most every ten seconds.
EMPAIA shows it on the job. The `/v1` API does not expose it.

## Inside a model replica

Every model runs the same host code. For each request, whether it comes from
the runner or from the raw route:

1. The value is checked against the model's `input`: dtype and shape.
2. The `pre` transforms run on that one tile.
3. The tile waits in the batcher. A batch leaves when it holds
   `batching.max_size` tiles or `batching.wait_s` after its first tile
   arrived. The runtime runs on the stacked batch.
4. The tile's row of the output is checked against what the first `post`
   transform takes, and the `post` transforms run on it.
5. The result is checked against the model's `output`: exact shape,
   `float32`, finite values, and the declared `range` if there is one.

Transforms run one tile at a time, so a tile's result does not depend on the
batch it travelled in. The checks in steps 4 and 5 run on every request. A
model that returns logits where probabilities were declared fails on its
first batch instead of producing a plausible heatmap.

## Attempts, leases and retries

- **A lease is a time-limited claim.** A worker that stops renewing, because
  its process died or lost the database for a whole lease, loses the claim.
  The next maintenance pass on any replica puts the work back in the queue,
  or fails the execution with `processing_attempts_exhausted` when no attempt
  is left.
- **The fencing token guards every write.** Each claim gets a new token, and
  a settlement, renewal or cancellation check compares it. A worker that
  comes back after its lease expired cannot overwrite the attempt that
  replaced it.
- **Each attempt writes to its own directory.** A scheduled shared-storage
  attempt writes below `.attempts/<execution directory>/<hash of the
  attempt's token>/` in the caller's root. Only the accepted attempt's file
  is moved to `output_path`, so two attempts of one execution never write the
  same file.
- **Delivery is at least once.** After a lost worker or an unknown outcome,
  the pipeline may run again from the first tile although an earlier attempt
  got far or even finished. The execution still ends with one result at one
  path.
- **Retries have three levels.** One model call is tried three times inside
  the runner. A processing attempt is retried by the scheduler up to
  `PROCESSING_ATTEMPTS`. The finish is retried up to
  `PROVIDER_FINISH_ATTEMPTS`. Waiting for a replica is not a retry and has no
  limit but the deadline.

## What a deploy or a lost replica does to a run

| What goes away | Synchronous run | Scheduled run |
| --- | --- | --- |
| A model replica | Calls in flight fail and are repeated. If they keep failing, `503` `model_failed`. | The same inside the attempt. A failed attempt is retried by the scheduler. |
| The runner replica | `503` `pipeline_runner_unavailable`: the outcome is unknown. Call again. | The attempt fails as `run_outcome_unknown` and is retried from the first tile. |
| The control-plane replica holding the request | The connection drops and the run is abandoned. Call again. | The lease expires after at most `LEASE_SECONDS`, and another replica takes the execution over as a new attempt. |
| PostgreSQL, for a short time | Not affected. | The running attempt continues. Renewal and settlement are retried for up to one lease. New requests get `503` `scheduling_unavailable`. |
| The whole Ray cluster, as when an upgrade makes KubeRay replace it | Fails as above. | Attempts in flight fail and are retried. Waiting for the new runner and model replicas costs no attempt. |

Two things follow for operators. A deploy does not lose scheduled runs, but
it makes the ones in flight start over, so a long run during a busy rollout
can use up its attempts. And a catalog change that alters a model's digest
fails executions admitted before it with `model_contract_mismatch` once the
new replica answers, because they still carry the old digest. Let the queue
drain before such a change. The
[Deployment Guide](../guides/deployment-guide.md) has the procedure.

The runner compares digests once, before the first stage. A model redeployed
in the middle of a run can therefore answer some tiles with the old version
and some with the new one.

## Next

- [Queues and Backpressure](queues-and-backpressure.md): where a request
  waits or is refused, and the setting for each place.
- [Configuration Reference](../guides/configuration-reference.md): the
  settings named on this page.
- [ADR 0001](../adr/0001-run-scheduler-outside-ray-serve.md): why the
  scheduler runs outside Ray Serve.
