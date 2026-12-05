# Adding a Pipeline

A pipeline is one YAML file in `catalog/pipelines/`. A typical one cuts a whole slide into tiles, sends them to a model and writes one output file. You write no Python.

You need a model in the catalog first, see [Adding a Model](adding-models.md), and a checkout set up with [Development Setup](development.md). Terms are in the [Glossary](../glossary.md).

## What a Pipeline Is

One value flows through the file's `steps`, starting as the run's slide. The value after the last step is one item, which the runner writes as the output file.

```mermaid
flowchart LR
    slide([slide]) --> masks[tissue_otsu, roi]
    masks --> tiles[tiles]
    tiles -->|many tiles| model[model]
    model -->|many scores| stitch[stitch]
    stitch --> file([one score map])
```

## Pipeline File

`catalog/pipelines/prostate-heatmap.yaml` without its comments and its `providers` block:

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

The file name is the pipeline ID: lowercase letters, digits and single hyphens. A file has five top-level keys and refuses any other:

| Key | Required | What it says |
| --- | --- | --- |
| `summary` | no | One line saying what the pipeline does. |
| `parameters` | no | What a caller may change per run. |
| `steps` | yes | The steps, in order. |
| `output` | yes | The name of the output. |
| `providers` | no | How the pipeline is offered outside the HTTP API. Today that is an EMPAIA app. |

### Start With an Existing Pipeline File

Copy the pipeline closest to yours. [Pipelines](../reference/pipelines.md) lists all of them.

- **Score map**: `prostate-heatmap.yaml` and `episeg-heatmap.yaml`.
- **Table of embeddings**: `virchow2-embeddings.yaml` and `prov-gigapath-embeddings.yaml`.

## Steps

A step has one of two forms:

- A **component step** is `{use: <name>, <option>: <value>, …}`. `use` names a transform, a split or a gather from [Components](../reference/components.md).
- A **model step** is `{model: <model id>}` and takes no other key. It sends every item to that model.

Most pipelines have the same shape:

1. Transforms on the slide that limit where tiles are cut, such as `tissue_otsu` and `roi`.
2. A **split** that turns the one slide into many items. `tiles`, the only split today, cuts grid tiles of `tile_size` pixels at `mpp` microns per pixel.
3. A model step, which maps each tile to a result.
4. A **gather** that collects the results into one item. `stitch` places score maps on one map, averaging where tiles overlap. `stack` puts embeddings into the rows of one table.

Steps can continue after a gather, as the `score_threshold` entry in the reference shows. Two model steps can follow each other when the first gives what the second takes.

### Chain Check

The loader follows the value from the slide through every step and compares value type, dtype, shape, resolution in mpp, and whether the value is one item or many. It reports the first step that takes something other than what it is given.

You match two numbers by hand: the `tile_size` and `mpp` of `tiles` must equal the height and width in the model's `input.shape` and its `input.mpp`. The **Takes** and **Gives** lines in the reference say what fits each component.

## Where Tiles Are Cut

A pipeline with only `tiles` sends every grid tile of the slide to the model, glass included.

Every item carries a validity band: where on the slide the data means anything. These steps narrow it, and `tiles` then skips tiles outside it:

- `tissue_otsu`: tissue it detects on a coarse level of the slide.
- `mask_input`: a mask the caller sends as the run input `tissue_mask`.
- `roi`: the regions the caller sends as the run input `region_of_interest`.
- `score_threshold`: cells of a stitched score map at or above `threshold`.

Put them before the `tiles` they should affect. Several combine, and a tile must pass every one. No step widens the band again.

`min_valid_fraction` of `tiles` sets how much of a tile each mask must mark valid. At the default `0.0` any valid pixel is enough. Regions from `roi` ignore the option: a tile only needs to share some area with one.

## Parameters

A parameter lets a caller change an option for one run. Declare it with a default, then bind an option to it with `{parameter: <name>}`, as `stride_fraction` in the file above. The name is yours to choose, in snake_case. The rules:

- Every parameter needs a `default`, and that is the only key it takes.
- Every declared parameter must be bound to at least one option, and every binding must name a declared parameter.
- A parameter gets its type and limits from the option it is bound to. `stride_fraction` above takes a number from 0.0625 to 1 because the option of `tiles` does.
- Several options may bind to one parameter if their schemas are equal.
- The default must be a value the option accepts.

A caller sends values by name in the `parameters` object of a run request, and every load-time check runs again on them. `GET /v1/pipelines` lists each pipeline's parameters with their schema and default.

## Output

`output` is one snake_case name, such as `heatmap`, under which callers find the file in a run's result. The last step must give one item whose value type has a data format, so the steps end with a gather:

| Last step | Value type | Data format | File |
| --- | --- | --- | --- |
| `stitch` | `scores` | `score_grid` | `.npz` |
| `stack` | `table` | `embedding_table` | `.h5` |

[Data Formats](../reference/formats.md) describes each file and how to read it.

## Inputs a Run Needs

You don't list inputs in the file. Every run gives a `slide`, and the components in `steps` declare what else they read:

| Input | Read by | Required |
| --- | --- | --- |
| `slide` | every pipeline | always |
| `region_of_interest` | `roi` | only with `roi`'s option `required: true` |
| `tissue_mask` | `mask_input` | always, when the step is present |

`region_of_interest` is a file in the `regions` data format, a GeoJSON document. `tissue_mask` is a pyramidal image over the whole slide in which any non-zero pixel means keep.

## Check the File

```bash
uv run pytest tests/catalog
```

One run reports every mistake in every file, in the format [Development Setup](development.md#check-your-change) describes.

A `tiles` step with `tile_size: 256` in front of `virchow2`, which takes 224 px tiles, fails the chain check:

```text
catalog/pipelines/my-embeddings.yaml:steps[3]: model `virchow2` takes image uint8[3,224,224] at 0.5 mpp (model virchow2), but `tiles` at steps[2] gives image uint8[3,256,256] at 0.5 mpp (tile_size: 256). A value image uint8[3,224,224] at 0.5 mpp. Hint: pick a component that takes image uint8[3,256,256] at 0.5 mpp, or put something before it that gives image uint8[3,224,224] at 0.5 mpp
```

When the tests pass, regenerate the schemas and the reference pages, commit them with your file, and run the whole suite:

```bash
PYTHONPATH=src uv run tools/generate.py
uv run pytest
```

## Deploy and Run It

1. Look at `pipelines` in `deploy/helm/environments/<environment>/values.yaml`. With `["*"]`, the chart's default, every catalog file deploys. If it lists IDs, add yours.
2. Make sure the models your pipeline calls deploy too. The chart refuses to render a pipeline whose model the release leaves out.
3. Deploy with the [Deployment Guide](deployment-guide.md). A new pipeline file needs a `helm upgrade` and no new image. The control plane picks up the changed catalog without a restart.
4. Check that the control plane lists it:

    ```bash
    curl http://<control-plane>/v1/pipelines
    ```

To run it, follow the [Quick Start](../get-started/quick-start.md). [HTTP API](http-api.md) has every field of the request.

## Offer It in EMPAIA

A `providers.empaia` block turns the pipeline into an EMPAIA app, which the control plane registers when it starts and after it reloads a changed catalog. The block from `catalog/pipelines/prostate-heatmap.yaml`:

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

**Inputs.** Each input's `type` picks a converter, which turns what EMPAIA sends into the file the pipeline reads. Without an entry, `slide` is a `wsi` and `region_of_interest` is a `rectangle`. The example lets a user draw one or more polygons instead. See [Converters](../reference/components.md#converters).

**Outputs.** The key is the pipeline's `output` name, and `type` picks a publisher, which sends the output file to EMPAIA. See [Publishers](../reference/components.md#publishers). `continuous_pixelmap` publishes a `score_grid`. No publisher takes an `embedding_table` yet, so an embeddings pipeline can't be an app.

The loader checks the block with the rest of the file:

- Exactly one input is the slide, and every listed input is one the pipeline reads.
- Preprocessing starts a job with the slide alone. A pipeline that requires another input can only be standalone.
- Standalone parameters are parameters of the pipeline, each a bool, a number or a string, and each listed once.
- The output under `outputs` is the pipeline's `output`, and a publisher takes its value type as the given EAD type. A `continuous_pixelmap` needs a score map with one channel.
- `viewer` names only inputs and outputs the app has.

[EMPAIA Integration](../architecture/empaia.md) explains registration and how a job flows.

## Next Steps

If a step you need is missing from [Components](../reference/components.md), continue with [Writing a Component](writing-components.md).

## Related Guides

- [Adding a Model](adding-models.md)
- [Writing a Component](writing-components.md)
- [Deployment Guide](deployment-guide.md)
- [HTTP API](http-api.md)
- [Troubleshooting](troubleshooting.md)
- [Architecture Overview](../architecture/overview.md)
