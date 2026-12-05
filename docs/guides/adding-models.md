# Adding a Model

A model is one YAML file in `catalog/models/`. It names where the weights come from, what runs them and what goes in and out. You write no Python and build no image.

Set up a checkout first with [Development Setup](development.md). Terms are in the [Glossary](../glossary.md).

## When a File Is Enough

A file is enough when existing components cover your model:

- a runtime: `onnx` for an ONNX graph or `timm` for a timm model on PyTorch
- a loader: `mlflow`, `huggingface` or `local`
- the transforms your model needs before and after the runtime, such as `resize`, `normalize` or `softmax`

[Components](../reference/components.md) lists every component with its options. If one is missing, write it first with [Writing a Component](writing-components.md).

## Start With an Existing Model File

Copy the model closest to yours and adapt only the model-specific keys. The file name is the model ID, which callers see in URLs: lowercase letters, digits and single hyphens, as in `my-model.yaml`.

- **Tile classification (baseline)**: `prostate-classifier-1.yaml`. MLflow, `onnx` with TensorRT, one score per tile.
- **Semantic segmentation**: `episeg-1.yaml`. MLflow, `onnx` with TensorRT, a score map per tile.
- **Virchow2 embedding**: `virchow2.yaml`. Hugging Face, `timm`, two vectors per tile.
- **Prov-GigaPath embedding**: `prov-gigapath.yaml`. Hugging Face, `timm`, one vector per tile.

[Models](../reference/models.md) shows each of them in full.

## Model File

`catalog/models/prostate-classifier-1.yaml` without its comments:

```yaml
loader: {use: mlflow, uri: "mlflow-artifacts:/65/aebc892f526047249b972f200bef4381/artifacts/checkpoints/epoch=0-step=6972/prostate_model_norm.onnx", sha256: a4db8c01735c6b4b992e1735e4bf9c1749e6e1b9dffa20b8e020cd3f0cabc3b1}
runtime: {use: onnx, tensorrt: true, workspace_gib: 8, optimization_level: 3, threads: 4}
post: [{use: class_scores}]
input: {type: image, shape: [3, 512, 512], mpp: 0.468}
output: {type: scores, shape: [1, 1, 1], range: [0, 1]}
batching: {max_size: 256, wait_s: 0.05}
resources: {gpus: 1, cpus: 4, memory_gib: 12}
```

`loader`, `runtime`, `pre` and `post` name components: `use` picks the component and the other keys are its options. An unknown key anywhere is an error.

| Key | Required | What it says |
| --- | --- | --- |
| `loader` | yes | Where the weights come from. See [Loaders](../reference/components.md#loaders). |
| `runtime` | yes | What runs the weights. See [Runtimes](../reference/components.md#runtimes). |
| `pre` | no | Transforms run on each tile before the runtime. |
| `post` | no | Transforms run on each output after the runtime. |
| `input` | yes | The value one request carries: type, dtype, shape and resolution. |
| `output` | yes | The value the model returns for it. |
| `batching` | yes | `max_size` is the largest batch the runtime gets. `wait_s` is how many seconds a batch waits to fill. Both are required. |
| `resources` | yes | What one replica reserves. `memory_gib` is required, `cpus` defaults to 1 and `gpus` to 0. `gpus: 0.5` shares one GPU. |
| `serving` | no | Scaling and queue limits. See [`serving`](#serving). |

Only transforms that work on bare arrays fit `pre` and `post`: the entries headed "(transform)" in [Transforms](../reference/components.md#transforms). The "(item transform)" ones belong in a pipeline.

### `serving`

Leave `serving` out until you have a reason to set it. Its keys are `min_replicas`, `max_replicas`, `target_ongoing_requests`, `max_ongoing_requests`, `max_queued_requests`, `downscale_delay_s` and `max_concurrent_runs`.

The defaults follow from `batching.max_size`. With `min_replicas` at its default of 0, an idle model frees its GPU. [Queues and Backpressure](../architecture/queues-and-backpressure.md) lists every default and what each limit does under load.

## Input and Output Rules

**Input.** `type` is `image`, `scores` or `embedding`.

- An `image` is RGB with shape `[3, height, width]`. Its `dtype` is `uint8` unless you write `dtype: float32`.
- `scores` and `embedding` inputs are always `float32`.
- `shape` leaves out the batch axis. Every size is a fixed positive number.
- `mpp` is the resolution in microns per pixel. It is optional, but set it for a model that reads tiles: a pipeline then refuses to feed the model tiles cut at another resolution.

**Output.** Every output is `float32`. There are two forms:

```yaml
output: {type: scores, shape: [1, 1, 1], range: [0, 1]}
output: {type: embedding, summaries: [global, local_mean], shape: [2, 1280]}
```

- `scores` has shape `[channels, height, width]`. `[1, 1, 1]` is one score per tile and `[1, 1024, 1024]` is a score per pixel.
- `range` is optional. With `range: [0, 1]`, a model that returns logits fails on its first batch instead of drawing a plausible heatmap.
- `embedding` has shape `[summaries, dim]` with one name per vector in `summaries`.

You don't declare the output's resolution. For scores the loader computes it as input `mpp` times input width over output width. An embedding has no resolution.

**The shapes must line up.** `input` gives the value `pre` takes, the runtime runs the result, and `post` must end in the value `output` declares. A classifier's ONNX graph returns `(classes,)` per tile, so the example has `post: [{use: class_scores}]`, which turns it into `(classes, 1, 1)`. For an encoder that returns one vector, `one_summary` adds the summaries axis the same way.

A running replica checks every output as well. Another shape, a value that is not finite, or a score outside `range` fails the pipeline run with `invalid_model_output`, which is not retried.

## Using Another Model's Output

A model file never names another model. A classification head is a model whose `input` is an embedding. This example is not in the catalog:

```yaml
loader: {use: mlflow, uri: "mlflow-artifacts:/…/tissue-head.onnx"}
runtime: {use: onnx}
post: [{use: softmax}, {use: class_scores}]
input: {type: embedding, shape: [2, 1280]}
output: {type: scores, shape: [7, 1, 1], range: [0, 1]}
batching: {max_size: 512, wait_s: 0.01}
resources: {cpus: 1, memory_gib: 1}
```

Its input is what `virchow2` gives. The pipeline decides which encoder feeds it:

```yaml
steps:
  - {use: tiles, tile_size: 224, mpp: 0.5}
  - {model: virchow2}
  - {model: tissue-head}
  - {use: stitch}
```

The check can't tell two encoders with the same output shape apart, so pairing the head with the right encoder is up to you.

## Digest

Every model has a digest, a SHA-256 of what decides its outputs: `loader`, `runtime`, `pre`, `post`, `input`, `output` and `batching.max_size`. It leaves out `resources`, `serving` and `batching.wait_s`. Writing out a default does not change it.

The digest matters in two places:

- **Runs.** The pipeline runner compares the running replica's digest with the one the run was admitted with. If they differ, the run fails with `model_contract_mismatch`. You see this while a deploy is rolling out. The failure is retryable, and scheduled runs retry on their own.
- **Caches.** The runtime's cache folder is `<cacheRoot>/<id>/<first 12 hex digits of the digest>`. After a digest change a TensorRT model builds its engine again, so the first start is slow.

`GET /v1/models/<id>` on the control plane shows the digest of the file it loaded.

## Pinning Weights

The digest covers the loader's options, so the file should name bytes that can't change.

- `huggingface`: `revision` is required and must be a full 40-character commit hash. A branch or a tag is refused.
- `mlflow`: `sha256` is optional. With it, a replica refuses a download with other bytes. Without it, an artifact overwritten under the same URI goes unnoticed. Get the value with `sha256sum model.onnx`, and set it on models you rely on.
- `local`: nothing is checked. Use it for tests and trials.

## Check the File

```bash
uv run pytest tests/catalog
```

One run reports every mistake in every file, in the format [Development Setup](development.md#check-your-change) describes:

```text
catalog/models/my-model.yaml:runtime.thread: unknown option `thread`. Options of `onnx`: fp16, optimization_level, tensorrt, threads, workspace_gib. Hint: did you mean `threads`?
catalog/models/my-model.yaml:output.shape[2]: missing key `output.shape[2]`. shape: `[channels, height, width]` of a tile's scores; `[1, 1, 1]` is one score per tile. Hint: add `shape: …`
```

When the tests pass, regenerate the schemas and the reference pages and commit them with your file:

```bash
PYTHONPATH=src uv run tools/generate.py
```

The catalog check does not download weights or run the model. A wrong URI or an output shape that differs from the declaration only shows when a replica starts and takes its first batch.

## Per-Environment Differences

Keep `catalog/models/<id>.yaml` true for every environment. What differs in one goes into a patch at `deploy/helm/environments/<environment>/models/<id>.yaml`, which holds only the keys that differ:

```yaml
batching: {max_size: 64}
resources: {gpus: 0.5, cpus: 2}
serving: {max_replicas: 1, downscale_delay_s: 300}
```

The loader merges the patch over the base file:

- Mappings merge key by key, including a component's options, so a patch need not repeat `use`.
- A scalar or a list replaces the base value. A patch can't append to `pre`.
- `null` removes a key the base file has, so its default applies again.

A patch that sets only `loader.uri` keeps the base file's `sha256`, so the other artifact must hold the same bytes. If it doesn't, remove the pin with `loader: {uri: "…", sha256: null}`.

A patch that changes anything the digest covers gives the model another digest in that environment.

## Deploy and Try It

1. Look at `models` in `deploy/helm/environments/<environment>/values.yaml`. With `["*"]`, the chart's default, every catalog file deploys. If it lists IDs, add yours.
2. Deploy with the [Deployment Guide](deployment-guide.md). A new model file needs a `helm upgrade` and no new image.
3. Ask the control plane for the model. The reply holds its `id`, the `declaration` after the environment's patch, its `digest` and the deployed `pipelines` that call it.

    ```bash
    curl http://<control-plane>/v1/models/my-model
    ```

4. Send it one tile over the raw route `POST /<model-id>/` on Ray Serve. [Available Models and Pipelines](../available-models.md) describes the request format.

With `min_replicas` at 0 the first request starts a replica, which downloads the weights and, with TensorRT, builds an engine. That can take minutes. If the replica never becomes ready, see [Troubleshooting](troubleshooting.md).

## Next Steps

To run the model over whole slides, continue with [Adding a Pipeline](adding-pipelines.md).

## Related Guides

- [Adding a Pipeline](adding-pipelines.md)
- [Writing a Component](writing-components.md)
- [Deployment Guide](deployment-guide.md)
- [Configuration Reference](configuration-reference.md)
- [Troubleshooting](troubleshooting.md)
- [Architecture Overview](../architecture/overview.md)
