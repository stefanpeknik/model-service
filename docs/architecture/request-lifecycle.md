# Request Lifecycle in Detail

This document traces the path of a single inference request through the Model Service stack, from the external HTTP client down to the Ray Core task execution, and then the path of a pipeline run, from the control plane to the output file.

It also highlights **where requests queue** and which settings control queueing vs rejection.

## High-Level Flow

Overview: one ingress can expose multiple model routes, each backed by its own Serve application and deployment policy. The same path carries a raw inference request from a client (`POST /<model-id>/`) and each tile the pipeline runner sends to a model; for the runner, the caller is the runner replica instead of the HTTP Proxy.

```text
+--------------------------------------------------------------------+
|                           External Client                          |
|                                                                    |
| HTTP Request                                                       |
+-------------------------------+------------------------------------+
                                |
                                v
+--------------------------------------------------------------------+
|                       K8s Service / Ingress                        |
+-------------------------------+------------------------------------+
                                |
                                v
+--------------------------------------------------------------------+
|                       Head / Worker Nodes                          |
|                                                                    |
|  +---------------------------+                                     |
|  | HTTP Proxy Actor          |                                     |
|  | (ServeHTTPProxy)          |                                     |
|  +-------------+-------------+                                     |
|                | create DeploymentHandle                           |
|                v                                                   |
|  +---------------------------+                                     |
|  | Deployment Handle         |                                     |
|  | (client-side queue)       |                                     |
|  +-------------+-------------+                                     |
|                | enqueue / backpressure                            |
|                v                                                   |
|  +---------------------------+                                     |
|  | Serve Router              |                                     |
|  | (replica selection)       |                                     |
|  +-------------+-------------+                                     |
|                | PushTask RPC                                      |
|                v                                                   |
|  +---------------------------+                                     |
|  | Replica Actor             |                                     |
|  | (deployment instance)     |                                     |
|  +-------------+-------------+                                     |
|                | execute                                           |
|                v                                                   |
|  +---------------------------+                                     |
|  | Ray Worker Process        |                                     |
|  +-------------+-------------+                                     |
|                v                                                   |
|  +---------------------------+                                     |
|  | Model Host                |                                     |
|  | (pre, batch, runtime,     |                                     |
|  |  post)                    |                                     |
|  +-------------+-------------+                                     |
|                | result                                            |
|                v                                                   |
|  +---------------------------+                                     |
|  | Plasma Object Store       |  <- large payloads (optional)       |
|  +-------------+-------------+                                     |
|                | ObjectRef / inline                                |
|                v                                                   |
|  +---------------------------+                                     |
|  | HTTP Proxy Actor          |                                     |
|  +-------------+-------------+                                     |
|                | HTTP Response                                     |
+----------------+---------------------------------------------------+
                 |
                 v
+--------------------------------------------------------------------+
|                           External Client                          |
|                         200 OK Response                            |
+--------------------------------------------------------------------+
```

## Step-by-Step Breakdown

### 1. Ingress (HTTP Proxy)

**Component**: `ServeHTTPProxy` actor (running on Head or Worker nodes).

1.  **Receive**: The request hits the Uvicorn server running inside the Proxy actor.
2.  **Route Matching**: The proxy inspects the URL path to match it against active **Applications** and their **Ingress Deployments**: `/<model-id>` for a model, `/pipelines` for the pipeline runner.
3.  **Handle Creation**: The proxy uses a `DeploymentHandle` to forward the request. It does **not** send the request directly to a replica yet.

### 2. Queueing & Backpressure (Deployment Handle)

**Component**: `DeploymentHandle` (client-side in the Proxy, or in the pipeline runner replica for its model calls).

The request enters a **Handle Queue** managed by the caller (the Proxy).

- **Assignment**: The handle checks for available slots in the target Deployment.
- **Backpressure**: If replicas are saturated (`max_ongoing_requests`), the request stays in this queue instead of being pushed to a replica.
- **Rejection**: If the handle queue grows beyond `max_queued_requests`, the request is rejected with an overload-style error (client-visible backpressure).

For a model, both limits come from the model file's `serving` block (`serving.max_ongoing_requests`, `serving.max_queued_requests`).

**Where this queue lives**: inside the process that is making the call (here: the HTTP Proxy). It is not a replica-local queue.

### 3. Replica Assignment (Ray Core)

**Component**: `ServeRouter` & `Ray Core`.

When a slot is available:

1.  **Routing**: The router selects a specific Replica actor ID based on the policy (e.g., `PowerOfTwoChoices`).
2.  **RPC**: The request is serialized and sent via Ray's internal gRPC protocol to the selected actor.

> **Under the Hood: Ray Task Lifecycle**
>
> - **Submission**: The router behaves like a Ray Core driver submitting a task.
> - **Worker Lease**: Ray guarantees the actor exists. If the actor had crashed, the Ray Controller would have already requested a new worker lease from the **Raylet** to restart it.
> - **PushTask**: The `PushTask` RPC carries the request data.

### 4. Execution (Worker & Replica)

**Component**: `RayWorker` process.

1.  **Receive**: The Worker process hosting the Replica actor receives the message.
2.  **Deserialization**:
    - **Small Data**: Unpickled directly from the message.
    - **Large Data**: If the request payload is large, it may be retrieved from the **Plasma Object Store** (shared memory).
3.  **Asyncio Loop**: The request enters the actor's entrypoint: the `POST /` route for raw inference, or the `infer()` handle method for the pipeline runner. Every model runs the same model host.
4.  **Replica Concurrency Limit**: The replica will not run more than `max_ongoing_requests` concurrently. Requests beyond that should not be dispatched to this replica; instead they remain queued at the caller-side handle.
5.  **Input Check and Preprocessing**: The value is checked against the model's `input`, and the `pre` transforms run on it alone.
6.  **Batching**: The tile waits in the model host's batcher until either `batching.max_size` tiles are waiting or the `batching.wait_s` wait ends (see [Batching](batching.md)).
7.  **Inference**: The runtime runs once on the stacked batch. Each tile's row then goes through the `post` transforms and is checked against the model's `output`.

### 5. Response & Return

**Component**: Shared Memory & Network.

1.  **Completion**: The function returns a result.
2.  **Storage**:
    - **Small Result**: Sent back directly in the RPC response.
    - **Large Result**: Stored in the local Plasma Store; only an `ObjectRef` is returned.
3.  **Forwarding**: The HTTP Proxy waits for the result (resolving the `ObjectRef` if necessary) and writes the HTTP response body.
4.  **Client**: The client receives the `200 OK`.

## Pipeline Run Path

A pipeline run enters through the control plane, not through a model's route. There are two ways in:

- **Synchronous run** (`POST /v1/pipelines/{id}/run`): the control plane dispatches it at once and answers with the result. Nothing is stored or retried, and a disconnect cancels it.
- **Scheduled run** (`POST /v1/pipelines/{id}/schedule`): the control plane stores it as an execution in PostgreSQL, and the scheduler runs it in attempts. An [EMPAIA job](empaia.md) is a scheduled run that arrives on another route.

```text
+--------------------------------------------------------------------+
|                           External Client                          |
|                                                                    |
| POST /v1/pipelines/{id}/run or /schedule                           |
+-------------------------------+------------------------------------+
                                |
                                v
+--------------------------------------------------------------------+
|                    Control Plane (outside Ray)                     |
|                                                                    |
|  +---------------------------+        +------------------------+   |
|  | Admission                 |        | PostgreSQL             |   |
|  | (resolve pipeline, check  |------->| (executions, leases)   |   |
|  |  inputs and deadline)     | store  +-----------+------------+   |
|  +-------------+-------------+                    |                |
|                | synchronous                      | claim          |
|                |                                  v                |
|                |                      +------------------------+   |
|                |                      | Scheduler Worker       |   |
|                |                      | (attempts, retries)    |   |
|                |                      +-----------+------------+   |
|                |                                  |                |
+----------------+----------------------------------+----------------+
                 | GET /pipelines/ready, POST /pipelines/
                 v
+--------------------------------------------------------------------+
|                     Ray Serve (Worker Nodes)                       |
|                                                                    |
|  +---------------------------+                                     |
|  | Pipeline Runner Replica   |                                     |
|  | (rebuild pipeline, open   |                                     |
|  |  inputs, cut tiles)       |                                     |
|  +-------------+-------------+                                     |
|                | describe(), then infer(tile) per tile             |
|                v                                                   |
|  +---------------------------+                                     |
|  | Model Replicas            |  <- model-call path above           |
|  +-------------+-------------+                                     |
|                | scores, embeddings                                |
|                v                                                   |
|  +---------------------------+                                     |
|  | Pipeline Runner Replica   |                                     |
|  | (gather, write output)    |                                     |
|  +-------------+-------------+                                     |
|                | result                                            |
+----------------+---------------------------------------------------+
                 |
                 v
+--------------------------------------------------------------------+
|                    Control Plane                                   |
|  synchronous: 200 with the result                                  |
|  scheduled:   store result, provider delivers the output           |
+--------------------------------------------------------------------+
```

### 1. Admission (Control Plane)

**Component**: Control plane.

1.  **Resolve**: The control plane resolves the pipeline with the request's `parameters` into a resolved document: every value written out, the declaration and digest of each model, and a digest of the whole.
2.  **Check**: Unknown inputs, missing required inputs and a deadline in the past are refused with `422`.
3.  **Store** (scheduled run only): An existing execution with the same idempotency key is returned. Otherwise the deadline is set (now plus the requested or default timeout, capped at the maximum), the provider checks the inputs and the output path, and the execution is stored as `queued` with the resolved document.

Every attempt sends the stored document, whatever the catalog holds by then.

### 2. Attempts (Scheduler Worker)

**Component**: Scheduler worker, one per control-plane replica, polling every `WORKER_POLL_SECONDS`.

1.  **Claim**: The worker claims an execution whose models have a free capacity slot ([Scheduler Capacity](queues-and-backpressure.md#3-scheduler-capacity-max_concurrent_executions-max_concurrent_runs)). The claim counts one processing attempt and writes a lease of `LEASE_SECONDS` with a fresh fencing token.
2.  **Dispatch**: The worker asks `GET /pipelines/ready`, then sends the stored document to `POST /pipelines/`, and renews the lease while the runner works.
3.  **Settle**: The worker writes the outcome:
    - a result: stored, and the provider's finish becomes due;
    - no ready replica, or the runner's queue is full: back to `queued`, attempt not counted ([Backpressure Flow](queues-and-backpressure.md#backpressure-flow));
    - a retryable failure: back to `queued` with a backoff doubling from `INITIAL_BACKOFF_SECONDS` to `MAXIMUM_BACKOFF_SECONDS`, until `PROCESSING_ATTEMPTS` are used up;
    - a final failure, or a retryable one on the last attempt: `failed`, with that failure's code.

An execution moves through these statuses:

```text
queued --claim--> running --output delivered--> succeeded
  ^                  |
  +--requeue/retry---+--final failure, attempts used up--> failed
queued or running --deadline passed--> failed
queued or running --cancel-----------> cancelled
```

- **A lease is a time-limited claim.** A worker that stops renewing loses it, and the work is requeued, or fails with `processing_attempts_exhausted` when no attempt is left.
- **The fencing token guards every write**, so a worker that returns after its lease expired cannot overwrite the attempt that replaced it.
- **Deadlines and cancellation**: A maintenance pass fails executions past their deadline with `execution_deadline_exceeded`. Cancelling removes the lease, so the running attempt can no longer settle.

### 3. Pipeline Run (Pipeline Runner)

**Component**: `pipeline-runner` Serve application. It holds no catalog; the request brings the resolved document.

1.  **Read the document back**: The runner rebuilds the pipeline from the document and refuses a digest mismatch.
2.  **Ask each model what it runs**: The runner calls `describe()` on every model and waits up to `model_wait_seconds` for an answer. No answer in time sends the run back as `429` `model_not_ready`. A digest or weights revision other than the document's is the retryable `model_contract_mismatch`.
3.  **Open the inputs**: The provider turns each input into a local file.
4.  **Run the stages**: A split cuts one item into tiles, the tiles flow through the stage's transforms and model, and a gather collects the results for the next stage. A bounded number of tiles is in flight ([Tiles in Flight per Run](queues-and-backpressure.md#5-tiles-in-flight-per-run-max_concurrent_tasks)).

### 4. Model Calls

**Component**: Model replicas, through the runner's `DeploymentHandle`.

Each tile is one `infer()` call and follows the model-call path above, from [step 2](#2-queueing-backpressure-deployment-handle) on. The runner's handle is the caller-side queue.

- A failed call is tried three times. Then the run fails with the retryable `model_failed`.
- An output that breaks the model's declared shape, type or range fails the run with `invalid_model_output`, without a retry.

### 5. Output & Delivery

**Component**: Pipeline runner, then the control plane's provider.

1.  **Write**: The runner writes the final item into a staging directory (for a scheduled run, below the execution's `.attempts/` directory) and moves it into place with one rename. A failed run leaves the destination as it was.
2.  **Answer**: The result names the output file and what `describe()` reported for each model.
3.  **Deliver** (scheduled run only): The result is stored, then the provider's finish delivers it: shared storage moves the file to `output_path` and removes `.attempts/`; EMPAIA publishes it to the App Service. A failed delivery is retried up to `PROVIDER_FINISH_ATTEMPTS` times without running the pipeline again. A run cancelled after the move already happened keeps its file at `output_path`.

Delivery is at least once: the pipeline may run again from the first tile, but the execution ends with one result at one path.

### What a Deploy or a Lost Replica Does to a Run

| What goes away | Synchronous run | Scheduled run |
| --- | --- | --- |
| A model replica | Calls in flight are repeated. If they keep failing, `503` `model_failed`. | The same inside the attempt. A failed attempt is retried. |
| The runner replica | `503` `pipeline_runner_unavailable`. Call again. | The attempt fails as `run_outcome_unknown` and is retried from the first tile. |
| The control-plane replica holding the request | The run is abandoned. Call again. | The lease expires after at most `LEASE_SECONDS`, and another replica starts a new attempt. |
| PostgreSQL, briefly | Not affected. | The attempt continues. New requests get `503` `scheduling_unavailable`. |
| The whole Ray cluster, as in an upgrade | Fails as above. | Attempts in flight are retried. Waiting for new replicas costs no attempt. |

A catalog change that alters a model's digest fails executions admitted before it with `model_contract_mismatch`. Let the queue drain first, see the [Deployment Guide](../guides/deployment-guide.md#step-6-update-safely).

## Where queues are handled (and where requests get rejected)

Ray Serve has multiple queue-like stages. They serve different purposes and are controlled by different knobs.

For deep-dive explanation and tuning advice, see **[Queues and Backpressure](queues-and-backpressure.md)**.

### 1. Proxy-side “handle queue” (caller-side)

When an HTTP request hits Ray Serve, the proxy forwards it through a `DeploymentHandle`.
That handle maintains a **caller-side queue** of requests waiting to be assigned to a replica.

This is where `max_queued_requests` applies (`serving.max_queued_requests` for a model).

- If replicas are busy (because of per-replica concurrency limits), the request waits here.
- If the queue grows beyond `max_queued_requests`, the request is rejected (client-visible backpressure).

The pipeline runner's model calls wait in the same kind of queue, inside the runner replica.

### 2. Routing / replica selection

Once a request can be dispatched, Ray Serve selects a replica.

This stage is not intended to be a long-term queue - it is primarily where the system decides _which_ replica gets the request next.

### 3. Replica concurrency slots (“ongoing requests”)

Each replica enforces a cap on concurrent in-flight work via `max_ongoing_requests` (`serving.max_ongoing_requests` for a model).

- If a replica already has `max_ongoing_requests` in progress, new work should not be scheduled onto it.
- “Ongoing” includes requests that are actively executing _or_ are awaiting completion (e.g., waiting for I/O or for a batch to flush).

### 4. Replica-local batching buffer

Every model host batches: requests assigned to the replica enter a **batching buffer** inside the replica.

This buffer is flushed when either:

- it reaches `batching.max_size`, or
- `batching.wait_s` elapses while the batcher waits for more

This buffer is not controlled by `max_queued_requests` (that limit is caller-side).

### 5. Pipeline-run stages

A pipeline run waits in three more places before its tiles reach stage 1:

- **Scheduler queue**: scheduled runs wait in PostgreSQL until a capacity slot is free for every model they call.
- **Pipeline runner queue**: the `pipeline-runner` deployment's own `max_ongoing_requests` and `max_queued_requests`; a full queue refuses the run with `429`.
- **Tiles in flight**: one run keeps a bounded number of tiles in flight at once.

**[Queues and backpressure](queues-and-backpressure.md)** explains specifically how `max_ongoing_requests` and `max_queued_requests` interact.
