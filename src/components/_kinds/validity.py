"""Validity: the places where a flowing value means anything.

A band is a list of yes/no rasters, each with its placement on a slide level,
and optionally regions (polygons in level-0 pixels). A spot is valid only
where every raster and the regions say yes. A band only narrows: an item
transform adds a raster or regions, none removes one. The default band, with
neither, has everything valid.

A window is asked layer by layer at each layer's own scale; layers are never
resampled into each other.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

import numpy as np
from shapely import box, unary_union

from components._kinds.raster_layer import RasterLayer


if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from numpy.typing import NDArray
    from shapely.geometry.base import BaseGeometry

    from components._kinds.items import Placement


@dataclass(frozen=True, eq=False)
class Validity:
    """Where an item's value is valid.

    Attributes:
        layers: The rasters; every one must say yes.
        regions: Polygons in level-0 pixels that a valid spot must lie in;
            None puts no limit. An empty tuple leaves nothing valid.
    """

    layers: tuple[RasterLayer, ...] = ()
    regions: tuple[BaseGeometry, ...] | None = None

    def narrow_raster(
        self, pixels: NDArray[np.bool_], placement: Placement
    ) -> Validity:
        """Add a raster layer.

        Args:
            pixels: `(rows, columns)` booleans, True where valid.
            placement: The part of a slide level the raster spans.

        Returns:
            The band with the layer added.
        """
        return replace(self, layers=(*self.layers, RasterLayer(pixels, placement)))

    def narrow_regions(self, regions: Iterable[BaseGeometry]) -> Validity:
        """Limit the band to regions; existing regions are intersected with them.

        Args:
            regions: Polygons in level-0 pixels.

        Returns:
            The band limited to the regions, and to the earlier ones if any.
        """
        added = tuple(regions)
        if self.regions is None:
            return replace(self, regions=added)
        shared = unary_union(self.regions).intersection(unary_union(added))
        return replace(self, regions=(shared,))

    def passes(self, window: Placement, min_fraction: float = 0.0) -> bool:
        """Whether a tile is valid enough to work on.

        Every raster layer must have more than `min_fraction` of the window
        valid (any valid pixel at 0), and the window must share some area with
        the regions, if there are any.

        Args:
            window: The tile, on the level it is read from.
            min_fraction: The share of the window each raster must exceed.

        Returns:
            True when every layer and the regions let the window through.
        """
        if not all(layer.passes(window, min_fraction) for layer in self.layers):
            return False
        return self.regions is None or _overlaps(self.regions, window)


def _overlaps(regions: Sequence[BaseGeometry], window: Placement) -> bool:
    """Whether a window and regions share some area; touching is not enough.

    Ratiopath's `tile_annotations` cuts the regions to the window.

    Args:
        regions: Regions in level-0 pixels.
        window: The window, on the level it is read from.

    Returns:
        True when they share area.
    """
    from ratiopath.tiling.annotations import tile_annotations

    part = next(
        tile_annotations(
            regions,
            box(0, 0, window.width, window.height),
            [np.array([window.x, window.y])],
            window.downsample,
        )
    )
    return part.area > 0
