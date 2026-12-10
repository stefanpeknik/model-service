# Add a model

A trained model that an existing runtime can run is one YAML file in
`catalog/models/`. You write no Python and rebuild no image. The
runtimes today are `onnx` for an ONNX graph and `timm` for a timm or
Hugging Face encoder; [Components](../reference/components.md) lists them with
every option. If your model needs a runtime, loader or transform that doesn't exist
yet, write it first: [Write a component](write-a-component.md).

## 1. Copy the closest file

Start from the model most like yours:

| Your model | Copy |
| --- | --- |
| ONNX classifier, one score per tile | `prostate-classifier-1.yaml` |
| ONNX segmentation, a score map per tile | `episeg-1.yaml` |
| Encoder on the Hugging Face Hub | `virchow2.yaml`, or `prov-gigapath.yaml` if it needs its own crop and normalisation |

```sh
cp catalog/models/prostate-classifier-1.yaml catalog/models/my-classifier.yaml
```

The file name is the model's ID and its route, so use lowercase letters,
digits and hyphens. Keep the first line. It points your editor at the file's
JSON Schema, so an editor with the YAML language server (VS Code's YAML
extension, for one) completes keys and underlines mistakes as you type.

## 2. Describe your model

```yaml
# yaml-language-server: $schema=../.schemas/models.schema.json
loader: {use: mlflow, uri: "mlflow-artifacts:/<experiment>/<run>/artifacts/model.onnx"}
runtime: {use: onnx, tensorrt: true, workspace_gib: 8, optimization_level: 3, threads: 4}
input: {type: image, shape: [3, 512, 512], mpp: 0.468}
output: {type: scores, shape: [1, 1, 1], range: [0, 1]}
batching: {max_size: 256, wait_s: 0.05}
resources: {gpus: 1, cpus: 4, memory_gib: 12}
```

- `loader` says where the weights come from. An MLflow URI names one run's
  file; add `sha256:` (the file's `sha256sum`) so overwritten weights are
  refused instead of served. A Hugging Face repository needs the full commit
  hash as `revision`, so the weights can't change under the same file.
- `input` declares what one item given to the model is: its value type
  (`image`, `scores` or `embedding`), `dtype`, `shape` without the
  batch axis, and `mpp`, the microns per pixel of data that sits on a slide.
  `dtype` defaults to `uint8` for an image and `float32` otherwise. For a
  tile model the shape is `[3, edge, edge]` and `mpp` is what it was trained
  at; get it right, because pipelines read the slide level closest to it.
  A model names no other model, so any step that gives this value can come
  before it.
- `output` is `{type: scores, shape: [channels, height, width]}` for a score
  map per tile (`[1, 1, 1]` is one score), or `{type: embedding, summaries:
  [...], shape: [summaries, dim]}` for an encoder. Every tile's output must
  have exactly that shape and be float32: `post: [{use: class_scores}]` gives
  a classifier's `(classes,)` the shape `(classes, 1, 1)`, `post: [{use:
  score_map}]` gives a segmenter's `(height, width)` the shape `(1, height,
  width)`, and `post: [{use: one_summary}]` gives an encoder's one vector the
  shape `(1, dim)`. Its resolution is not declared: a pipeline computes it as
  the input's `mpp` times the input size over the output size. Declare `range` whenever you know it. A model that returns
  logits instead of probabilities then fails on its first tile, instead of
  drawing a heatmap that looks fine and means nothing.
- `pre` and `post` are transforms run on each tile before and after the runtime,
  such as `resize`, `center_crop`, `normalize` or `cls_mean_pool`. Each takes
  the value the one before it gives, starting from the tile, and the last
  `post` transform must give what `output` declares; the catalog check says which
  transform doesn't fit. Declare the model's whole published preprocessing as
  `pre` transforms, even one that changes nothing at the configured tile size,
  such as Prov-GigaPath's resize to 256 of a 256 px tile: the file then
  states the full recipe, and a later change of tile size stays correct.
- `batching`, `resources` and the optional `serving` block size the Ray Serve
  deployment. [Models](../reference/models.md) shows what every
  key means and what the four existing models use.

### Reusing a model after any compatible one

A model whose input is an embedding, such as a linear classifier over
Virchow2's embeddings, is an ordinary model file. It names no encoder:

```yaml
loader: {use: mlflow, uri: "mlflow-artifacts:/…/tissue-head.onnx", sha256: …}
runtime: {use: onnx, tensorrt: false}
post: [{use: softmax}]
input: {type: embedding, shape: [2, 1280]}
output: {type: scores, shape: [7, 1, 1], range: [0, 1]}
batching: {max_size: 512, wait_s: 0.01}
resources: {cpus: 1, memory_gib: 1}
```

It takes `embedding float32[2,1280]`: two summaries of 1280 values, as
Virchow2 gives. Flattening and the order of the summaries belong in the ONNX
graph. In a pipeline it can follow any step that gives that value, so it fits
every compatible encoder; the pipeline author chooses which one, and an
embedding of the same shape from the wrong encoder is not refused. A
mismatch in type, dtype, shape or resolution is, naming both ends and where
each size came from. It loads and deploys like any other model, alone and in
any file order. Without `gpus` the replica runs on a CPU worker.

Changing `input` or `output` changes the model's digest, as does the loader,
runtime, `pre`, `post` and `batching.max_size`; `resources`, `serving` and
`batching.wait_s` don't. A run refuses a replica whose digest differs from the
one recorded for it, and a changed digest rebuilds the TensorRT engine.

## 3. Check it

```sh
uv run pytest tests/catalog
```

This loads every catalog file for every environment, exactly as the control plane will,
and lists every mistake in one run. Each error names the file, the YAML path,
what's wrong, what would fit and how to fix it:

```text
catalog/models/my-classifier.yaml:runtime.thread: unknown option `thread`. Options of `onnx`: fp16, optimization_level, tensorrt, threads, workspace_gib. Hint: did you mean `threads`?
```

Then regenerate the reference docs, which list your model, and commit them
with the file. `tests/test_generated.py` fails until you do.

```sh
PYTHONPATH=src uv run tools/generate.py
```

## 4. Test it

`uv run pytest tests/catalog` is the quick check while you edit. Before you
deploy, run the whole suite once:

```sh
uv run pytest
```

It needs the development environment from the README's
[Develop](../../README.md#develop) section: `uv sync` with the process
extras, and a PostgreSQL container if you want the scheduler tests to run
rather than skip. With `helm` installed, the suite renders the chart with
your model, and it checks the generated docs, so it catches mistakes the
catalog check can't see. Nothing else checks the file before the cluster
loads it.

## 5. Deploy it

A values file deploys every model, or the IDs it names in
`models`. `deploy/helm/environments/rationai-test/values.yaml` names them, so add yours there. If
the model differs on one cluster, say a smaller batch or another MLflow
server, put only the difference in
`deploy/helm/environments/<environment>/models/my-classifier.yaml`. The
test cluster's `prostate-classifier-1.yaml` patch is one line. Then run
`helm upgrade`. A catalog change needs no image rebuild, and the control plane picks up
the new catalog without restarting. Running `helm upgrade` against a shared
cluster needs authorization for your task, as
[AGENTS.md](../../AGENTS.md) says.

## 6. Try it

`GET /v1/models/my-classifier` on the control plane returns the declaration as deployed
and its digest. To send a tile straight to the model's Ray Serve route, see
the raw-route example in [Available models](../available-models.md).

The first request to a cold model waits for a GPU worker, which can take a
few minutes. The host checks every batch against the file, so a wrong tile
size, a NaN or a score outside `range` fails that request with the reason.
If the model sits in `UPSCALING`, the cluster has no free GPU for
`resources`.

To run your model over whole slides, give it a pipeline:
[Add a pipeline](add-a-pipeline.md).
