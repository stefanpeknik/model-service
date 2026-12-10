# Adding New Pipelines

This guide covers the path from a model in the catalog to a pipeline that runs it over whole slides: write the pipeline file, check it, and optionally offer it as an EMPAIA app.

You need the model in the catalog first, see [Adding New Models](adding-models.md). Once the pipeline file is ready, continue with the [Deployment Guide](deployment-guide.md).

## What a Pipeline Does

A pipeline is one YAML file in `catalog/pipelines/`. One value flows through its `steps`, starting as the run's slide, and the value after the last step is written as the output file:

```mermaid
flowchart LR
    S[slide] --> MK["tissue_otsu, roi<br/>(limit where tiles are cut)"]
    MK --> T["tiles<br/>(split)"]
    T -->|many tiles| MO["model<br/>(model step)"]
    MO -->|many scores| ST["stitch<br/>(gather)"]
    ST --> O[one score map]
```

## Start With an Existing Implementation

Do not start from an empty file. Copy the closest pipeline file in `catalog/pipelines/` and adapt it.

- **Score map**: `prostate-heatmap.yaml` and `episeg-heatmap.yaml`.
- **Score map inside a given mask**: `prostate-heatmap-mask.yaml`.
- **Table of embeddings**: `virchow2-embeddings.yaml` and `prov-gigapath-embeddings.yaml`.

[Pipelines](../reference/pipelines.md) shows each of them in full.

## Pipeline File

Create a new file in `catalog/pipelines/` (for example `catalog/pipelines/my-heatmap.yaml`). The file name is the pipeline ID: lowercase letters, digits and single hyphens. You write no Python.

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

| Key | Required | What it says |
| --- | --- | --- |
| `summary` | no | One line saying what the pipeline does. |
| `parameters` | no | What a caller may change per run. |
| `steps` | yes | The steps, in order. |
| `output` | yes | The name of the output. |
| `providers` | no | How the pipeline is offered outside the HTTP API: an EMPAIA app. |

Any other key is an error.

### `steps`

A step has one of two forms:

- A **component step** is `{use: <name>, <option>: <value>, …}`. `use` names a transform, a split or a gather from [Components](../reference/components.md).
- A **model step** is `{model: <model id>}` and takes no other key. It sends every item to that model.

Most pipelines have the same shape:

1. Transforms on the slide that limit where tiles are cut, see [Where Tiles Are Cut](#where-tiles-are-cut).
2. A **split** that turns the one slide into many items. `tiles` cuts grid tiles of `tile_size` pixels at `mpp` microns per pixel.
3. A model step, which maps each tile to a result. Two model steps can follow each other when the first gives what the second takes.
4. A **gather** that collects the results into one item. `stitch` places score maps on one map, averaging where tiles overlap. `stack` puts embeddings into the rows of one table.

Steps can continue after a gather. `score_threshold` after a `stitch`, followed by another `tiles` and model, cuts the slide again only where the first model scored high.

The loader follows the value from the slide through every step and reports the first step that takes something other than it is given: value type, dtype, shape, resolution, and one item or many. In practice that means the `tile_size` and `mpp` of `tiles` must equal the height and width in the model's `input.shape` and its `input.mpp`. Cut tiles at the encoder's input size rather than adding a [`resize`](../reference/components.md#resize-transform) step: `resize` changes the magnification, and the `mpp` check does not see it.

### Where Tiles Are Cut

A pipeline with only `tiles` sends every grid tile of the slide to the model, glass included. These steps narrow where tiles are cut:

- `tissue_otsu`: tissue it detects on a coarse level of the slide.
- `mask_input`: a mask the caller sends as the run input `tissue_mask`.
- `roi`: the regions the caller sends as the run input `region_of_interest`.
- `score_threshold`: cells of a stitched score map at or above `threshold`.

Put them before the `tiles` they should affect. Several combine, and a tile must pass every one. `min_valid_fraction` of `tiles` sets how much of a tile each mask must mark valid; at the default `0.0` any valid pixel is enough. A tile only needs to share some area with one `roi` region.

### `parameters`

Declare a parameter with a default, then bind an option to it with `{parameter: <name>}`, as `stride_fraction` in the file above.

- Every parameter needs a `default`, and that is its only key.
- Every declared parameter is bound to at least one option, and every binding names a declared parameter.
- A parameter gets its type and limits from the option it is bound to: `stride_fraction` takes a number from 0.0625 to 1 because the option of `tiles` does.

A caller sends values by name in a run request's `parameters`, see [HTTP API](http-api.md#step-5-change-a-parameter).

### `output`

`output` is one snake_case name, such as `heatmap`, under which callers find the file in a run's result. The last step must give one item whose value type has a data format: a gather comes last, or a step after it that keeps one item.

- `stitch` gives `scores`, written as a `score_grid` `.npz` file.
- `stack` gives `table`, written as an `embedding_table` `.h5` file.

[Data Formats](../reference/formats.md) describes each file and how to read it.

### Inputs a Run Needs

You don't list inputs in the file. Every run gives a `slide`, and the steps declare what else they read:

- `slide`: read by every pipeline, always required.
- `region_of_interest`: read by `roi`, required only with `roi`'s option `required: true`.
- `tissue_mask`: read by `mask_input`, required whenever the step is present.

`region_of_interest` is a GeoJSON file in the `regions` data format. `tissue_mask` is a pyramidal image over the whole slide in which any non-zero pixel means keep.

## Check the File

A new file needs the `# yaml-language-server: $schema=…` first line that `tools/generate.py` writes, so run it first:

```bash
PYTHONPATH=src uv run tools/generate.py
uv run pytest tests/catalog
```

Without that line, `test_every_catalog_file_fits_the_schema_it_names` fails with a `KeyError`.

A `tiles` step with `tile_size: 256` in front of `virchow2`, which takes 224 px tiles, fails like this:

```text
catalog/pipelines/my-embeddings.yaml:steps[3]: model `virchow2` takes image uint8[3,224,224] at 0.5 mpp (model virchow2), but `tiles` at steps[2] gives image uint8[3,256,256] at 0.5 mpp (tile_size: 256). ...
```

When it passes, regenerate the schemas and `docs/reference/` and commit them with your file, as [Development Setup](development.md#check-your-change) describes.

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

- **Modes.** In `standalone` mode a user starts the app on a slide; `standalone: {parameters: [stride_fraction]}` lists the parameters the user may set. In `preprocessing` mode EMPAIA runs the app on new slides whose tags match one of the `triggers`, with the slide alone, so a pipeline that requires another input can only be standalone. An optional input such as `region_of_interest` is fine: preprocessing runs without it, over the whole slide. A trigger's `tissue` and `stain` are EMPAIA tag IDs from `src/model_service/providers/empaia/tags.csv`, or `ANY`.
- **Inputs.** Each input's `type` picks a [converter](../reference/components.md#converters). Without an entry, `slide` is a `wsi` and `region_of_interest` is a `rectangle`.
- **Outputs.** The key is the pipeline's `output` name and `type` picks a [publisher](../reference/components.md#publishers). `continuous_pixelmap` publishes a one-channel `score_grid`. No publisher takes an `embedding_table` yet, so an embeddings pipeline can't be an app.
- **Viewer.** An output takes `render` (`shader`, `background`, `metric` or `none`), `visible` and `shader`. Which keys fit which EAD type is the case browser's schema, `src/model_service/providers/empaia/ead/aigopath-viewer.schema.json`, checked when the control plane builds the app.

[EMPAIA Integration](../architecture/empaia.md) explains registration and how a job flows.

## Next Step

After the pipeline file is ready, continue with the [Deployment Guide](deployment-guide.md). A new pipeline file needs a `helm upgrade` and no new image. Check that `pipelines` in your environment's `values.yaml` includes it, and that the models it calls deploy too: the chart refuses to render a pipeline whose model the release leaves out. To run it, see [HTTP API](http-api.md).

If a step you need is missing from [Components](../reference/components.md), continue with [Writing Components](writing-components.md).

## Related Guides

- [Adding New Models](adding-models.md)
- [Writing Components](writing-components.md)
- [Deployment Guide](deployment-guide.md)
- [HTTP API](http-api.md)
- [Troubleshooting](troubleshooting.md)
- [Architecture Overview](../architecture/overview.md)
