# Writing a Component

This guide covers how to write a new component: pick its kind, copy the template, declare what it takes and gives, and test it.

Catalog files name components with `{use: <name>, …options}`. Most models and pipelines need no new code, so check [Components](../reference/components.md) first. When the piece you need is missing, you write it as one class in one file under `src/components/`, with one test. You do not touch the catalog loader, the model host or the pipeline runner. A folder scan finds the class and the generator lists it in the reference.

You need a working checkout first. See [Development Setup](development.md).

## Pick the Kind and the Folder

A component's kind decides where a catalog file may name it, and the folder it lives in must match the kind.

| You need | Kind (base class) | Folder in `src/components/` | Where a catalog file names it |
| --- | --- | --- | --- |
| Weights from a new source | loader (`Loader`) | `loaders/` | a model's `loader:` |
| A new way to run weights | runtime (`Runtime`) | `runtimes/` | a model's `runtime:` |
| A change to each item's value | transform (`Transform`) | `transforms/` | a model's `pre:` and `post:`, a pipeline's `steps:` |
| A step that needs tile positions, the validity band or the run | item transform (`ItemTransform`) | `transforms/` | a pipeline's `steps:` only |
| A new way to cut one item into many | split (`Split`) | `splits/` | a pipeline's `steps:` |
| A new way to collect many items into one | gather (`Gather`) | `gathers/` | a pipeline's `steps:` |
| A new output file format | value type (not a component) | a module in `value_types/` | a `Value`'s `type` |
| A new EMPAIA input type | converter (`InputConverter`) | `providers/empaia/converters/` | `providers.empaia.inputs` |
| A new EMPAIA output type | publisher (`Publisher`) | `providers/empaia/publishers/` | `providers.empaia.outputs` |

Each base class in `src/components/_kinds/` states its `folder` and its `slots` (the catalog keys that take it) and documents the methods you write. Import the base classes and their types from the package itself: `from components import Transform, Options, Value`.

## Start From the Template

`src/components/_templates/` holds one file per kind, and two for transforms: `loader.py`, `runtime.py`, `transform.py`, `item_transform.py`, `split.py`, `gather.py`, `converter.py`, `publisher.py`. Copy the one for your kind into its folder, rename the file, then replace `my_component`, `MyComponent` and the `<placeholders>`.

Every template passes its kind's conformance suite as copied (`tests/components/test_templates.py` checks that), so the first failure you see comes from your change. The scan refuses a component still named `my_component`.

## Anatomy of a Component

The smallest real component is the `sigmoid` transform, `src/components/transforms/sigmoid.py`:

```python
"""The `sigmoid` transform: logits into independent probabilities."""

from __future__ import annotations

from typing import ClassVar

import numpy as np

from components import Transform, Value


class Sigmoid(Transform):
    """Maps each logit to a probability on its own.

    `post: [{use: sigmoid}]` for a binary or multi-label classifier exported without
    its sigmoid.
    """

    name = "sigmoid"
    takes: ClassVar[Value] = Value(type=None, dtype="float32", shape=None)
    gives: ClassVar[Value] = Value(type=None, dtype="float32", shape=None)

    def __call__(self, values: np.ndarray) -> np.ndarray:
        """Replace each logit with its sigmoid.

        Args:
            values: Logits of any shape per item.

        Returns:
            Probabilities, in the same shape.
        """
        return (1 / (1 + np.exp(-values))).astype(np.float32)
```

A component with options adds a pydantic model. From `src/components/transforms/center_crop.py`:

```python
class CenterCropOptions(Options):
    """Options of the `center_crop` transform.

    Attributes:
        size: The edge of the square kept, in pixels.
    """

    size: int = Field(
        gt=0, description="The edge of the centre square kept, in pixels.", strict=True
    )


class CenterCrop(Transform):
    """Keeps the centre square of each uint8 tile, as torchvision's `CenterCrop`.
    ...
    """

    name = "center_crop"
    Options = CenterCropOptions
    example_options: ClassVar[dict[str, Any]] = {"size": 224}
    takes: ClassVar[Value] = Value(type="image", dtype="uint8", shape=(3, None, None))
    gives: ClassVar[Value] = Value(
        type="image", dtype="uint8", shape=(3, "size", "size")
    )
    options: CenterCropOptions
```

What each part is for:

- **`name`** is what catalog files write after `use:`. It is snake_case, and two components of one kind cannot share one.
- **`Options`** derives from `components.Options`, a pydantic model that refuses unknown keys, NaN and infinity. Every field needs `Field(description=…)`: the description is the option's row in the reference and the hover text in an editor. Constraints (`gt=0`, `Literal`, a `model_validator`) are checked when a catalog file loads, so a bad value is reported against the file, not at the first run. `self.options` is the validated instance; the `options: CenterCropOptions` annotation only tells the type checker which model it is.
- **`example_options`** must validate against `Options`. The conformance suite builds the component from them and the reference shows them as the example.
- **`takes` and `gives`** declare the value as `Value(type, dtype, shape, count, resolution)`. The catalog check walks a file's chain with them and tells its author that a component does not fit before anything runs.
    - `type` is the name of a value type (`image`, `scores`, `embedding`, …). `None` in `takes` accepts any; `None` in `gives` keeps the type taken.
    - `shape` leaves out the batch axis. A dimension is a number, `None` for any size, the name of one of the component's options (`"size"` above takes the option's value), or a name that `takes` binds and `gives` reuses (`normalize` takes `uint8[3,height,width]` and gives `float32[3,height,width]`). A `shape` of `None` is any rank; in `gives` it keeps the shape taken.
    - `count` is `"many"` (the default) or `"one"`. A `Transform` ignores it and follows whatever count comes before it.
    - `resolution` is microns per pixel where known. `None` in `gives` keeps the resolution taken when the type is kept.
- **The class docstring** is the component's entry in the reference. Say what it does and show the YAML that uses it.
- **Heavy imports** (torch, ONNX Runtime, OpenSlide, pyvips) go inside methods, never at the top of the module. The control plane imports every component to check catalog files and runs without those libraries. NumPy and pydantic are fine at the top.

A wrong declaration fails when the class is created, so at import: a name that is not snake_case, an `Options` that does not derive from the base, a `takes` or `gives` that is not a `Value`, or an abstract method left undefined.

An option needs nothing extra to be bound to a pipeline parameter. A pipeline file writes `size: {parameter: <name>}`, the loader fills in the value before the options are validated, and the parameter takes its schema from your field. See [Adding a Pipeline](adding-pipelines.md).

## How a Component Is Found

Nothing lists components by hand. `model_service.registry.default_registry()` imports every module in each kind's folder and registers each class that sets `name`, under its kind and name. The scan fails, naming the fix, when:

- a component sits in another kind's folder, or directly in `src/components/`;
- two components of one kind share a name;
- a component still has the template's name.

Modules whose name starts with `_` are skipped, which is where shared bases such as `transforms/_narrowing.py` live. Importing `components` itself scans nothing.

## `Transform` or `ItemTransform`

A `Transform` implements `__call__(values)` on a bare array, one value per item stacked on the first axis, and returns one value per item in order. It never sees where a tile sits. Because it needs nothing else, a model's `pre:` and `post:` can name it as well as a pipeline's `steps:`.

An `ItemTransform` implements `transform(items, run)` and gets the items with their keys, placements and validity band, plus the run's slide and inputs. It is a pipeline step only; the loader refuses it in a model's `pre:` or `post:`. Its `takes` and `gives` must state the same `count`. `read_level` and `score_threshold` are examples.

Use `Transform` unless you need placements, the band or the run.

## Splits and Gathers

A pipeline is one chain. A transform keeps the number of items, a split turns one item into many, a gather turns many into one. The kind fixes the counts: a `Split` whose `takes` is not `count="one"` fails at import.

What flows is `Items`: `keys`, `values` (`(items, *shape)`), one `Placement` per item and a `validity` band. A `Placement` is a window of a slide level in that level's pixels, with the level's downsample, whole size and microns per pixel, and the data's `scale` (data pixels per level pixel). The run is a `RunContext`: `run.slide()` opens the slide on first use, `run.level_placement(level)` gives a whole level as a placement, and `run.inputs` holds the local paths of the run's inputs by name.

**A split** implements `cut(item, run)` as a context manager that yields a `Cut`:

- `grid`: a `Grid` describing how the item was cut (`source` placement, tile extent, stride, mpp). `grid.tile(key)` is the placement of one tile.
- `keys`: every position in run order, `(y, x)` tile corners.
- `load(key)`: reads the items at one key. It returns no item for a position the band rules out (`item.validity.passes(grid.tile(key))`); the key still counts toward progress.

**A gather** keeps state for one run:

- `open(grid, value, producer)` is called once before any batch. `producer` is the last model between the split and the gather, or `None`.
- `add(items)` is called per batch, in key order.
- `close()` returns one item keyed `()`, placed over `grid.source`. Its data may be a memory-mapped temporary file.
- `release()` removes what backs the result. The runner calls it once the next stage has read the result, or instead of `close` when the run fails.

Two optional methods apply to every chained component:

- `link(incoming)` returns the `Contract` (what it takes and gives) for the value before it. Override it when the declaration depends on what the component follows, as `tiles` does for a slide or a score map.
- `check(incoming, producer)` returns a `Problem` for a value the component cannot use although it fits `takes`. `stitch` and `stack` use it. The catalog reports it at the step when the file loads.

A component that reads a run input beside the slide declares it in `inputs()`, which returns each input's name and whether it is required (`roi` returns `{REGION_OF_INTEREST: self.options.required}`). The pipeline's inputs are derived from these.

The real implementations are `src/components/splits/tiles.py`, `src/components/gathers/stitch.py` and `src/components/gathers/stack.py`.

## Validity Band and Narrowing Transforms

Every `Items` carries a `Validity` band: the places where its data means anything, everywhere by default. A band holds yes/no rasters placed on slide levels and optional polygons in level-0 pixels. It only narrows: `band.narrow_raster(pixels, placement)` and `band.narrow_regions(polygons)` return a smaller band, and nothing widens one. `band.passes(placement, min_fraction)` answers whether a tile window is valid enough; do not re-implement that geometry.

A step that limits where later steps work (tissue detection, a drawn region, a mask file) is an item transform from the slide to the slide that returns its input with a narrower band. Derive from `SlideNarrowing` (`src/components/transforms/_narrowing.py`) and implement one method. `roi` is the whole pattern:

```python
def narrowed(self, band: Validity, run: RunContext) -> Validity:
    from components.slides.tile_reader import read_regions

    path = run.inputs.get(REGION_OF_INTEREST)
    if path is None:
        return band
    return band.narrow_regions(r.geometry for r in read_regions(path))
```

Only a transform that gives the slide may change the band. Any other transform passes on the band it was given, and the conformance suite checks that.

## Loaders and Runtimes

A **loader** implements:

- `fetch(cache_dir) -> Path`: make the weights available locally and return the file or directory. `cache_dir` may be reused across restarts.
- `revision() -> str`: name the exact weights, for the model's `describe()` reply (`weights_revision`). After `fetch` it may include a checksum of what was downloaded.
- `expected_revision() -> str | None` (optional): the revision the options pin. The pipeline runner compares it with `describe()` and refuses weights that changed under the same options. Return `None` when the options do not pin the content.

A **runtime** implements `load(path, context) -> BatchFunction`: load the weights at `path` and return a function from a batch array to a batch array of the same length. `context` is a `RuntimeContext`:

- `cache_dir`: a directory for compiled artifacts such as TensorRT engines. It is `<cache root>/<model id>/<first 12 hex digits of the model's digest>`, so a changed model never reuses a stale artifact. It may not exist yet.
- `shape`: one item's input shape without the batch axis.
- `max_batch_size`: the largest batch the function will be given.

Override `active_providers()` when the runtime can fall back silently (for example TensorRT to CUDA to CPU), so `describe()` shows what it got.

The model host owns batching and the input and output guards. A runtime does not batch, pad or validate.

## Value Types and Data Formats

A value type is a module in `src/components/value_types/`, not a component. The module's name is the type's name, and the package finds it by scanning for a `VALUE_TYPE`. A type without a file form is three lines (`image.py`):

```python
from components.value_types.declaration import ValueType

VALUE_TYPE = ValueType(description="uint8 RGB pixels, shaped (3, height, width).")
```

A type a pipeline can end in also declares a `Format` and a writer. From `scores.py`:

```python
FORMAT = Format(
    name="score_grid",
    version=1,
    extension="npz",
    type_name="score-grid",
    container="npz",
)

VALUE_TYPE = ValueType(
    description="…",
    format=FORMAT,
    writer=write_item,
)
```

- The media type follows from the format: `application/vnd.rationai.<type_name>+<container>; version=<version>`.
- `writer(path, item)` writes one item of the type. The pipeline runner calls it for the pipeline's final value, into a staging directory, and moves the file into place only when the whole run succeeded.
- Put a `read(path, media_type)` beside it that starts with `FORMAT.require(media_type)`, so a reader refuses a version it does not know. Publishers and callers read the file with the same module.
- A layout change bumps `version`.
- The module docstring is the format's page in [Data Formats](../reference/formats.md).

To produce a new kind of file, add the value type and write a gather whose `gives` names it. A pipeline's `output` must be one item whose value type has a format.

## EMPAIA Converters and Publishers

These two kinds are named by `type:` under a pipeline's `providers.empaia`, not by `use:`.

- A **converter** (`InputConverter`) sets `ead_type` and implements `io_fragment(item)`, the input's entry in the app description, and `materialize(gateway, item, directory)`, which fetches the job's input into a file in `directory`.
- A **publisher** (`Publisher`) sets `reads_type` (the value type whose file it reads) and `emits` (the EAD types it can publish as), and implements `io_fragment(item)` and `prepare(gateway, item, artifact, media_type)`. `prepare` reads and checks everything, writes nothing, and returns the commit that performs the write. An optional `check(value)` refuses an output at load time.

Both reach the job only through `EmpaiaJobGateway` and raise `EmpaiaGatewayError` with a message that is safe to show the job's user. Components never import `model_service`. How the provider uses them is in [EMPAIA Integration](../architecture/empaia.md).

## Test the Component

`tests/components/test_conformance.py` runs the conformance suite of your kind on every registered component, so yours is covered as soon as the file is in its folder. Run it alone with:

```bash
uv run pytest tests/components/test_conformance.py
```

For every kind it checks the docstring, a description on every option, that `example_options` validate and that named sizes in `gives` name an option or a size in `takes`. Then it runs the component the way its kind is used: a transform keeps every item and gives what it declares; a split cuts ordered, distinct keys; a gather collects an empty batch and some batches into one item and releases cleanly; a loader fetches a local file and reports its revision; a runtime loads tiny weights into a function that keeps the batch length; a converter and a publisher run against a fake EMPAIA job.

Some kinds need a table entry before the suite can exercise them:

- A loader or runtime needs an entry under its name in `tests/components/helpers/offline.py` (`LOADERS`: options that fetch a given local file; `RUNTIMES`: a function that writes tiny weights and a batch for them). Without one, only the declaration is checked and the test is reported as skipped with the component's name.
- A converter for a new EAD type adds example data to `EXAMPLE_INPUTS`, and a publisher of a new data format adds a sample writer to `SAMPLES`, both in `tests/components/helpers/empaia.py`.

Then add a test of what your component computes. `tests/components/helpers/` runs a component without Ray or a cluster. A transform test, from `tests/components/test_transforms.py`:

```python
import numpy as np

from components.transforms.softmax import Softmax
from tests.components.helpers import run_component


def test_softmax_turns_each_rows_logits_into_probabilities() -> None:
    logits = np.array([[0.0, 0.0], [3.0, 0.0]], dtype=np.float32)

    out = run_component(Softmax, logits)

    expected = [[0.5, 0.5], [1 / (1 + np.exp(-3)), np.exp(-3) / (1 + np.exp(-3))]]
    np.testing.assert_allclose(out, expected, rtol=1e-6)
```

`run_component(Component, data, options={…})` builds the transform from the options (or its `example_options`) and calls it. The other helpers:

- `fake_slide(path)`: a small tiled TIFF that OpenSlide and pyvips open.
- `positional_slide(path)`: a pyramidal slide whose pixels spell their own position, to tell where a tile came from.
- `mask_file(path, pixels)`: a yes/no mask file for the `tissue_mask` input.
- `splitting.run_split(split, {"slide": path})`: cut the slide (or an item you pass) and load every position.
- `FakeHandle(compute)`: a stand-in for a served model whose output is `compute(tile)`.

## Regenerate and Run the Suite

Regenerate the reference and schemas, then run the whole suite:

```bash
PYTHONPATH=src uv run tools/generate.py
uv run pytest
```

`tools/generate.py` rewrites `docs/reference/components.md` (your docstring, the options table, `takes` and `gives`, the catalog files that use the component), `docs/reference/formats.md` for a new format, and the JSON Schemas in `catalog/.schemas/` that give editors completion for your options. Commit what it writes; `tests/test_generated.py` fails until you do. Never edit `docs/reference/` by hand.

Then name the component in a catalog file and check that file with `uv run pytest tests/catalog`.

## Next Step

A component is code, so deploying it needs new images. A catalog file that uses it deploys with a chart upgrade once those images run. Continue with the [Deployment Guide](deployment-guide.md).

## Related Guides

- [Development Setup](development.md)
- [Adding a Model](adding-models.md)
- [Adding a Pipeline](adding-pipelines.md)
- [Deployment Guide](deployment-guide.md)
- [Architecture Overview](../architecture/overview.md)
