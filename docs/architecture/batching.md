# Batching (How It Works Under the Hood)

Batching in Model Service is a **replica-local request coalescing** mechanism.

It improves throughput when your model can process multiple inputs more efficiently together (common for GPU inference).

The model host uses its own batcher (`src/model_service/model_host/batching.py`) instead of Ray Serve's `@serve.batch`, with the same collect, flush and scatter behaviour. Every model is batched; a model file only sets the limits.

## Where batching happens

Batching happens **inside each replica process**.

Requests only become eligible for batching after they:

1. enter through the proxy and handle queueing/backpressure, and
2. get routed to a specific replica

See also: **[Request lifecycle](request-lifecycle.md)**.

## The API surface (what you configure)

Batching is configured by the `batching` block of the model file:

```yaml
batching: {max_size: 256, wait_s: 0.05}
```

- `max_size`: upper bound for how many requests are grouped into one batch execution
- `wait_s`: maximum time to wait for more requests before flushing a smaller batch

The runtime must return **one result per input** (same batch length, same order); the host checks the row count.

## What the batcher actually does internally

Conceptually, each replica maintains an internal structure like:

- an in-memory buffer of pending calls
- a background “flush” loop that decides when to execute a batch
- per-request futures/promises that get completed when the batch finishes

### 1. Collection phase (buffering)

Incoming requests, after the input check and the `pre` transforms, are appended to a replica-local buffer.

Each buffered entry stores:

- the preprocessed tile
- a future representing that request’s eventual response

### 2. Flush conditions (size or time)

The buffer is flushed when either condition becomes true:

- **Size trigger**: buffer length reaches `max_size`
- **Time trigger**: `wait_s` elapses while the flush loop waits for more

The wait restarts on each pass of the flush loop, so tiles left over after a full batch wait a fresh `wait_s` unless enough arrive to fill another batch. Under load the next batch fills while one runs: the replica accepts up to `max_ongoing_requests` tiles (twice `max_size` by default), and those that arrive during a run are waiting when it ends.

This is why batching can increase latency at low QPS: a request may wait up to `wait_s` for more arrivals.

### 3. Execution phase (single call)

The host invokes the runtime **once** with the whole batch:

- stack the tiles into one array
- run one forward pass
- split the output back into one row per tile

### 4. Scatter phase (complete futures)

When the runtime returns, the batcher resolves the stored futures in order. If the batch fails, every request in it gets the error.

Each original request then completes independently with its corresponding output, after its own `post` transforms and output check.

## Configuration & Tuning

For a deep dive into how batching interacts with concurrency limits (specifically why `max_ongoing_requests` must be larger than `max_size`), see **[Queues and backpressure](queues-and-backpressure.md)**.

Quick tips:

- Increase `max_size` if the model benefits from larger batches and you have headroom. It is part of the model's digest, so changing it changes the model's version.
- Increase `wait_s` to favor fuller batches; decrease it to favor latency.

## Next

- Request flow including queue points: [Request lifecycle](request-lifecycle.md)
- Queueing and rejection controls: [Queues and backpressure](queues-and-backpressure.md)
- “Knobs” reference and meanings: [Configuration reference](../guides/configuration-reference.md)
