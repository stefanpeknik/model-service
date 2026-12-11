"""A yes/no raster on a slide level: one layer of a validity band."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np


if TYPE_CHECKING:
    from numpy.typing import NDArray

    from components._kinds.items import Placement


@dataclass(frozen=True, eq=False)
class RasterLayer:
    """A boolean raster laid over part of a slide level, at its own scale.

    The raster spans the placement's extent, so its scale is its shape over
    that extent; `Placement.scale` is not consulted. Other layers and the
    windows asked about may sit on other levels and have other scales; each
    layer answers on its own and is never resampled into another.

    Levels of a slide file are sized on their own, so the downsample between
    two levels only approximates how their pixels line up. The layer maps
    through the levels' real sizes (`level_size`), which is how the original
    service scaled a tissue mask onto a tile's level.

    Attributes:
        pixels: `(rows, columns)`, True where the spot is valid.
        placement: The part of a slide level the raster spans.
    """

    pixels: NDArray[np.bool_]
    placement: Placement

    def passes(self, window: Placement, min_fraction: float) -> bool:
        """Whether more than `min_fraction` of the window's pixels are valid.

        The window is mapped into the raster with its origin and size scaled
        separately, the origin floored and the size truncated, the way the
        original service cut a tissue mask for a tile. A window with no pixel
        in the raster does not pass.

        Args:
            window: A tile, on the level it is read from.
            min_fraction: The share that must be exceeded; 0 passes any
                window with a valid pixel.

        Returns:
            True when the window's valid share is above the minimum.
        """
        rows, columns = self.pixels.shape
        own = self.placement
        extent_x, extent_y = self._extent_in(window)
        scale_x = columns / extent_x
        scale_y = rows / extent_y
        left = math.floor((window.x - own.x * extent_x / own.width) * scale_x)
        top = math.floor((window.y - own.y * extent_y / own.height) * scale_y)
        width = int(window.width * scale_x)
        height = int(window.height * scale_y)
        seen = self.pixels[
            max(top, 0) : max(top + height, 0), max(left, 0) : max(left + width, 0)
        ]
        return seen.size > 0 and float(seen.mean()) > min_fraction

    def _extent_in(self, window: Placement) -> tuple[float, float]:
        """The width and height of the raster's span in the window's pixels.

        Args:
            window: A placement on the level the answer is wanted in.

        Returns:
            The span, mapped through the two levels' real sizes.
        """
        own = self.placement
        (own_w, own_h), (level_w, level_h) = own.level_size, window.level_size
        return own.width * level_w / own_w, own.height * level_h / own_h
