# Adding New Models

This guide covers the full model preparation path before deployment: export the model to ONNX, store it in MLflow, and then write the model file that the model host on Ray Serve will load.

If you are adding a new model from scratch, start here first. Once the model file is ready, continue with the [Deployment Guide](deployment-guide.md) for Helm configuration, deploy, and rollout monitoring.

## Export the Model to ONNX

Export your model to ONNX before writing the model file. The `onnx` runtime loads the artifact with ONNX Runtime, optionally through TensorRT, and the model host batches requests for it. A timm model on PyTorch can skip this step and the next and use the `timm` runtime, as `virchow2` does.

If you already have a conversion script, reuse it here. Make sure the exported graph accepts a batch dimension, because the model host will batch multiple requests together. The graph gets the batch your model file's `input` declares after its `pre` transforms: `uint8` RGB tiles `(N, 3, height, width)` unless `pre` changes them.

```python
import torch

model = Model()
model.eval()

torch.onnx.export(
  model,
  torch.randn(1, 3, 512, 512),
  "model.onnx",
  export_params=True,
  do_constant_folding=True,
  input_names=["input"],
  output_names=["output"],
  dynamic_axes={
    "input": {0: "batch_size"},
    "output": {0: "batch_size"},
  },
)
```

The runtime reads the graph's first input and first output, whatever their names.

If the exported model is too large and ONNX splits it into multiple files, merge it back into one: the `onnx` runtime opens a single `.onnx` file. See [Troubleshooting: Large ONNX Model Export](troubleshooting.md#large-onnx-model-export-2gb).

## Upload the ONNX Artifact to MLflow

After export, upload the ONNX artifact to MLflow.

```python
import mlflow

with mlflow.start_run():
  mlflow.log_artifact("model.onnx", artifact_path="model")
```

The model file's `loader` names this artifact, see [`loader` and `runtime`](#loader-and-runtime). The tracking server comes from `MLFLOW_TRACKING_URI`, which each deployment environment sets once.

## Start With an Existing Implementation

Do not start from an empty file. Copy the closest model file in `catalog/models/` and adapt only model-specific keys.

- **Binary classification (baseline)**: `prostate-classifier-1.yaml`. MLflow, `onnx` with TensorRT, one score per tile.
- **Semantic segmentation**: `episeg-1.yaml`. MLflow, `onnx` with TensorRT, a score map per tile.
- **Virchow2 embedding**: `virchow2.yaml`. Hugging Face, `timm`, two vectors per tile.
- **Prov-GigaPath embedding**: `prov-gigapath.yaml`. Hugging Face, `timm`, one vector per tile.

The weights of `prostate-classifier-1` and `episeg-1` live on the authors' MLflow server and are not public. Leave these models out of your deployment, or point their `loader` at your own copy with an [environment patch](#environment-patches). `virchow2` and `prov-gigapath` come from gated Hugging Face repositories: they need a token from an account that accepted each model's terms.

[Models](../reference/models.md) shows each of them in full.

## Model File

Create a new file in `catalog/models/` (for example `catalog/models/my-model.yaml`). The file name is the model ID, which callers see in URLs: lowercase letters, digits and single hyphens. You write no Python and build no image. The sections below explain what each key does.

`catalog/models/prostate-classifier-1.yaml` without its comments:

```yaml
loader: {use: mlflow, uri: "mlflow-artifacts:/<experiment>/<run>/artifacts/checkpoints/epoch=0-step=6972/prostate_model_norm.onnx", sha256: a4db8c01735c6b4b992e1735e4bf9c1749e6e1b9dffa20b8e020cd3f0cabc3b1}
runtime: {use: onnx, tensorrt: true, workspace_gib: 8, optimization_level: 3, threads: 4}
post: [{use: class_scores}]
input: {type: image, shape: [3, 512, 512], mpp: 0.468}
output: {type: scores, shape: [1, 1, 1], range: [0, 1]}
batching: {max_size: 256, wait_s: 0.05}
resources: {gpus: 1, cpus: 4, memory_gib: 12}
```

`loader`, `runtime`, `pre` and `post` name components: `use` picks the component and the other keys are its options. [Components](../reference/components.md) lists every component with its options. If one is missing, write it first with [Writing Components](writing-components.md). An unknown key anywhere is an error.

### `loader` and `runtime`

- `loader`: `mlflow` for an MLflow artifact, `huggingface` for a Hugging Face repository, `local` for a file on disk (tests and trials).
- `runtime`: `onnx` for an ONNX graph, `timm` for a timm model on PyTorch. TensorRT, mixed precision and threads are runtime options. For tuning them, see [Optimization Guide](optimization-guide.md).

Pin the weights, so the file names bytes that can't change:

- `huggingface`: `revision` is required and must be a full 40-character commit hash.
- `mlflow`: `sha256` is optional. With it, a replica refuses a download with other bytes. Get the value with `sha256sum model.onnx`.

### `pre` and `post`

`pre` runs on each tile before the runtime and `post` on each output after it, for example `resize`, `normalize` or `softmax`. Only the entries headed "(transform)" in [Transforms](../reference/components.md#transforms) fit here.

### `input` and `output`

**Input.** `type` is `image`, `scores` or `embedding`.

- An `image` is RGB with shape `[3, height, width]`. Its `dtype` is `uint8` unless you write `dtype: float32`.
- `shape` leaves out the batch axis. Every size is a fixed positive number.
- `mpp` is the resolution in microns per pixel. Set it for a model that reads tiles: a pipeline then refuses to feed the model tiles cut at another resolution.

**Output.** Every output is `float32`. There are two forms:

```yaml
output: {type: scores, shape: [1, 1, 1], range: [0, 1]}
output: {type: embedding, summaries: [global, local_mean], shape: [2, 1280]}
```

- `scores` has shape `[channels, height, width]`. `[1, 1, 1]` is one score per tile and `[1, 1024, 1024]` is a score per pixel. `range` is optional; with `range: [0, 1]`, a model that returns logits fails on its first batch.
- `embedding` has shape `[summaries, dim]` with one name per vector in `summaries`.

`post` must end in the value `output` declares. A classifier's graph returns `(classes,)` per tile, so the example has `post: [{use: class_scores}]`, which turns it into `(classes, 1, 1)`. A running replica checks every output: another shape, a value that is not finite or a score outside `range` fails the run with `invalid_model_output`.

### `batching`

The model host collects concurrent requests into one batch and runs the runtime once over it. A batch runs when it holds `max_size` items, or after waiting `wait_s` seconds for more. Both keys are required. See [Batching](../architecture/batching.md).

### `resources` and `serving`

`resources` is what one replica reserves: `memory_gib` is required, `cpus` defaults to 1 and `gpus` to 0. `gpus: 0.5` shares one GPU.

Leave `serving` out until you have a reason to set it. Its keys are `min_replicas`, `max_replicas`, `target_ongoing_requests`, `max_ongoing_requests`, `max_queued_requests`, `downscale_delay_s` and `max_concurrent_runs`. The defaults follow from `batching.max_size`. With `min_replicas` at its default of 0, an idle model frees its GPU. [Queues and Backpressure](../architecture/queues-and-backpressure.md) lists every default.

### Digest

Every model has a digest, a SHA-256 of `loader`, `runtime`, `pre`, `post`, `input`, `output` and `batching.max_size`. A run fails with `model_contract_mismatch`, which is retried, when the running replica's digest differs from the one the run was admitted with; you see this while a deploy rolls out. After a digest change a TensorRT model builds its engine again, so the first start is slow.

### Application binding

Every model deploys the same import path, `model_service.model_host.serve:app`, with its resolved model file in `user_config`. You don't write it: the chart adds one Serve application per deployed model file, as the [Configuration Reference](configuration-reference.md) describes.

### Using Foundation Models from Your Model

If you are deploying a model that is a downstream head (e.g., an MLP or Attention layer trained on top of a foundation model like Virchow2 or Prov-GigaPath), you **do not** need to re-export the entire foundation model into your ONNX artifact.

A model file never names another model. Your head is a model whose `input` is the foundation model's output:

```yaml
loader: {use: mlflow, uri: "mlflow-artifacts:/<experiment>/<run>/artifacts/tissue-head.onnx"}
runtime: {use: onnx}
post: [{use: softmax}, {use: class_scores}]
input: {type: embedding, shape: [2, 1280]}
output: {type: scores, shape: [7, 1, 1], range: [0, 1]}
batching: {max_size: 512, wait_s: 0.01}
resources: {cpus: 1, memory_gib: 1}
```

A pipeline calls the foundation model first, then passes its output to your head:

```yaml
steps:
  - {use: tiles, tile_size: 224, mpp: 0.5}
  - {model: virchow2}
  - {model: tissue-head}
  - {use: stitch}
```

The check can't tell two encoders with the same output shape apart, so pairing the head with the right encoder is up to you.

## Whole-Slide (WSI) Inference and Output Builders

When predicting on an entire Whole-Slide Image (WSI):

1. **Heatmaps:** If your model's WSI output should be a spatial heatmap (e.g., probability maps or segmentation masks overlaying the WSI), you **do not need to implement WSI logic**. A pipeline file with a `tiles` step, your model and a `stitch` step tiles the slide, aggregates all localized predictions and writes one score map. See [Adding New Pipelines](adding-pipelines.md).

2. **Custom WSI Aggregations (Non-Heatmap Outputs):** If your model generates something else across the entire slide (for example, a single slide-level scalar score, custom tabular statistics, embedded feature bags), check the gathers in [Components](../reference/components.md#gathers) first: `stack` already collects embeddings into a table. If none fits, write a gather, and a value type for its output file, with [Writing Components](writing-components.md).

## Environment Patches

Keep `catalog/models/<id>.yaml` true for every environment. What differs in one goes into a patch at `deploy/helm/environments/<environment>/models/<id>.yaml`, which holds only the keys that differ:

```yaml
batching: {max_size: 64}
resources: {gpus: 0.5, cpus: 2}
serving: {max_replicas: 1, downscale_delay_s: 300}
```

The patch is merged over the base file:

- Mappings merge key by key, including a component's options, so a patch need not repeat `use`.
- A scalar or a list replaces the base value. A patch can't append to `pre`.
- `null` removes a key the base file has, so its default applies again.

A patch that sets only `loader.uri` keeps the base file's `sha256`, so the other artifact must hold the same bytes. If it doesn't, remove the pin with `loader: {uri: "…", sha256: null}`. A patch that changes anything the digest covers gives the model another digest in that environment.

Pipelines take patches the same way, at `deploy/helm/environments/<environment>/pipelines/<id>.yaml`.

## Check the File

```bash
uv run pytest tests/catalog
```

One run reports every mistake in every file and every environment's patches. It does not download weights or run the model. When it passes, regenerate the schemas and `docs/reference/` and commit them with your file, as [Development Setup](development.md#check-your-change) describes.

## Next Step

After the model file is ready, continue with the [Deployment Guide](deployment-guide.md). A new model file needs a `helm upgrade` and no new image. Check that `models` in your environment's `values.yaml` includes it: `["*"]`, the chart's default, deploys every catalog file.

A changed model file reconfigures the model's running replicas, which load the weights again; a `resources` change replaces them. The control plane and the Ray cluster don't restart.

With `min_replicas` at 0 the first request starts a replica, which downloads the weights and, with TensorRT, builds an engine. That can take minutes. To send it one tile, see [Available Models & Endpoints](../available-models.md).

## Related Guides

- [Deployment Guide](deployment-guide.md)
- [Adding New Pipelines](adding-pipelines.md)
- [Writing Components](writing-components.md)
- [Configuration Reference](configuration-reference.md)
- [Optimization Guide](optimization-guide.md)
- [Troubleshooting](troubleshooting.md)
- [Architecture Overview](../architecture/overview.md)
