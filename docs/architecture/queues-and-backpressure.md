# Queues and Backpressure

To maintain stability and prevent overload, Ray Serve implements queueing mechanisms at multiple levels, and the control plane and the pipeline runner add their own on top. Understanding these queues is critical for tuning latency and handling load spikes.

## Simplified Queue Model

There are two main places a model request can wait:

1.  **Proxy Handle Queue**: Waiting to be assigned to a replica.
2.  **Replica Execution Queue**: Assigned to a replica, waiting for execution (or batching).

A scheduled pipeline run waits in three more places before its tiles reach those two, from the outside in:

```text
+------------------+    +------------------+    +------------------+    +------------------+
| Scheduler queue  |--->| Pipeline runner  |--->| Tiles in flight  |--->| Model's handle   |
| (executions in   |    | queue (runs)     |    | (inside one run) |    | queue + replica  |
|  PostgreSQL)     |    |                  |    |                  |    | (sections 1, 2)  |
+------------------+    +------------------+    +------------------+    +------------------+
```

A synchronous run skips the scheduler queue. A raw inference request enters at the model's handle queue.

## 1. Proxy-Side Queue (`max_queued_requests`)

When a request arrives at the HTTP Proxy (or via a Deployment Handle), it is routed to a logical deployment. If all specific replicas are busy, the request waits in a queue managed by the proxy/handle.

- **Config**: `serving.max_queued_requests` in the model file (16 × `batching.max_size` by default)
- **Behavior**:
  - Controls the maximum number of requests allowed to wait for assignment.
  - If the queue is full, new requests are immediately rejected with a **503 Service Unavailable** error (or a `BackPressureError` in Python).
  - Inside a pipeline run the refused call counts as a failed model call. After three tries the run fails with the retryable `model_failed`.

### Why limit this?

Without a limit, a system under heavy load might accept requests until it runs out of memory or latency becomes unacceptable. Fail-fast behavior is often preferred over unbounded waiting.

## 2. Replica-Side Queue (`max_ongoing_requests`)

Once a request is assigned to a specific replica, it counts as "ongoing" for that replica.

- **Config**: `serving.max_ongoing_requests` in the model file (2 × `batching.max_size` by default)
- **Behavior**:
  - Limits how many concurrent requests a single replica can process _or_ have buffered.
  - If a replica is at its limit, the proxy considers it "busy" and will not assign new requests to it (they will wait in the Proxy Queue instead).

### Usage with Batching

Requests sitting in the model host's [batching buffer](batching.md) count towards `max_ongoing_requests`.

- **Warning**: If `max_ongoing_requests` is set too low (e.g., lower than `batching.max_size`), you might throttle your own batching mechanism because the replica will never accept enough requests to fill a batch.

## 3. Scheduler Capacity (`MAX_CONCURRENT_EXECUTIONS`, `max_concurrent_runs`)

Scheduled runs wait in PostgreSQL, not in Ray.

- **Config**: `MAX_CONCURRENT_EXECUTIONS` on the control plane; `serving.max_concurrent_runs` in a model file, or `PER_MODEL_LIMIT` for a model file without that key.
- **Behavior**:
  - One control-plane replica runs up to `MAX_CONCURRENT_EXECUTIONS` attempts at once, deliveries included.
  - A processing attempt needs a free slot for every model its pipeline calls. A pipeline without a model is counted under its own ID, with `PER_MODEL_LIMIT` slots.
  - Synchronous runs take no slot.
  - The queue itself is unbounded: an execution stays `queued` until a slot is free or its deadline passes.

Deliveries and reports hold no slot and are claimed first. Then the highest priority and the oldest execution go first, skipping executions whose models are full. Only providers set priority: an EMPAIA job a user started goes ahead of preprocessing.

Set `max_concurrent_runs` to the number of whole-slide runs a model's replicas should serve side by side. Runs that share a model share its batches.

## 4. Pipeline Runner Queue (`pipelineRunner.deployment`)

- **Config**: `max_ongoing_requests`, `max_queued_requests`, `autoscaling_config` and `backpressure_config` under `pipelineRunner.deployment` in the chart values.
- **Behavior**:
  - One runner replica executes up to `max_ongoing_requests` runs at once, and `max_queued_requests` more wait.
  - A full queue refuses the run with `429` and `Retry-After` (`backpressure_config`). A refused run never started.
  - The runner scales to zero when idle.

## 5. Tiles in Flight per Run (`max_concurrent_tasks`)

- **Config**: `num_threads` and `max_concurrent_tasks` under `pipelineRunner.userConfig` in the chart values.
- **Behavior**:
  - A run keeps at most `max_concurrent_tasks` tiles in flight, or the stage's largest `batching.max_size` if that is larger. This also bounds the run's memory.
  - `num_threads` threads read tiles and run component steps, per run.

## Backpressure flow

1.  **Client** sends a request.
2.  **HTTP Proxy** receives it.
3.  **Check Replica capacity**: Are there replicas with `ongoing_requests < max_ongoing_requests`?
    - **Yes**: Forward request to one of them.
    - **No**: Enqueue request in the Proxy Queue.
4.  **Check Proxy Queue capacity**: Is `current_queue_size < max_queued_requests`?
    - **Yes**: Request waits.
    - **No**: Reject request immediately (Fail).

### Cold Starts of Scheduled Runs

With `min_replicas: 0` the runner and every model start from nothing, and a GPU worker may need minutes. A scheduled run waits for that in the scheduler queue:

1.  Before each attempt the control plane asks `GET /pipelines/ready` and waits up to `RUNNER_READY_SECONDS` (60). The request makes Ray start a runner replica.
2.  The runner asks each model `describe()` and waits up to `model_wait_seconds` (60). That call makes Ray start a model replica. No answer in time is `429` `model_not_ready`.
3.  Either way, and when the runner's queue is full, the execution goes back to `queued`. The attempt is not counted, and its slot is free.
4.  The next try comes after a backoff doubling from `INITIAL_BACKOFF_SECONDS` (5) to `MAXIMUM_BACKOFF_SECONDS` (300), or after the refusal's `Retry-After` if longer.

This repeats until a replica answers or the deadline passes. Each round is logged as `execution requeued` with the reason.

Keep `MAXIMUM_BACKOFF_SECONDS` at most half of every deployment's `downscale_delay_s` (Ray's default is 600), or a replica that came up for the run can be removed as idle before the run returns.

A synchronous caller gets the refusals of steps 1 to 3 as a retryable `429` `pipeline_runner_backpressure`, often on the first call after an idle period. Retry after a pause or schedule the run.

## Tuning Guidelines

| Scenario                       | Recommendation                                                                                                   |
| :----------------------------- | :--------------------------------------------------------------------------------------------------------------- |
| **High Throughput / Batching** | Increase `serving.max_ongoing_requests` to ensure replicas can buffer enough work to form full batches.          |
| **Latency Sensitive**          | Decrease `serving.max_queued_requests` to fail fast rather than returning stale responses after a long wait.     |
| **Memory Constrained**         | Lower both values to prevent OOM errors by limiting the number of incomplete requests in system memory.          |
| **Several slides at once**     | Raise `serving.max_concurrent_runs` and `serving.max_replicas` together.                                         |
| **More scheduled runs**        | Raise `MAX_CONCURRENT_EXECUTIONS`, and the runner's `max_ongoing_requests` or `max_replicas` to match.           |
| **Fewer cold starts**          | Set `serving.min_replicas: 1` for the model, at the cost of a GPU held while idle.                               |
| **`model_failed` under load**  | If the runner's log shows Serve refused the calls, raise `serving.max_queued_requests` or lower `max_concurrent_runs`. |
