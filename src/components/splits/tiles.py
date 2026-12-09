"""`tiles`: cuts the slide into model-sized tiles.

The geometry is the team's code: `ratiopath.tiling.grid_tiles` places the
tiles, and `components.slides.tile_reader.TileReader` picks the level
closest to `mpp` and reads them. Which tiles are cut is the slide's validity
band's call, and `tiles` leaves out what it rules out.

Each tile is channels-first, as models take it. Its key is `(y, x)`.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from typing import TYPE_CHECKING, Annotated, Any, ClassVar

import numpy as np
from pydantic import Field, ValidationInfo, field_validator

from components import (
    Contract,
    Cut,
    Grid,
    Items,
    Options,
    Split,
    Value,
)


if TYPE_CHECKING:
    from collections.abc import Iterator

    from components import Key, RunContext


StrideFraction = Annotated[
    float,
    Field(
        ge=1 / 16,
        le=1,
        multiple_of=1 / 16,
        allow_inf_nan=False,
        description=(
            "How far apart tiles are, as a share of the tile size: a multiple "
            "of 1/16 (0.0625) from 0.0625 up to 1. 1 places tiles side by "
            "side; 0.5 overlaps them by half, for a finer result that takes "
            "about four times as long."
        ),
    ),
]
ValidFraction = Annotated[
    float,
    Field(
        ge=0,
        lt=1,
        allow_inf_nan=False,
        description=(
            "How much of a tile each mask before `tiles` must say is valid for "
            "the tile to be analysed: from 0 up to but not including 1. 0 "
            "analyses every tile with any valid pixel; 0.5 needs more than "
            "half. Drawn regions only need to share some area with the tile."
        ),
    ),
]


class TilesOptions(Options):
    """Options of `tiles`.

    Attributes:
        tile_size: Tile edge in pixels.
        mpp: Microns per pixel to read at.
        stride_fraction: How far apart tiles are, as a share of `tile_size`.
        min_valid_fraction: How much of a tile the validity band must pass.
    """

    tile_size: int = Field(gt=0, description="Tile edge in pixels.", strict=True)
    mpp: float = Field(
        gt=0,
        allow_inf_nan=False,
        description="Microns per pixel to read at (the closest slide level).",
    )
    # validate_default: the default stride must be whole too, e.g. for an odd tile_size.
    stride_fraction: StrideFraction = Field(0.5, validate_default=True)
    min_valid_fraction: ValidFraction = 0.0

    @field_validator("stride_fraction")
    @classmethod
    def _whole_stride(cls, value: float, info: ValidationInfo) -> float:
        """Refuse a stride that is not a whole number of pixels.

        A whole stride keeps every tile on the same pixel grid, which is what
        lets `stitch` average the tiles' scores cell by cell.

        Args:
            value: The stride fraction.
            info: The fields validated so far, `tile_size` among them.

        Returns:
            The stride fraction.

        Raises:
            ValueError: If `tile_size * stride_fraction` is not whole.
        """
        tile_size = info.data.get("tile_size")
        if tile_size is not None and not (tile_size * value).is_integer():
            raise ValueError(
                f"tile_size {tile_size} times stride_fraction {value} must be "
                "a whole number of pixels"
            )
        return value

    @property
    def stride(self) -> int:
        """The distance between neighbouring tiles in pixels."""
        return int(self.tile_size * self.stride_fraction)


def grid_keys(extent: tuple[int, int], tile_size: int, stride: int) -> list[Key]:
    """The keys of a grid of tiles over a level, row by row.

    The grid covers at least one tile, even over a level smaller than a tile.

    Args:
        extent: The level's width and height.
        tile_size: Tile edge.
        stride: Distance between tiles.

    Returns:
        `(y, x)` for each tile corner, which sorts in grid order.
    """
    from ratiopath.tiling import grid_tiles

    return [
        (int(y), int(x))
        for x, y in grid_tiles(
            slide_extent=(max(extent[0], tile_size), max(extent[1], tile_size)),
            tile_extent=(tile_size, tile_size),
            stride=(stride, stride),
        )
    ]


class Tiles(Split):
    """Grid tiles of a slide level, where the validity band lets them through.

    Every grid position is a key, so skipped tiles still count toward
    progress. A pipeline that wants no background, or only drawn regions,
    puts the item transforms that narrow the band (`tissue_otsu`, `roi`) before it. A
    tile is read when every raster of the band says more than
    `min_valid_fraction` of it is valid, and the regions, if any, share some
    area with it. The grid covers at least one tile, even over a level
    smaller than a tile.
    """

    name = "tiles"
    Options = TilesOptions
    example_options: ClassVar[dict[str, Any]] = {"tile_size": 64, "mpp": 0.5}
    takes: ClassVar[Value] = Value(type="slide", dtype="object", count="one")
    gives: ClassVar[Value] = Value(
        type="image", dtype="uint8", shape=(3, "tile_size", "tile_size")
    )
    options: TilesOptions

    def link(self, incoming: Value) -> Contract:
        """The slide taken, RGB tiles given at the resolution `mpp` names.

        Args:
            incoming: The value at the end of the chain so far.

        Returns:
            The contract.
        """
        contract = super().link(incoming)
        return replace(
            contract, gives=replace(contract.gives, resolution=self.options.mpp)
        )

    @contextmanager
    def cut(self, item: Items, run: RunContext) -> Iterator[Cut]:
        """Lay out the grid over the slide level and read tiles from it.

        Args:
            item: The slide item.
            run: The run's artifacts.

        Yields:
            The open cut.

        Raises:
            InvalidInvocation: The slide is unreadable.
        """
        from components.slides.tile_reader import TileReader

        tile_size, stride = self.options.tile_size, self.options.stride
        mpp = self.options.mpp
        reader = TileReader(run.slide(), mpp)
        level = run.level_placement(reader.level)
        grid = Grid(
            source=level,
            tile_extent=(tile_size, tile_size),
            stride=(stride, stride),
            mpp=float(mpp),
        )
        min_fraction = self.options.min_valid_fraction

        def load(key: Key) -> Items:
            """Read the tile at a key, unless the band rules it out.

            Args:
                key: A tile key `(y, x)`.

            Returns:
                The tile with its placement, or no item.
            """
            placement = grid.tile(key)
            if not item.validity.passes(placement, min_fraction):
                empty = np.empty((0, 3, tile_size, tile_size), np.uint8)
                return Items((), empty, (), item.validity)
            y, x = key
            return Items.one(
                reader.read(x, y, tile_size), placement, key, item.validity
            )

        yield Cut(grid, grid_keys((level.width, level.height), tile_size, stride), load)
