# Queues and Backpressure

Every place a request waits or is refused, and the setting that controls each. Read [Request Lifecycle](request-lifecycle.md) first. Defaults are in the [Configuration Reference](../guides/configuration-reference.md).

## Simplified Queue Model

A scheduled pipeline run passes these places, from the outside in:

```mermaid
flowchart LR
    A["Scheduler queue<br/>executions in PostgreSQL"] --> B["Pipeline runner<br/>Serve queue of runs"]
    B --> C["Tiles in flight<br/>inside one run"]
    C --> D["Model's Serve queue<br/>tiles waiting for a replica"]
    D --> E["Batcher<br/>inside the replica"]
```

| Layer | What waits | When full |
| --- | --- | --- |
| Scheduler queue | Executions, unbounded | Executions stay `queued` until the deadline. |
| Scheduler capacity | Attempts that may run now | Executions stay `queued`. |
| Pipeline runner | Runs | `429`. A scheduled run is requeued. |
| Tiles in flight | Tiles of one run | The run reads no further tile until one finishes. |
| Model's Serve queue | Single tiles | Ray Serve refuses the call. |
| Batcher | Tiles on one replica | Tiles wait for the next batch. |

A synchronous run skips the first two rows. A raw request enters at the model's Serve queue.

## 1. Scheduler Capacity (`MAX_CONCURRENT_EXECUTIONS`, `max_concurrent_runs`)

Scheduled runs wait in PostgreSQL, not in Ray.

- **Config**: `MAX_CONCURRENT_EXECUTIONS` on the control plane; `serving.max_concurrent_runs` in a model file, or `PER_MODEL_LIMIT` for a model file without that key.
- **Behavior**:
    - One control-plane replica runs up to `MAX_CONCURRENT_EXECUTIONS` attempts at once, deliveries included.
    - A processing attempt needs a free slot for every model its pipeline calls. A pipeline without a model is counted under its own ID, with `PER_MODEL_LIMIT` slots.
    - Synchronous runs take no slot.

### Claim Order

Deliveries and reports hold no slot and are claimed first. Then the highest priority and the oldest execution go first, skipping executions whose models are full. Only providers set priority: an EMPAIA job a user started goes ahead of preprocessing.

Set `max_concurrent_runs` to the number of whole-slide runs a model's replicas should serve side by side. Runs that share a model share its batches.

## 2. Pipeline Runner Queue (`pipelineRunner.deployment`)

- **Config**: `max_ongoing_requests`, `max_queued_requests`, `autoscaling_config` and `backpressure_config` under `pipelineRunner.deployment` in the chart values.
- **Behavior**:
    - One runner replica executes up to `max_ongoing_requests` runs at once, and `max_queued_requests` more wait.
    - A full queue refuses the run with `429` and `Retry-After` (`backpressure_config`). A refused run never started.
    - The runner scales to zero when idle.

## 3. Tiles in Flight per Run (`max_concurrent_tasks`)

- **Config**: `num_threads` and `max_concurrent_tasks` under `pipelineRunner.userConfig` in the chart values.
- **Behavior**:
    - A run keeps at most `max_concurrent_tasks` tiles in flight, or the stage's largest `batching.max_size` if that is larger. This also bounds the run's memory.
    - `num_threads` threads read tiles and run component steps, per run.

## 4. Model Serve Queue (`serving`)

- **Config**: `max_ongoing_requests`, `max_queued_requests`, `target_ongoing_requests`, `min_replicas`, `max_replicas` and `downscale_delay_s` in the model file's `serving` block. The chart computes the defaults from `batching.max_size` ([Configuration Reference](../guides/configuration-reference.md#from-a-model-file-to-a-serve-application)).
- **Behavior**:
    - One replica holds up to `max_ongoing_requests` tiles at once.
    - A caller may have `max_queued_requests` tiles waiting before Serve refuses more.
    - A refused raw request gets Serve's `503`. Inside a run the call is tried three times, then the run fails with the retryable `model_failed`.

Keep `max_ongoing_requests` at or above `batching.max_size`, or no batch can fill.

## 5. Batching in the Model Host (`batching`)

The batcher is the host's own (`src/model_service/model_host/batching.py`), not Ray's `@serve.batch`.

- **Config**: `batching.max_size` and `batching.wait_s` in the model file.
- **Behavior**:
    - A batch leaves when it holds `max_size` tiles, or `wait_s` seconds after its first tile arrived.
    - The runtime runs one batch at a time per replica.

`max_size` is part of the model's digest; `wait_s` is not. A larger `max_size` raises throughput and GPU memory use. A larger `wait_s` fills batches better under light load and adds that much latency to a lone tile.

## Backpressure Flow

With `min_replicas: 0` the runner and every model start from nothing, and a GPU worker may need minutes. A scheduled run waits for that in the queue:

1. Before each attempt the control plane asks `GET /pipelines/ready` and waits up to `RUNNER_READY_SECONDS` (60). The request makes Ray start a runner replica.
2. The runner asks each model `describe()` and waits up to `model_wait_seconds` (60). That call makes Ray start a model replica. No answer in time is `429` `model_not_ready`.
3. Either way, and when the runner's queue is full, the execution goes back to `queued`. The attempt is not counted, and its slot is free.
4. The next try comes after a backoff doubling from `INITIAL_BACKOFF_SECONDS` (5) to `MAXIMUM_BACKOFF_SECONDS` (300), or after the refusal's `Retry-After` if longer.

This repeats until a replica answers or the deadline passes. Each round is logged as `execution requeued` with the reason.

Keep `MAXIMUM_BACKOFF_SECONDS` at most half of every deployment's `downscale_delay_s` (Ray's default is 600), or a replica that came up for the run can be removed as idle before the run returns.

### What Synchronous Callers See

A synchronous caller gets the refusals of steps 1 to 3 as a retryable `429` `pipeline_runner_backpressure`, often on the first call after an idle period. Retry after a pause or schedule the run.

## Tuning Guidelines

| Scenario | Recommendation |
| :--- | :--- |
| **More throughput per GPU** | Raise `batching.max_size` as far as GPU memory allows. |
| **Several slides at once on one model** | Raise `serving.max_concurrent_runs` and `max_replicas` together. |
| **More scheduled runs in total** | Raise `MAX_CONCURRENT_EXECUTIONS`, and the runner's `max_ongoing_requests` or `max_replicas` to match. |
| **Faster slide reading** | Raise `num_threads`, and the runner's `num_cpus` with it. |
| **Fewer cold starts** | Set `min_replicas: 1` for the model, at the cost of a GPU held while idle. |
| **`model_failed` under load** | If the runner's log shows Serve refused the calls, raise `max_queued_requests` or lower `max_concurrent_runs`. |
