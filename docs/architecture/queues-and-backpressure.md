# Queues and Backpressure

Every place a request waits or is refused, and the setting that controls each
one. Read [Request Lifecycle](request-lifecycle.md) first for the order in
which a run passes through them.

## The layers

A scheduled pipeline run passes four queues, from the outside in:

```mermaid
flowchart LR
    A["Scheduler queue<br/>executions in PostgreSQL"] --> B["Pipeline runner<br/>Serve queue of runs"]
    B --> C["Tiles in flight<br/>inside one run"]
    C --> D["Model's Serve queue<br/>tiles waiting for a replica"]
    D --> E["Batcher<br/>inside the replica"]
```

| Layer | What waits | Bounded by | When full |
| --- | --- | --- | --- |
| Scheduler queue | Executions | Nothing. The deadline ends the wait. | Executions stay `queued`. |
| Scheduler capacity | Attempts that may run now | `MAX_CONCURRENT_EXECUTIONS`, and per model `serving.max_concurrent_runs` or `PER_MODEL_LIMIT` | Executions stay `queued`. |
| Pipeline runner | Runs | `pipelineRunner.deployment` in the chart values | `429`. A scheduled run is requeued, a synchronous caller gets the `429`. |
| Tiles in flight | Tiles of one run | `pipelineRunner.userConfig.max_concurrent_tasks` and the model's batch size | The run reads no further tile until one finishes. |
| Model's Serve queue | Single tiles | The model file's `serving` block | Ray Serve refuses the call. |
| Batcher | Tiles on one replica | `batching.max_size`, `batching.wait_s` | Tiles wait for the next batch. |

A synchronous run skips the first two rows. A raw request enters at the
model's Serve queue.

## Batching in the model host

A model replica groups the tiles it holds into batches for the runtime. Two
keys of the model file set this:

```yaml
batching: {max_size: 256, wait_s: 0.05}
```

- The first tile to arrive at an empty batcher starts a timer of `wait_s`
  seconds.
- A batch leaves when it holds `max_size` tiles or when the timer ends,
  whichever is first. It never holds more than `max_size`.
- The runtime runs on the stacked batch, one batch at a time per replica.
  Tiles that arrive meanwhile form the next batch.
- If the runtime fails, every tile of that batch gets the error.

The host has its own batcher in `src/model_service/model_host/batching.py`.
It behaves like Ray's `@serve.batch` but runs on any event loop, so the host
is tested without a Serve replica.

`max_size` is also the largest batch the runtime is built for, for example
the TensorRT engine's profile, and it is part of the model's digest. `wait_s`
is not. A larger `max_size` raises throughput and GPU memory use. A larger
`wait_s` fills batches better under light load and adds up to that much
latency to a lone tile.

The `pre` and `post` transforms are not batched. They run per tile, so a
tile's result does not depend on which tiles shared its batch.

## Serve queues per model

Each model is one Serve deployment. A tile sent to it, by the runner through
a Ray handle or by a raw request through HTTP, is first assigned to a replica
and then waits in that replica's batcher.

| Key in the model's `serving` | Default | Meaning |
| --- | --- | --- |
| `max_ongoing_requests` | 2 × `batching.max_size` | Tiles one replica holds at once, in the batcher or in the runtime. |
| `max_queued_requests` | 16 × `batching.max_size` | Tiles a caller may have waiting for a replica before Serve refuses more. |
| `target_ongoing_requests` | `batching.max_size` / 2 | Tiles per replica the autoscaler aims for. |
| `min_replicas` | 0 | Replicas kept when idle. At 0 the model scales to zero. |
| `max_replicas` | 4 | The most replicas. |
| `downscale_delay_s` | Ray's default, 600 | Seconds of low load before a replica is removed. |

The chart computes the defaults from `batching.max_size` when it renders the
Serve configuration. All options are in
[Models](../reference/models.md#keys-of-a-model-file) and
[Adding a model](../guides/adding-models.md#serving).

Keep `max_ongoing_requests` at or above `max_size`. A replica never holds
more tiles than `max_ongoing_requests`, so a lower value means no batch can
fill and every batch waits out `wait_s`.

When the queue is full, Serve refuses the call. A raw HTTP request gets a
`503`. Inside a pipeline run the refused call counts as a failed model call:
the runner repeats it, up to three calls in all, and then fails the run with
the retryable code `model_failed`.

## Tiles in flight per run

The runner does not push a whole slide into a model's queue. Within one run
it keeps a bounded number of tiles in flight: read from the slide, sent to
the model and not yet handed to the gather.

The bound is the larger of two numbers:

- `max_concurrent_tasks` from the runner's `user_config`;
- the `batching.max_size` of the largest model in the stage. With fewer tiles
  in flight than a batch, every batch would wait out `wait_s` half empty.

`num_threads` is the number of threads that read tiles from the slide and run
component steps, per run.

```yaml
pipelineRunner:
  userConfig:
    num_threads: 8
    max_concurrent_tasks: 16
```

These are the chart's defaults. Without the chart the code's defaults are 2
threads and 4 tiles. Results reach the gather in the split's order, so one
slow tile holds back the ones behind it and the run reads ahead only as far
as the bound allows. The tiles a run holds in memory are bounded the same
way, however large the slide is.

With several runs on one model, each brings up to this many tiles, and the
replica batches them together.

## The pipeline runner's own limits

The runner is a Serve deployment too. Its limits count whole runs, and the
chart sets them under `pipelineRunner.deployment`:

| Key | Chart default | Meaning |
| --- | --- | --- |
| `max_ongoing_requests` | 4 | Runs one runner replica executes at once. |
| `max_queued_requests` | 4 | Runs waiting for a runner replica before Serve refuses more. |
| `autoscaling_config.min_replicas`, `max_replicas` | 0, 4 | The runner scales to zero when idle. |
| `autoscaling_config.target_ongoing_requests` | 2 | Runs per replica the autoscaler aims for. |
| `backpressure_config` | `status_code: 429`, `retry_after_s: 5` | Passed to Serve as written: refuse a run with `429` and `Retry-After: 5` when the queue is full. |
| `ray_actor_options` | 8 CPUs, 12 GiB | What one replica reserves. |

A refused run never started, so nothing has to be undone. The control plane
treats three answers as that kind of refusal: the runner's `429`, a `503`
from Ray Serve that is not the runner's JSON, and a runner that did not
answer `GET /pipelines/ready` in time.

## Scheduler capacity

Scheduled runs wait in PostgreSQL, not in Ray. The scheduler starts an
attempt only when there is room for it, so Ray's queues stay short and a
waiting run costs nothing.

**Per control-plane replica.** `MAX_CONCURRENT_EXECUTIONS` (4) is the number
of attempts one replica runs at once. That includes delivering results. With
the chart's two replicas, up to eight run in total.

**Per model.** A processing attempt needs a free capacity slot for every
model its pipeline calls.

- A model has `serving.max_concurrent_runs` slots.
- A model file without that key gets the control plane's `PER_MODEL_LIMIT`.
  The code's default is 1, the chart sets 2.
- A pipeline that calls no model is counted under its own ID, with
  `PER_MODEL_LIMIT` slots.

Slots are counted over all control-plane replicas. A slot is held by a live
lease, so a crashed replica's slots come free when its leases expire. Claims
are serialized through a PostgreSQL advisory lock, so two replicas cannot
both take the last slot.

**Claim order.** Delivering results and reports holds no slot and is claimed
first. Processing competes in groups of executions that call the same set of
models. The group with the highest priority and the oldest execution goes
first, and a group is skipped while any of its models is full. That lets a
run of an idle model start while a busy model's runs wait. Priority is set by
providers only: the `/v1` API takes none, and an EMPAIA job a user started
goes ahead of preprocessing.

Synchronous runs take no slot. They compete with scheduled runs only at the
runner's and the models' Serve queues.

Set `max_concurrent_runs` to the number of whole-slide runs a model's
replicas should serve side by side. Runs that share a model share its
batches, so each one gets slower as more are let in.

## Waiting for a cold replica

With `min_replicas: 0`, the runner and every model start from nothing. A GPU
worker may need minutes to come up, or may not get a GPU at all for a while.
A scheduled run waits for that in the queue.

1. Before each attempt the control plane asks `GET /pipelines/ready` and
   waits up to `RUNNER_READY_SECONDS` (60). The request itself makes Ray
   start a runner replica.
2. The runner asks each model `describe()` and waits up to
   `model_wait_seconds` (60). That call makes Ray start a model replica. No
   answer in time is `429` `model_not_ready`.
3. Either way the execution goes back to `queued`. The attempt is not
   counted, and the capacity slot is free while it waits.
4. The next try comes after a backoff that doubles from
   `INITIAL_BACKOFF_SECONDS` (5) up to `MAXIMUM_BACKOFF_SECONDS` (300), or
   after the `Retry-After` the refusal carried if that is longer.

This repeats until a replica answers or the execution's deadline passes. The
control plane logs each round as `execution requeued` with the reason.

Keep `MAXIMUM_BACKOFF_SECONDS` at most half of every deployment's
`downscale_delay_s`. Otherwise a replica that came up for the run can be
removed again as idle before the run returns for it. With Ray's default of
600 seconds, 300 is the limit.

## What synchronous callers see

A synchronous run has no queue of its own to wait in, so the same refusals
reach the caller:

| Situation | Answer |
| --- | --- |
| The runner did not become ready in 60 seconds | `429` `pipeline_runner_backpressure` |
| The runner's queue is full | `429` `pipeline_runner_backpressure`, with `Retry-After` when Serve sent one |
| A model has no replica ready within 60 seconds | `429` `pipeline_runner_backpressure` |
| A model's queue stayed full for three calls of one tile | `503` `model_failed` |

All are marked `retryable`. The first call after an idle period often gets a
`429` while replicas start. Either retry after a pause or schedule the run.

## Tuning guidelines

| Goal | Change |
| --- | --- |
| More throughput per GPU | Raise `batching.max_size` as far as GPU memory allows. The Serve defaults follow it. |
| Lower latency for raw requests under light load | Lower `batching.wait_s`. |
| Several slides at once on one model | Raise `serving.max_concurrent_runs` and `max_replicas` together. |
| One model must not starve the others | Lower its `serving.max_concurrent_runs`. Runs of other models are claimed past it. |
| More scheduled runs in total | Raise `MAX_CONCURRENT_EXECUTIONS`, and the runner's `max_ongoing_requests` or `max_replicas` to match. |
| Faster slide reading | Raise `num_threads`, and the runner's `num_cpus` with it. |
| Fewer cold starts | Set `min_replicas: 1` for the model, at the cost of a GPU held while idle. |
| Runs fail with `model_failed` under load | Check the runner's log for the cause of the failed calls. If Serve refused them, the model's queue overflowed: raise `max_queued_requests` or lower `max_concurrent_runs`. |

Every setting named here is listed with its default and its place in the
chart in the [Configuration Reference](../guides/configuration-reference.md).
