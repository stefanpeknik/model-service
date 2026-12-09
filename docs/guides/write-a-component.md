# Write a component

Catalog files name components with `{use: <name>, …}`. When the piece you
need doesn't exist, write it as one small class in one file, with one test.
You don't touch the catalog loader, the host or the runner: a folder scan
finds the new class, checks its declaration and lists it in the reference
docs.

## Pick the kind and the folder

Everything you write lives in `src/components/`. The kind decides where a
catalog file may name the component, and its folder there must match it:

| You need | Kind | Folder in `src/components/` |
| --- | --- | --- |
| Weights from somewhere new | loader | `loaders/` |
| A new way to run weights | runtime | `runtimes/` |
| A transform of each item's value, in a model's `pre:`/`post:` or as a pipeline step | transform (`Transform`) | `transforms/` |
| A transform that needs where items sit, their band or the run (pipeline steps only) | transform (`ItemTransform`) | `transforms/` |
| A new way to cut one item into many (tiles of a slide, of regions, of a map) | split | `splits/` |
| A new way to collect many items into one (stitch, stack) | gather | `gathers/` |
| A new file format for a pipeline's final value | value type | a module in `src/components/value_types/` (see [How a final value becomes a file](#how-a-final-value-becomes-a-file)) |
| A new EMPAIA input or output type | converter, publisher | `providers/empaia/converters/`, `providers/empaia/publishers/` |

Each kind's base class in `src/components/_kinds/` names both: its `slots`
and its `folder`. A component in the wrong folder fails the scan with an
error naming the folder it belongs in.

Start from your kind's template in
[src/components/_templates/](../../src/components/_templates/):
[loader](../../src/components/_templates/loader.py),
[runtime](../../src/components/_templates/runtime.py),
[transform](../../src/components/_templates/transform.py),
[item transform](../../src/components/_templates/item_transform.py),
[split](../../src/components/_templates/split.py),
[gather](../../src/components/_templates/gather.py),
[converter](../../src/components/_templates/converter.py) or
[publisher](../../src/components/_templates/publisher.py). Copy it into the
folder, then replace `my_component`, `MyComponent` and the `<placeholders>`.
Each template passes its kind's conformance suite as copied
(`tests/components/test_templates.py` checks that), so the suite's first
failure points at your change. The scan skips `_templates/`, so the
templates never show up as components.

Each kind's base class in `src/components/_kinds/` (`transform.py`, `gather.py`, ...)
documents the methods to write, and [Components](../reference/components.md) links
the code of every existing component, often the closest example.
The EMPAIA types a converter or publisher works with (the job gateway, its
errors, primitive types) are in `src/components/_kinds/empaia.py`.

## Write it

Say you want a mask, not a score map: every score at or above a cutoff
becomes 1, the rest 0. A transform in the model's `post:` does that.
`src/components/transforms/threshold.py`:

```python
"""The `threshold` transform: scores at or above a cutoff become 1, the rest 0."""

from __future__ import annotations

from typing import Any, ClassVar

import numpy as np
from pydantic import Field

from components import Options, Transform, Value


class ThresholdOptions(Options):
    """Options of the `threshold` transform."""

    at: float = Field(0.5, description="The cutoff; scores at or above it become 1.")


class Threshold(Transform):
    """Turns scores into a 0/1 mask at a cutoff.

    `post: [{use: threshold, at: 0.65}]` after a model that returns
    probabilities gives 1 where the score reaches 0.65.
    """

    name = "threshold"
    Options = ThresholdOptions
    example_options: ClassVar[dict[str, Any]] = {"at": 0.5}
    takes: ClassVar[Value] = Value(type=None, dtype="float32", shape=None)
    gives: ClassVar[Value] = Value(type=None, dtype="float32", shape=None)
    options: ThresholdOptions

    def __call__(self, values: np.ndarray) -> np.ndarray:
        """Compare every score with the cutoff.

        Args:
            values: Scores of any shape, one per item.

        Returns:
            0 or 1 per score, in the same shape.
        """
        return (values >= self.options.at).astype(np.float32)
```

The shared transforms in `src/components/transforms/` are real examples of the same
shape: `normalize.py`, `resize.py` and `center_crop.py` prepare tiles, and
`cls_mean_pool.py` reduces a transformer's tokens to embeddings.

What each part is for:

- `name` is what catalog files write after `use:`. Two components of one
  kind can't share a name.
- `Options` lists what a file may set. Unknown keys are errors, and every
  field needs a `description`, which becomes the option's line in the
  reference docs and the editor's hover text. An option a pipeline file may
  tie to one of its parameters needs nothing more: a scalar option (boolean,
  number, string or enumeration) accepts `{parameter: <name>}`, and the
  parameter takes its type, bounds and description from your field.
- `takes` and `gives` declare the value, as a `Value(type, dtype, shape,
  count, resolution)`: the name of a value type (`image`, `scores`,
  `embedding`, ...; `None` for any, which `gives` turns into the type taken),
  the dtype, the shape without the batch axis, `many` items (the default; `one`
  is a single item) and a resolution in microns per pixel if known (`None`
  is unknown, and `gives` then keeps the one taken). A size is a number, `None` for any size, the name of one of your
  options, or a name that `takes` binds and `gives` reuses (`normalize`
  takes `image uint8[3,height,width]` and gives `float32[3,height,width]`). A
  shape of `None` is any rank; in `gives` it keeps the shape taken. The
  catalog check uses them to tell a file author that your transform doesn't fit
  before anything runs. A transform sees only the values, never the tile
  positions; those ride beside each item as its placement, which splits and
  gathers set and read.
- A transform that needs more than the values (where its items sit, the run's
  slide, or the band) is an item transform: it derives from `ItemTransform`
  and writes `transform(items, run)` instead of `__call__`. It can only be a
  pipeline step: the loader refuses it in a model's `pre:` or `post:`, whose
  transforms see bare arrays. Its `takes` and `gives` state their item counts,
  where a `Transform` follows whatever count comes before it. `read_level` and
  `score_threshold` are examples. Only one that gives the slide may change the
  band (see [Narrowing the band](#narrowing-the-band)); any other gives on the
  band it was given, and the conformance suite checks it.
- The class docstring is the component's reference page.
- Imports go at the top of the module, except the libraries the control-plane
  image does not install (`banned-module-level-imports` in `.ruff.toml`): the
  control plane imports every component to check catalog files, so import
  those inside the function that uses them. Ruff enforces the list.

## Splits and gathers

A pipeline is one chain through which a value flows, and three kinds change
how many items there are: a split takes one item and gives many, a gather takes
many and gives one, a transform (a map) keeps the count. They share what every
chained component declares (`takes`, `gives`, `link()`). Split and gather fix
their counts (`counts` on the kind), so a class that declares a split taking
many fails when it is created; a transform on arrays takes whatever count it
follows, and an item transform must take and give the same count. A split whose input decides what it does, as `tiles`
does for a slide or a map, overrides `link(incoming)`, which returns
the `Contract` (what it takes and gives) for the value before it. A component
that needs more than its `takes` states overrides `check(incoming, producer)`
and returns a `Problem` for a value it cannot use, e.g. `stitch` refuses scores
of unknown size and `stack` embeddings no model made; the catalog reports it at
the step when the file loads, as `Publisher.check` does for an output. It
runs in a model's `pre:` and `post:` chain too, where the producer is always
None, so a transform that refuses None refuses every model file.

Items are `Items`: keys, data, `Placement`s and the validity band. A
`Placement` is a window of a slide level in that level's pixels, with the
level's downsample, its whole size (`level_size`) and its microns per pixel
(`level_mpp`), and the data's `scale` (data pixels per level pixel).
`run.level_placement(level)` gives the placement of a whole level, so a split
or a narrowing transform never reads those numbers off the slide itself.

A split describes how it cut as a `Grid`: the `source` placement of what it
cut (the whole level for a slide, the map's own placement for a map), the
extent of the item's data, and the tile size and stride in the item's pixels.
`grid.tile(key)` is the placement of the tile at a key; a gather places what
it makes over `grid.source`. A component reads the run through `RunContext`:
the lazy `slide()`, `level_placement(level)` and the run's `inputs` by name;
it declares what it reads in `inputs()` (extra run inputs, with whether each
is required).

Every `Items` also carries a `validity`: a `Validity` band of the places where
the data means anything, everywhere by default. `passes(placement,
min_fraction)` says whether a tile window is valid enough; a component never
re-implements that geometry. A band only narrows (`narrow_raster`,
`narrow_regions`). A split gives each tile `item.validity`, a transform that
builds new `Items` passes its input's band on (a `Transform`'s `transform` does), the runner
puts a model's band back (a replica never sees it) and a gather's result gets
the band of the item that was cut.

- A split's `cut(item, run)` is a context manager giving a `Cut`: the
  grid, every key in order, and `load(key)`, which drops the positions
  `item.validity.passes(grid.tile(key))` rules out (skipped keys still count
  toward progress). The split template shows it.
- A gather's `open(grid, value, producer)`, `add(items)` and `close()` collect
  into one item whose data may be a memory-mapped file; `release()` removes the
  file once the next stage has read it, or instead of `close` when the run
  fails. A gather that ends the pipeline makes its output:
  the runner writes the result in its value type's format.
- A gather places its result over the level the tiles were cut from, and its
  data says what its value type's writer needs: `stitch` leaves NaN in the
  cells no tile covered, so a cell scored 0 differs from one never scored;
  `stack` writes the rows to a table file and gives its `TableFile`, so it
  declares `dtype="object"`; conformance compares a gather's result with its
  `gives`. `open` is told the `producer`, the
  last model between the split and the gather (its ID and summary names, or
  None), which `stack` writes into the table's header, so an empty table
  still has one; its `check` refuses None when the file loads.

### How a final value becomes a file

A pipeline's `output:` is the value its last step gives: one item whose value
type has a data format. The loader refuses anything else, and the error tells
the author to end the steps with a gather such as `stitch` or `stack`. The
value type writes its own items: its `ValueType.writer(path, item)` takes one
item of the type with the fields above and writes the type's data format
(`ValueType.format`, with its extension and media type); a type without a
file format (`slide`, `image`, `embedding`) has no writer. The writer sits in
the type's module in `src/components/value_types/`, next to the format's own
reader, so a new type with a format is one module and the runner stays
unchanged. The runner writes the final item
into a staging directory next to the destination and moves it into place only
when the whole run succeeded, then releases the gather's temporary file. To
make a new kind of file, write a gather that gives a value of the new type.

The shared components and what they take:

| Component | Kind | Takes, gives |
| --- | --- | --- |
| `tiles` | split | the slide or a map to tiles, where the validity band lets them through; `min_valid_fraction` is the share of each mask a tile needs |
| `stitch` | gather | score maps to one map, NaN where no tile covered it |
| `stack` | gather | embeddings to a table, in key order |
| `read_level` | item transform | the slide to one image at an `mpp` |
| `tissue_otsu` | item transform | the slide, with its band narrowed to the tissue multi-Otsu finds |
| `mask_input` | item transform | the slide, with its band narrowed to the run input `tissue_mask` |
| `roi` | item transform | the slide, with its band narrowed to the run's `region_of_interest`; `required` says whether the run must give it |
| `score_threshold` | item transform | one stitched map to the slide, narrowed to where the map reaches a threshold (and the map's own band) |

### Narrowing the band

A component that limits where later work runs is an ordinary item transform
from the slide to the slide that returns its input with a narrower band, so
adding a way to make masks changes neither the runner nor the loader. Derive
from `SlideNarrowing` (`components/transforms/_narrowing.py`, an
`ItemTransform`) and write `narrowed(band, run)`, which returns
`band.narrow_raster(pixels, placement)` or `band.narrow_regions(polygons)`.
Place a raster over the level it was made on with
`run.level_placement(level)`: a window on another level maps through the two
levels' real sizes. A step reads the flowing value and
the run's inputs and never an earlier step's output; the band is the only side
channel, and it only narrows. A mask that arrives as a run input declares it in
`inputs()` (`mask_input` does).

## Test it

`tests/components/test_conformance.py` runs your kind's conformance suite on
every registered component, so yours is covered as soon as the file exists.
It checks the docstring, the option descriptions, `example_options` and the
declared dimensions, then runs the component the way its kind is used:

- a transform keeps every item, gives the value it declares, and gives on the
  band it was given unless it gives the slide;
- a split cuts an item into distinct keys in order under the item's key, and
  loads items that fit what it gives; a gather collects an empty batch and
  some batches into one item that fits what it gives, and `release` removes
  what backs it;
- a loader fetches a local weights file to a path that exists, and its
  `revision()` is a non-empty string that matches `expected_revision()`;
- a runtime loads tiny weights into a function that keeps the batch length;
- a converter's `io_fragment` has a string `type`, and `materialize` reads
  a fake EMPAIA job (`FakeGateway`) into a file in its directory without
  writing to the job;
- a publisher's `io_fragment` has a `type` it emits, `prepare` on a sample
  file of its format writes nothing, and the commit it returns writes.

A loader or a runtime needs an entry, keyed by its name, in
`tests/components/helpers/offline.py`: for a loader, options that fetch a
given local file without a network (`local` points `path` at it, `mlflow`
gives a `file://` URI); for a runtime, a function that writes tiny weights
it loads and a batch for them (`onnx` gets a two-node graph, `timm` timm's
`test_vit`, `constant` an empty file). Without one, the suite checks only
the declaration and the test is skipped with the component's name.

A converter for a new EAD type adds example input data to
`EXAMPLE_INPUTS`, and a publisher of a new format adds a sample writer to
`SAMPLES`, both in `tests/components/helpers/empaia.py`.

A drawn shape (`circle.py` is the example) keeps its `Annotation` model in
its own module and names it as `annotation`. A `collection` holds only the
shapes listed in its `Item` enum; add a line there to allow a new one.

Add a test of what your component computes. `tests.components.helpers` runs
a component the way the runner would, without Ray or a cluster:

```python
import numpy as np

from components.transforms.threshold import Threshold
from tests.components.helpers import run_component


def test_threshold_keeps_scores_at_or_above_the_cutoff() -> None:
    scores = np.array([[0.2, 0.5, 0.9]], dtype=np.float32)

    out = run_component(Threshold, scores, options={"at": 0.5})

    np.testing.assert_array_equal(out, [[0.0, 1.0, 1.0]])
```

The other helpers cover the rest of the kinds:

- `run_split(MySplit.from_options(options), {"slide": path})` cuts the run's
  slide (or an item you pass) and returns the grid, every key and the items
  loaded, from `tests.components.helpers.splitting`.
- `FakeHandle(compute)` stands in for a served model whose output is
  `compute(tile)`; `positional_slide(path)` writes a slide whose pixels spell
  their own position, so a test can tell where each tile came from.

Regenerate the reference docs so they list your component, then run the
whole suite:

```sh
PYTHONPATH=src uv run tools/generate.py
uv run pytest
```

Run `uv run pytest` before every deploy. The catalog check, the conformance
suite and your own test are what keep a broken component or catalog file
off the cluster; Helm refuses only a few cases when it renders, and nothing
else checks the file before a replica imports it.

## Use it

Name it in a catalog file and check that file:
`post: [{use: threshold}]` in a model, then `uv run pytest tests/catalog`.
A component is code, so deploying it needs a new image; catalog files that
use it deploy with `helm upgrade` once the image runs.
