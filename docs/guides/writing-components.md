# Writing a Component

Catalog files name components with `{use: <name>, …options}`. Check [Components](../reference/components.md) first. When a piece is missing, you write it as one class in one file under `src/components/`, with one test, and touch nothing in `src/model_service/`.

You need a working checkout first. See [Development Setup](development.md).

## Pick the Kind and the Folder

A component's kind decides where a catalog file may name it, and its folder must match the kind.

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

Each base class in `src/components/_kinds/` documents the methods you write. Import from the package itself: `from components import Transform, Options, Value`.

## Start From the Template

`src/components/_templates/` holds one file per kind: `loader.py`, `runtime.py`, `transform.py`, `item_transform.py`, `split.py`, `gather.py`, `converter.py`, `publisher.py`. Copy the one for your kind into its folder, rename the file, then replace `my_component`, `MyComponent` and the `<placeholders>`.

Every template passes its kind's conformance suite as copied.

## Anatomy of a Component

The smallest real component is `src/components/transforms/sigmoid.py`:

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
    size: int = Field(
        gt=0, description="The edge of the centre square kept, in pixels.", strict=True
    )


class CenterCrop(Transform):
    name = "center_crop"
    Options = CenterCropOptions
    example_options: ClassVar[dict[str, Any]] = {"size": 224}
    takes: ClassVar[Value] = Value(type="image", dtype="uint8", shape=(3, None, None))
    gives: ClassVar[Value] = Value(
        type="image", dtype="uint8", shape=(3, "size", "size")
    )
    options: CenterCropOptions
```

- **`name`** is what catalog files write after `use:`. It is snake_case and unique within its kind.
- **`Options`** derives from `components.Options`, a pydantic model that refuses unknown keys, NaN and infinity. Every field needs `Field(description=…)`, which becomes the option's row in the reference. Constraints are checked when a catalog file loads. `self.options` is the validated instance.
- **`example_options`** must validate against `Options`. The conformance suite builds the component from them and the reference shows them.
- **`takes` and `gives`** declare the value as `Value(type, dtype, shape, count, resolution)`.
    - `type` names a value type. `None` in `takes` accepts any; `None` in `gives` keeps the type taken.
    - `shape` leaves out the batch axis. A dimension is a number, `None` for any size, the name of one of the component's options (`"size"` above), or a name that `takes` binds and `gives` reuses. A `shape` of `None` is any rank; in `gives` it keeps the shape taken.
    - `count` is `"many"` (the default) or `"one"`. A `Transform` follows whatever count comes before it.
    - `resolution` is microns per pixel where known. `None` in `gives` keeps the resolution taken when the type is kept.
- **The class docstring** is the component's entry in the reference. Show the YAML that uses it.
- **Heavy imports** (torch, ONNX Runtime, OpenSlide, pyvips) go inside methods. The control plane imports every component and runs without those libraries.

A wrong declaration fails at import. An option needs nothing extra to be bound to a pipeline parameter.

## How a Component Is Found

`model_service.registry.default_registry()` imports every module in each kind's folder and registers each class that sets `name`. The scan fails, naming the fix, when a component sits in another kind's folder or directly in `src/components/`, shares a name within its kind, or still has the template's name.

Modules whose name starts with `_` are skipped. Shared bases such as `transforms/_narrowing.py` live there.

## `Transform` or `ItemTransform`

A `Transform` implements `__call__(values)` on a bare array, one value per item stacked on the first axis, and returns one value per item in order. A model's `pre:` and `post:` can name it as well as a pipeline's `steps:`.

An `ItemTransform` implements `transform(items, run)` and gets the items with their keys, placements and validity band, plus the run's slide and inputs. It is a pipeline step only. Its `takes` and `gives` must state the same `count`. `read_level` and `score_threshold` are examples.

## Splits and Gathers

What flows is `Items`: `keys`, `values` (`(items, *shape)`), one `Placement` per item and a `validity` band. A `Placement` is a window of a slide level in that level's pixels. The run is a `RunContext`: `run.slide()` opens the slide on first use, `run.level_placement(level)` gives a whole level as a placement, and `run.inputs` holds the local paths of the run's inputs by name.

**A split** implements `cut(item, run)` as a context manager that yields a `Cut`:

- `grid`: a `Grid` describing how the item was cut. `grid.tile(key)` is the placement of one tile.
- `keys`: every position in run order, `(y, x)` tile corners.
- `load(key)`: reads the items at one key. It returns no item for a position the band rules out (`item.validity.passes(grid.tile(key))`).

**A gather** keeps state for one run:

- `open(grid, value, producer)` is called once before any batch. `producer` is the last model between the split and the gather, or `None`.
- `add(items)` is called per batch, in key order.
- `close()` returns one item keyed `()`, placed over `grid.source`.
- `release()` removes what backs the result. The runner calls it once the next stage has read the result, or instead of `close` when the run fails.

Two optional methods apply to every chained component:

- `link(incoming)` returns the `Contract` for the value before it. Override it when the declaration depends on what the component follows, as `tiles` does.
- `check(incoming, producer)` returns a `Problem` for a value the component cannot use although it fits `takes`, as `stitch` and `stack` do.

A component that reads a run input beside the slide declares it in `inputs()`, which returns each input's name and whether it is required (`roi` returns `{REGION_OF_INTEREST: self.options.required}`).

The real implementations are `src/components/splits/tiles.py`, `src/components/gathers/stitch.py` and `src/components/gathers/stack.py`.

## Validity Band and Narrowing Transforms

Every `Items` carries a `Validity` band: the places where its data means anything, everywhere by default. `band.narrow_raster(pixels, placement)` and `band.narrow_regions(polygons)` return a smaller band; nothing widens one. `band.passes(placement, min_fraction)` answers whether a tile window is valid enough.

A step that limits where later steps work is an item transform from the slide to the slide that returns its input with a narrower band. Derive from `SlideNarrowing` (`src/components/transforms/_narrowing.py`) and implement one method, as `roi` does:

```python
def narrowed(self, band: Validity, run: RunContext) -> Validity:
    from components.slides.tile_reader import read_regions

    path = run.inputs.get(REGION_OF_INTEREST)
    if path is None:
        return band
    return band.narrow_regions(r.geometry for r in read_regions(path))
```

Only a transform that gives the slide may change the band. The conformance suite checks that.

## Loaders and Runtimes

A **loader** implements:

- `fetch(cache_dir) -> Path`: make the weights available locally and return the file or directory. `cache_dir` may be reused across restarts.
- `revision() -> str`: name the exact weights, for the model's `describe()` reply.
- `expected_revision() -> str | None` (optional): the revision the options pin. The pipeline runner refuses weights that changed under the same options. Return `None` when the options do not pin the content.

A **runtime** implements `load(path, context) -> BatchFunction`: load the weights at `path` and return a function from a batch array to a batch array of the same length. `context` is a `RuntimeContext`:

- `cache_dir`: a directory for compiled artifacts such as TensorRT engines, one per model digest. It may not exist yet.
- `shape`: one item's input shape without the batch axis.
- `max_batch_size`: the largest batch the function will be given.

Override `active_providers()` when the runtime can fall back silently (TensorRT to CUDA to CPU), so `describe()` shows what it got.

The model host owns batching and the input and output guards, so a runtime does not batch, pad or validate.

## Value Types and Data Formats

A value type is a module in `src/components/value_types/`, not a component. The module's name is the type's name, and it sets `VALUE_TYPE = ValueType(description="…")`, as `image.py` does. A type a pipeline can end in also declares a `Format` and a writer. From `scores.py`:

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

- The media type is `application/vnd.rationai.<type_name>+<container>; version=<version>`.
- `writer(path, item)` writes one item of the type.
- Put a `read(path, media_type)` beside it that starts with `FORMAT.require(media_type)`, so a reader refuses a version it does not know.
- A layout change bumps `version`.
- The module docstring is the format's page in [Data Formats](../reference/formats.md).

To produce a new kind of file, add the value type and a gather whose `gives` names it.

## EMPAIA Converters and Publishers

These two kinds are named by `type:` under a pipeline's `providers.empaia`, not by `use:`.

- A **converter** (`InputConverter`) sets `ead_type` and implements `io_fragment(item)`, the input's entry in the app description, and `materialize(gateway, item, directory)`, which fetches the job's input into a file in `directory`.
- A **publisher** (`Publisher`) sets `reads_type` (the value type whose file it reads) and `emits` (the EAD types it can publish as), and implements `io_fragment(item)` and `prepare(gateway, item, artifact, media_type)`. `prepare` reads and checks everything, writes nothing, and returns the commit that performs the write. An optional `check(value)` refuses an output at load time.

Both reach the job only through `EmpaiaJobGateway` and raise `EmpaiaGatewayError` with a message that is safe to show the job's user. Components never import `model_service`. See [EMPAIA Integration](../architecture/empaia.md).

## Test the Component

The conformance suite runs on every registered component, so yours is covered as soon as the file is in its folder:

```bash
uv run pytest tests/components/test_conformance.py
```

Some kinds need a table entry first:

- A loader or runtime needs an entry under its name in `tests/components/helpers/offline.py` (`LOADERS`: options that fetch a given local file; `RUNTIMES`: a function that writes tiny weights and a batch for them). Without one, only the declaration is checked and the test is skipped.
- A converter for a new EAD type adds example data to `EXAMPLE_INPUTS`, and a publisher of a new data format adds a sample writer to `SAMPLES`, both in `tests/components/helpers/empaia.py`.

Then add a test of what your component computes, as `tests/components/test_transforms.py` does:

```python
out = run_component(Softmax, logits)
```

`run_component(Component, data, options={…})` builds the transform from the options (or its `example_options`) and calls it. The other helpers in `tests/components/helpers/`:

- `fake_slide(path)`: a small tiled TIFF that OpenSlide and pyvips open.
- `positional_slide(path)`: a pyramidal slide whose pixels spell their own position.
- `mask_file(path, pixels)`: a yes/no mask file for the `tissue_mask` input.
- `splitting.run_split(split, {"slide": path})`: cut the slide and load every position.
- `FakeHandle(compute)`: a stand-in for a served model whose output is `compute(tile)`.

## Regenerate and Run the Suite

```bash
PYTHONPATH=src uv run tools/generate.py
uv run pytest
```

Commit what the generator writes; `tests/test_generated.py` fails until you do. Never edit `docs/reference/` by hand.

Then name the component in a catalog file and check that file with `uv run pytest tests/catalog`.

## Next Steps

A component is code, so deploying it needs new images. Continue with the [Deployment Guide](deployment-guide.md).

## Related Guides

- [Development Setup](development.md)
- [Adding a Model](adding-models.md)
- [Adding a Pipeline](adding-pipelines.md)
- [Deployment Guide](deployment-guide.md)
- [Architecture Overview](../architecture/overview.md)
