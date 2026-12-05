# Adding a Model

This guide covers the full path of a new model: write its file, check it, patch it per environment and deploy it.

A model is one YAML file in `catalog/models/`. The file names where the weights come from, what runs them and what goes in and out. One generic model host serves every file, so you write no Python and build no image.

If you are adding a model from scratch, set up a checkout first with [Development Setup](development.md). Terms are in the [Glossary](../glossary.md).

## When a File Is Enough

A file is enough when existing components cover your model:

- a runtime, either `onnx` for an ONNX graph or `timm` for a timm model on PyTorch
- a loader, one of `mlflow`, `huggingface` or `local`
- the transforms your model needs before and after the runtime, such as `resize`, `normalize` or `softmax`

[Components](../reference/components.md) lists every component with its options. If one is missing, for example a runtime for another framework, write it first with [Writing a Component](writing-components.md).

## Start With an Existing Model File

Do not start from an empty file. Copy the model closest to yours, rename the copy and adapt only the model-specific keys. The file name is the model ID, which callers see in URLs. It may hold lowercase letters, digits and single hyphens, as in `my-model.yaml`.

- **Tile classification (baseline)**: `prostate-classifier-1.yaml`. MLflow weights pinned by `sha256`, `onnx` with TensorRT, 512 px tiles at 0.468 mpp, one score per tile.
- **Semantic segmentation**: `episeg-1.yaml`. MLflow weights, `onnx` with TensorRT, 1024 px tiles at 0.468 mpp, a 1024 x 1024 score map per tile.
- **Virchow2 embedding**: `virchow2.yaml`. A Hugging Face commit, `timm`, 224 px tiles at 0.5 mpp, two 1280-value vectors per tile.
- **Prov-GigaPath embedding**: `prov-gigapath.yaml`. A Hugging Face commit, `timm`, 256 px tiles at 0.5 mpp, one 1536-value vector per tile.

[Models](../reference/models.md) shows each of them in full.

## Model File

This is `catalog/models/prostate-classifier-1.yaml` without its comments:

```yaml
loader: {use: mlflow, uri: "mlflow-artifacts:/65/aebc892f526047249b972f200bef4381/artifacts/checkpoints/epoch=0-step=6972/prostate_model_norm.onnx", sha256: a4db8c01735c6b4b992e1735e4bf9c1749e6e1b9dffa20b8e020cd3f0cabc3b1}
runtime: {use: onnx, tensorrt: true, workspace_gib: 8, optimization_level: 3, threads: 4}
post: [{use: class_scores}]
input: {type: image, shape: [3, 512, 512], mpp: 0.468}
output: {type: scores, shape: [1, 1, 1], range: [0, 1]}
batching: {max_size: 256, wait_s: 0.05}
resources: {gpus: 1, cpus: 4, memory_gib: 12}
```

`loader`, `runtime`, `pre` and `post` name components. `use` picks the component and the other keys on the line are its options. The remaining keys are plain blocks. An unknown key anywhere is an error.

| Key | Required | What it says |
| --- | --- | --- |
| `loader` | yes | Where the weights come from. See [Loaders](../reference/components.md#loaders). |
| `runtime` | yes | What runs the weights. See [Runtimes](../reference/components.md#runtimes). |
| `pre` | no | A list of transforms run on each tile before the runtime. |
| `post` | no | A list of transforms run on each output after the runtime. |
| `input` | yes | The value one request carries: type, dtype, shape and resolution. |
| `output` | yes | The value the model returns for it. |
| `batching` | yes | `max_size` is the largest batch the runtime gets. `wait_s` is how many seconds a batch waits to fill. Both are required. |
| `resources` | yes | What one replica reserves. `memory_gib` is required, `cpus` defaults to 1 and `gpus` to 0. `gpus: 0.5` shares one GPU. |
| `serving` | no | Scaling and queue limits. See [`serving`](#serving). |

TensorRT, FP16 and thread counts are options of the `onnx` runtime, and autocast is an option of `timm`.

Only transforms that work on bare arrays fit `pre` and `post`. In [Transforms](../reference/components.md#transforms) those are the entries headed "(transform)". The ones headed "(item transform)" need the slide or tile positions and belong in a pipeline.

### `serving`

Leave `serving` out until you have a reason to set it. Its keys are `min_replicas`, `max_replicas`, `target_ongoing_requests`, `max_ongoing_requests`, `max_queued_requests`, `downscale_delay_s` and `max_concurrent_runs`.

The defaults follow from `batching.max_size`. With `min_replicas` at its default of 0, an idle model frees its GPU. [Queues and Backpressure](../architecture/queues-and-backpressure.md) lists every default and explains what each limit does under load.

## Input and Output Rules

The loader checks these when it reads the file.

**Input.** `type` is `image`, `scores` or `embedding`.

- An `image` is RGB with shape `[3, height, width]`. Its `dtype` is `uint8` unless you write `dtype: float32`.
- `scores` and `embedding` inputs are always `float32`.
- `shape` leaves out the batch axis. Every size is a fixed positive number, because a model takes one shape.
- `mpp` is the resolution in microns per pixel. It is optional, but set it for a model that reads tiles. A pipeline then refuses to feed the model tiles cut at another resolution.

**Output.** Every output is `float32`. There are two forms:

```yaml
output: {type: scores, shape: [1, 1, 1], range: [0, 1]}
output: {type: embedding, summaries: [global, local_mean], shape: [2, 1280]}
```

- `scores` has shape `[channels, height, width]`. `[1, 1, 1]` is one score per tile and `[1, 1024, 1024]` is a score per pixel.
- `range` is optional. With `range: [0, 1]`, a model that returns logits fails on its first batch instead of drawing a plausible heatmap.
- `embedding` has shape `[summaries, dim]` with one name per vector in `summaries`.

You don't declare the output's resolution. The loader computes it for scores as input `mpp` times input width over output width. The prostate classifier turns a 512 px tile at 0.468 mpp into one cell, so its scores sit at about 239.6 mpp. An embedding has no resolution.

**The shapes must line up.** A model is a chain. `input` gives the value `pre` takes, the runtime runs the result, and `post` must end in the value `output` declares. A classifier's ONNX graph returns `(classes,)` per tile, which is not a score map. That is why the example has `post: [{use: class_scores}]`, which turns `(classes,)` into `(classes, 1, 1)`. For an encoder that returns one vector, `one_summary` adds the summaries axis the same way.

A running replica checks every output as well. An output of another shape, a value that is not finite, or a score outside `range` fails the pipeline run with `invalid_model_output`, which is not retried.

## Using Another Model's Output

A model file never names another model. A classification head is a model whose `input` is an embedding. This file is an example and is not in the catalog:

```yaml
loader: {use: mlflow, uri: "mlflow-artifacts:/…/tissue-head.onnx"}
runtime: {use: onnx}
post: [{use: softmax}, {use: class_scores}]
input: {type: embedding, shape: [2, 1280]}
output: {type: scores, shape: [7, 1, 1], range: [0, 1]}
batching: {max_size: 512, wait_s: 0.01}
resources: {cpus: 1, memory_gib: 1}
```

It takes `embedding float32[2,1280]`, which is what `virchow2` gives. The pipeline decides which encoder feeds it by listing the two model steps one after the other:

```yaml
steps:
  - {use: tiles, tile_size: 224, mpp: 0.5}
  - {model: virchow2}
  - {model: tissue-head}
  - {use: stitch}
```

The check compares type, dtype and shape. It can't tell two encoders with the same output shape apart, so pairing the head with the right encoder is up to you.

## Digest

Every model has a digest, a SHA-256 of what decides its outputs. It covers `loader`, `runtime`, `pre`, `post`, `input`, `output` and `batching.max_size`. It leaves out `resources`, `serving` and `batching.wait_s`, which only change how the model is scheduled. Writing out a default does not change it.

The digest matters in two places:

- **Runs.** Before a pipeline run uses a model, the pipeline runner asks the running replica for its digest and compares it with the one the run was admitted with. If they differ, the run fails with `model_contract_mismatch`. You see this while a deploy is rolling out and replicas still run the old file. The failure is retryable, and scheduled runs retry on their own.
- **Caches.** The runtime's cache folder is `<cacheRoot>/<id>/<first 12 hex digits of the digest>`. A changed digest gets an empty folder, so a TensorRT model builds its engine again on the next start. The first start after such a change is slow.

`GET /v1/models/<id>` on the control plane shows the digest of the file it loaded.

## Pinning Weights

The digest covers the loader's options, so the file should name bytes that can't change.

- `huggingface`: `revision` is required and must be a full 40-character commit hash. A branch or a tag is refused.
- `mlflow`: `sha256` is optional. With it, a replica refuses a download with other bytes, and the pipeline runner checks that the replica runs the pinned bytes. Without it, an artifact overwritten under the same URI goes unnoticed. Get the value with `sha256sum model.onnx`.
- `local`: nothing is checked. The file is whatever lies at `path` on the machine that runs the model. Use it for tests and trials.

Set `sha256` on MLflow models you rely on. `prostate-classifier-1.yaml` has it and `episeg-1.yaml` does not.

## Check the File

```bash
uv run pytest tests/catalog
```

One run reports every mistake in every file, in the format [Development Setup](development.md#check-your-change) describes. A misspelt option and a shape with a missing axis look like this:

```text
catalog/models/my-model.yaml:runtime.thread: unknown option `thread`. Options of `onnx`: fp16, optimization_level, tensorrt, threads, workspace_gib. Hint: did you mean `threads`?
catalog/models/my-model.yaml:output.shape[2]: missing key `output.shape[2]`. shape: `[channels, height, width]` of a tile's scores; `[1, 1, 1]` is one score per tile. Hint: add `shape: …`
```

When the tests pass, regenerate the schemas and the reference pages and commit them with your file. `tests/test_generated.py` fails until you do.

```bash
PYTHONPATH=src uv run tools/generate.py
```

The catalog check reads the file. It does not download weights or run the model, so a wrong URI or an output shape that differs from the declaration only shows when a replica starts and takes its first batch.

## Per-Environment Differences

Keep `catalog/models/<id>.yaml` true for every environment. What differs in one environment goes into a patch at `deploy/helm/environments/<environment>/models/<id>.yaml`, which holds only the keys that differ:

```yaml
batching: {max_size: 64}
resources: {gpus: 0.5, cpus: 2}
serving: {max_replicas: 1, downscale_delay_s: 300}
```

The loader merges the patch over the base file:

- Mappings merge key by key. The patch above keeps the base file's `wait_s` and `memory_gib`. Options of a component merge the same way, so a patch need not repeat `use`.
- A scalar or a list replaces the base value. A patch can't append to `pre`.
- `null` removes a key the base file has, so the key's default applies again. `post: null` drops the base file's `post` list.

The merge keeps neighbouring keys, which matters for `loader`. A patch that sets only `loader.uri` keeps the base file's `sha256`, so the other artifact must hold the same bytes. If it doesn't, remove the pin in the same patch with `loader: {uri: "…", sha256: null}`.

A patch that changes `batching.max_size` or anything else the digest covers gives the model another digest in that environment. `uv run pytest tests/catalog` loads the catalog once per environment folder, so it checks every patch.

## Deploy and Try It

Models reach a cluster through the Helm chart, which reads `catalog/` directly.

1. Look at `models` in `deploy/helm/environments/<environment>/values.yaml`. With `["*"]`, the chart's default, every catalog file deploys. If it lists IDs, add yours.
2. Deploy with the [Deployment Guide](deployment-guide.md). A new model file needs a `helm upgrade` and no new image.
3. Ask the control plane for the model. The reply holds its `id`, the `declaration` after the environment's patch, its `digest` and the deployed `pipelines` that call it.

    ```bash
    curl http://<control-plane>/v1/models/my-model
    ```

4. Send it one tile over the raw route `POST /<model-id>/` on Ray Serve. [Available Models and Pipelines](../available-models.md) describes the request format.

With `min_replicas` at 0 the first request starts a replica, which downloads the weights and, with TensorRT, builds an engine. That can take minutes. If the replica never becomes ready, see [Troubleshooting](troubleshooting.md).

## Next Step

To run the model over whole slides, continue with [Adding a Pipeline](adding-pipelines.md). That guide covers the steps, the parameters and the output file of a pipeline that calls your model.

## Related Guides

- [Adding a Pipeline](adding-pipelines.md)
- [Writing a Component](writing-components.md)
- [Deployment Guide](deployment-guide.md)
- [Configuration Reference](configuration-reference.md)
- [Troubleshooting](troubleshooting.md)
- [Architecture Overview](../architecture/overview.md)
