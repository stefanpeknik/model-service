"""`stitch`: averages per-tile score maps into one map placed over a slide level.

Ratiopath's memory-mapped `MaskBuilder` averages overlapping scores, with the
same arguments `score_grid` gave it, but from the split's `Grid`. The result
is one item backed by a temporary file, which the runner releases once the
next step has read it, or after writing it when `stitch` ends the pipeline.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, ClassVar

import numpy as np

from components import Gather, Items, Problem, Value


if TYPE_CHECKING:
    from ratiopath.masks.mask_builders import MaskBuilder
    from ratiopath.masks.mask_builders.aggregation import MeanAggregatorResults

    from components import Grid, Producer


class Stitch(Gather):
    """Places each tile's score map on one map, averaging where tiles overlap.

    `steps: [tiles, <model>, stitch]`. The map covers the grid of tiles, so it
    reaches past the level's edge when the last tile does; a cell no tile
    covered is NaN, so a cell scored 0 differs from one never scored. The result is placed over the level the tiles were cut from, with
    the scale of its cells in `Placement.scale`. Tiles arrive in key order, so overlapping scores sum in the same
    order on every run and the map is the same to the bit.
    """

    name = "stitch"
    takes: ClassVar[Value] = Value(
        type="scores", dtype="float32", shape=("c", None, None)
    )
    gives: ClassVar[Value] = Value(
        type="scores", dtype="float32", shape=("c", None, None), count="one"
    )
    _mask: MaskBuilder[np.float32, MeanAggregatorResults[np.float32]] | None = None

    def check(self, incoming: Value, producer: Producer | None) -> Problem | None:
        """Refuse scores of unknown shape: the map is sized from it.

        Args:
            incoming: The scores taken, with every size the catalog knows.
            producer: The model that makes them; unused.

        Returns:
            The problem, or None for a known `(c, h, w)`.
        """
        if _known_shape(incoming) is not None:
            return None
        return Problem(
            "unknown_shape",
            f"stitch sizes its map from the scores' shape, but {incoming} "
            "leaves a size unknown",
            "Scores of a fixed (c, h, w): the step before must declare every size",
        )

    def open(self, grid: Grid, value: Value, producer: Producer | None) -> None:
        """Size the map from the grid and the shape of the scores.

        Args:
            grid: How the split before cut the item.
            value: The scores taken, with every size known; `check`
                refused any other.
            producer: The model that makes the items; unused.
        """
        from ratiopath.masks.mask_builders import MaskBuilder

        shape = _known_shape(value)
        assert shape is not None
        channels, height, width = shape
        self._grid = grid
        # `tiles` keeps the stride a whole multiple of tile_size / 16, so a
        # score pixel spans at most 16 of the cells MaskBuilder averages on.
        self._mask = MaskBuilder(
            source_extents=(grid.extent[1], grid.extent[0]),
            source_tile_extent=(grid.tile_extent[1], grid.tile_extent[0]),
            output_tile_extent=(height, width),
            stride=(grid.stride[1], grid.stride[0]),
            n_channels=channels,
            storage="memmap",
            uncovered_as_nan=True,
        )

    def add(self, items: Items) -> None:
        """Add a batch of tiles' scores at their positions.

        Args:
            items: Each tile's score map, keyed `(y, x)` by its corner in
                level pixels.
        """
        assert self._mask is not None
        if len(items) == 0:
            return
        coords = np.array(items.keys, dtype=np.int64)
        self._mask.update_batch(batch=items.values, coords=coords)

    def close(self) -> Items:
        """Average the tiles and place the map over the level.

        Returns:
            One item keyed `()`: the map, backed by a temporary file, NaN in
            the cells no tile covered, placed over the level at the scale of
            its cells.
        """
        assert self._mask is not None
        values = self._mask.finalize()["mask"]
        # The map covers the padded span, so a cell is span / cells level
        # pixels along each axis.
        scale_y, scale_x = self._mask.span / np.asarray(values.shape[1:])
        cell = float(min(scale_x, scale_y))
        return Items.one(values, replace(self._grid.source, scale=1 / cell))

    def release(self) -> None:
        """Remove the memory maps backing the result."""
        if self._mask is not None:
            self._mask.cleanup()


def _known_shape(value: Value) -> tuple[int, int, int] | None:
    """The scores' `(c, h, w)` if every size is known.

    Args:
        value: The scores.

    Returns:
        The three sizes, or None if any is unknown.
    """
    match value.shape:
        case (int(channels), int(height), int(width)):
            return channels, height, width
        case _:
            return None
