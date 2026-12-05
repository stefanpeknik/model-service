# Adding a Pipeline

This guide covers the full path of a new pipeline: write its file, check it, deploy it and, optionally, offer it as an EMPAIA app.

A pipeline is one YAML file in `catalog/pipelines/`. A typical one takes a whole slide, cuts it into tiles, sends them to a model and writes one output file. The pipeline runner executes every such file, so you write no Python.

You need a model in the catalog first, see [Adding a Model](adding-models.md), and a checkout set up with [Development Setup](development.md). Terms are in the [Glossary](../glossary.md).

## What a Pipeline Is

One value flows through the file's `steps`. It starts as the run's slide. Each step takes the value the step before gives and gives the next one. The value after the last step is one item, and the runner writes it as the pipeline's output file.

```mermaid
flowchart LR
    slide([slide]) --> masks[tissue_otsu, roi]
    masks --> tiles[tiles]
    tiles -->|many tiles| model[model]
    model -->|many scores| stitch[stitch]
    stitch --> file([one score map])
```

## Pipeline File

This is `catalog/pipelines/prostate-heatmap.yaml` without its comments and its `providers` block:

```yaml
summary: Scores each tile of a prostate slide into a heatmap.
parameters:
  stride_fraction: {default: 0.5}
  min_valid_fraction: {default: 0.0}
steps:
  - {use: tissue_otsu}
  - {use: roi}
  - use: tiles
    tile_size: 512
    mpp: 0.468
    stride_fraction: {parameter: stride_fraction}
    min_valid_fraction: {parameter: min_valid_fraction}
  - {model: prostate-classifier-1}
  - {use: stitch}
output: heatmap
```

The file name is the pipeline ID, here `prostate-heatmap`. It may hold lowercase letters, digits and single hyphens. A file has five top-level keys and refuses any other:

| Key | Required | What it says |
| --- | --- | --- |
| `summary` | no | One line saying what the pipeline does. `GET /v1/pipelines` and the reference show it. |
| `parameters` | no | What a caller may change per run. |
| `steps` | yes | The steps, in order. |
| `output` | yes | The name of the output. |
| `providers` | no | How the pipeline is offered outside the HTTP API. Today that is an EMPAIA app. |

### Start With an Existing Pipeline File

Do not start from an empty file. Copy the pipeline closest to yours. [Pipelines](../reference/pipelines.md) lists all of them.

- **Score map**: `prostate-heatmap.yaml` and `episeg-heatmap.yaml`.
- **Table of embeddings**: `virchow2-embeddings.yaml` and `prov-gigapath-embeddings.yaml`.

## Steps

A step is one of two forms.

- A **component step** is `{use: <name>, <option>: <value>, …}`. `use` names a transform, a split or a gather from [Components](../reference/components.md). The other keys are its options.
- A **model step** is `{model: <model id>}` and takes no other key. It sends every item to that model.

Most pipelines have the same shape:

1. Transforms on the slide that limit where tiles are cut, such as `tissue_otsu` and `roi`.
2. A **split** that turns the one slide into many items. `tiles` is the only split today. It cuts grid tiles of `tile_size` pixels at `mpp` microns per pixel.
3. A model step, which maps each tile to a result. Tiles of many runs share the model's batches.
4. A **gather** that collects the many results into one item. `stitch` places score maps on one map, averaging where tiles overlap. `stack` puts embeddings into the rows of one table.

Steps can continue after a gather. A second `tiles` and a second model can follow a `stitch`, as the `score_threshold` entry in the reference shows. Two model steps can also follow each other when the first gives what the second takes.

### Chain Check

When the catalog loads, the loader follows the value from the slide through every step, with the shapes your model files declare. Each step declares the value it takes and the value it gives. The loader compares value type, dtype, shape, resolution in mpp, and whether the value is one item or many. It reports the first step that takes something other than what it is given.

You match two numbers by hand. The `tile_size` and `mpp` of `tiles` must equal the height and width in the model's `input.shape` and its `input.mpp`. For `prostate-classifier-1` those are `[3, 512, 512]` and `0.468`. The **Takes** and **Gives** lines in the reference say what fits each component.

## Where Tiles Are Cut

Nothing filters tiles unless the file says so. A pipeline with only `tiles` sends every grid tile of the slide to the model, glass included.

Every item carries a validity band, which records where on the slide the data means anything. Some transforms narrow the band, and `tiles` then skips tiles outside it. The band only narrows. No step widens it again.

Each of these steps narrows the band to:

- `tissue_otsu`: tissue it detects on a coarse level of the slide.
- `mask_input`: a mask the caller sends as the run input `tissue_mask`.
- `roi`: the regions the caller sends as the run input `region_of_interest`.
- `score_threshold`: cells of a stitched score map at or above `threshold`.

Put them before the `tiles` they should affect. Several of them combine, and a tile must pass every one. `prostate-heatmap` uses `tissue_otsu` and `roi`. `prostate-heatmap-mask` is the same pipeline with `mask_input` in place of `tissue_otsu`.

The option `min_valid_fraction` of `tiles` sets how much of a tile each mask must mark valid. At the default `0.0` any valid pixel is enough. At `0.5` more than half the tile must be valid. Regions from `roi` ignore the option. A tile only needs to share some area with one of them.

## Parameters

A parameter lets a caller change an option for one run. Declare it with a default, then bind an option to it:

```yaml
parameters:
  stride_fraction: {default: 0.5}
steps:
  - use: tiles
    tile_size: 512
    mpp: 0.468
    stride_fraction: {parameter: stride_fraction}
```

A parameter's name is yours to choose, in snake_case. It does not have to equal the option's name. The rules:

- Every parameter needs a `default`, and that is the only key it takes.
- Every declared parameter must be bound to at least one option. A binding to a parameter the file doesn't declare is an error too.
- A parameter gets its type and limits from the option it is bound to. You don't declare them. `stride_fraction` above takes a number from 0.0625 to 1 because the option of `tiles` does.
- Several options may bind to one parameter if their schemas are equal.
- The default must be a value the option accepts.

A caller sends values by name in the `parameters` object of a run request. The control plane then resolves the pipeline again with those values in place of the defaults, so every load-time check runs on what the run uses. It refuses a name the pipeline doesn't declare and a value the option or the chain refuses.

`GET /v1/pipelines` lists each pipeline's parameters with their schema and default.

## Output

`output` is one snake_case name, such as `heatmap`. Callers find the file under that name in a run's result. The value after the last step must be one item whose value type has a data format. In practice the steps end with a gather:

| Last step | Value type | Data format | File |
| --- | --- | --- | --- |
| `stitch` | `scores` | `score_grid` | `.npz` |
| `stack` | `table` | `embedding_table` | `.h5` |

A pipeline has exactly one output. [Data Formats](../reference/formats.md) describes what each file holds and how to read it.

## Inputs a Run Needs

Every run gives a `slide`. Other inputs come from the components in `steps`, which declare what they read:

| Input | Read by | Required |
| --- | --- | --- |
| `slide` | every pipeline | always |
| `region_of_interest` | `roi` | only with `roi`'s option `required: true` |
| `tissue_mask` | `mask_input` | always, when the step is present |

`region_of_interest` is a file in the `regions` data format, a GeoJSON document. `tissue_mask` is a pyramidal image over the whole slide in which any non-zero pixel means keep. You don't list inputs in the file. The reference page and `GET /v1/pipelines` show what the loader derived.

## Check the File

```bash
uv run pytest tests/catalog
```

One run reports every mistake in every file, in the format [Development Setup](development.md#check-your-change) describes.

A `tiles` step with `tile_size: 256` in front of `virchow2`, which takes 224 px tiles, fails the chain check:

```text
catalog/pipelines/my-embeddings.yaml:steps[3]: model `virchow2` takes image uint8[3,224,224] at 0.5 mpp (model virchow2), but `tiles` at steps[2] gives image uint8[3,256,256] at 0.5 mpp (tile_size: 256). A value image uint8[3,224,224] at 0.5 mpp. Hint: pick a component that takes image uint8[3,256,256] at 0.5 mpp, or put something before it that gives image uint8[3,224,224] at 0.5 mpp
```

A pipeline that ends in a model step gives many items and no file:

```text
catalog/pipelines/my-embeddings.yaml:output: `output: embeddings` cannot be written: model `virchow2` at steps[1] gives embedding float32[2,1280], many items, and a file holds one. The last step gives one item whose value type has a data format, e.g. the map of a `stitch` or the table of a `stack`. Hint: end the steps with a gather such as `stitch` or `stack`
```

A misspelt model ID lists the models that exist:

```text
catalog/pipelines/my-heatmap.yaml:steps[3].model: no model `episeg-2`. Models: episeg-1, prostate-classifier-1, prov-gigapath, virchow2. Hint: add catalog/models/episeg-2.yaml or fix the name
```

When the tests pass, regenerate the schemas and the reference pages and commit them with your file. Then run the whole suite, which also checks that the generated files are current.

```bash
PYTHONPATH=src uv run tools/generate.py
uv run pytest
```

## Deploy and Run It

Pipelines reach a cluster through the Helm chart, like models.

1. Look at `pipelines` in `deploy/helm/environments/<environment>/values.yaml`. With `["*"]`, the chart's default, every catalog file deploys. If it lists IDs, add yours.
2. Make sure the models your pipeline calls deploy too. The chart refuses to render a pipeline whose model the release leaves out, and its message names both.
3. Deploy with the [Deployment Guide](deployment-guide.md). A new pipeline file needs a `helm upgrade` and no new image. The control plane picks up the changed catalog without a restart.
4. Check that the control plane lists it:

    ```bash
    curl http://<control-plane>/v1/pipelines
    ```

`POST /v1/pipelines/<id>/run` runs the pipeline and waits for the result. `POST /v1/pipelines/<id>/schedule` queues a durable execution you can poll and cancel. The [Quick Start](../get-started/quick-start.md) walks through both with `curl`, and [HTTP API](http-api.md) has every field of the request.

## Offer It in EMPAIA

A `providers.empaia` block turns the pipeline into an EMPAIA app. The control plane registers the app with EMPAIA when it starts and again after it reloads a changed catalog. This is the block from `catalog/pipelines/prostate-heatmap.yaml`:

```yaml
providers:
  empaia:
    name: Prostate cancer heatmap
    name_short: ProstHM
    description: Classifies prostate tissue and shows the scores as a heatmap over the slide.
    modes:
      standalone:
      preprocessing:
        triggers:
          - {tissue: PROSTATE, stain: H_AND_E}
    inputs:
      region_of_interest: {type: collection, items: polygon}
    outputs:
      heatmap: {type: continuous_pixelmap}
    viewer:
      outputs:
        heatmap:
          render: shader
          label: Prostate Heatmap
          visible: true
          shader:
            type: heatmap
            params: {threshold: 65, opacity: 0.5, color: "#ffff00"}
```

| Key | Required | What it says |
| --- | --- | --- |
| `name` | yes | The app's name, 3 to 30 characters. Letters, digits, spaces, `-` and `_`. |
| `name_short` | yes | A short name, 3 to 10 characters from the same set. |
| `description` | yes | What the app finds, 3 to 900 characters. |
| `modes` | yes | `standalone`, `preprocessing` or both. A key with no value turns the mode on. |
| `inputs` | no | The EAD type of each pipeline input. |
| `outputs` | yes | The EAD type the pipeline's output is published as. |
| `viewer` | no | Display settings of the case browser, per input and output. |

**Modes.** In `standalone` mode a user starts the app on a slide. `standalone: {parameters: [stride_fraction]}` lists the pipeline parameters the user may set per job. In `preprocessing` mode EMPAIA runs the app on new slides whose tags match one of the `triggers`. Each trigger is a `tissue` and a `stain` tag, and either may be `ANY`.

**Inputs.** Each input's `type` picks a converter, which turns what EMPAIA sends into the file the pipeline reads. Without an entry, `slide` is a `wsi` and `region_of_interest` is a `rectangle`. The example lets a user draw one or more polygons instead. [Converters](../reference/components.md#converters) lists the types and their options.

**Outputs.** The key is the pipeline's `output` name, and `type` picks a publisher, which sends the output file to EMPAIA. [Publishers](../reference/components.md#publishers) lists them. `continuous_pixelmap` publishes a `score_grid`. No publisher takes an `embedding_table` yet, so an embeddings pipeline can't be an app.

The loader checks the block with the rest of the file, so mistakes EMPAIA would refuse later fail `uv run pytest tests/catalog` instead:

- Exactly one input is the slide, and every listed input is one the pipeline reads.
- Preprocessing starts a job with the slide alone. A pipeline that requires another input can only be standalone.
- Standalone parameters are parameters of the pipeline, each a bool, a number or a string, and each listed once.
- The output under `outputs` is the pipeline's `output`, and a publisher takes its value type as the given EAD type. A `continuous_pixelmap` needs a score map with one channel.
- `viewer` names only inputs and outputs the app has.

[EMPAIA Integration](../architecture/empaia.md) explains registration and how a job flows through the service.

## Next Step

If a step you need is missing from [Components](../reference/components.md), continue with [Writing a Component](writing-components.md).

## Related Guides

- [Adding a Model](adding-models.md)
- [Writing a Component](writing-components.md)
- [Deployment Guide](deployment-guide.md)
- [HTTP API](http-api.md)
- [Troubleshooting](troubleshooting.md)
- [Architecture Overview](../architecture/overview.md)
