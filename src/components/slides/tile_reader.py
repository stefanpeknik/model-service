"""Read model tiles at the slide level closest to a model's resolution.

Which tiles to read is the validity band's call (`components.Validity.passes`);
this module reads the ones it is told to. Reads are synchronous and run in the
pipeline runner's read threads; x/y are coordinates at the selected slide level.
"""

from __future__ import annotations

import math
from contextlib import contextmanager
from typing import TYPE_CHECKING

import numpy as np
from openslide import PROPERTY_NAME_MPP_X, PROPERTY_NAME_MPP_Y, OpenSlideError
from ratiopath.openslide import OpenSlide
from shapely.errors import ShapelyError

from components import InvalidInvocation
from components.value_types import regions as regions_format


if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from numpy.typing import NDArray

    from components.value_types.regions import Region


@contextmanager
def open_slide(path: Path, name: str) -> Iterator[OpenSlide]:
    """Open an input slide; an unreadable file is the caller's error, not a retry.

    Args:
        path: Slide file.
        name: Input name used in the error message.

    Yields:
        The open slide, closed on exit.

    Raises:
        InvalidInvocation: OpenSlide cannot read the file.
    """
    try:
        slide = OpenSlide(str(path))
    except OpenSlideError as error:
        raise InvalidInvocation(f"input {name!r} is not a readable slide") from error
    with slide:
        yield slide


@contextmanager
def open_scan(path: Path, name: str) -> Iterator[OpenSlide]:
    """Open the run's slide, which must state a finite positive resolution.

    Every level choice divides by it; a mask file needs none.

    Args:
        path: Slide file.
        name: Input name used in the error message.

    Yields:
        The open slide, closed on exit.

    Raises:
        InvalidInvocation: OpenSlide cannot read the file, or its mpp-x or
            mpp-y is missing, not positive or not finite.
    """
    with open_slide(path, name) as slide:
        for key in (PROPERTY_NAME_MPP_X, PROPERTY_NAME_MPP_Y):
            value = slide.properties.get(key)
            try:
                usable = math.isfinite(float(value)) and float(value) > 0
            except (TypeError, ValueError):
                usable = False
            if not usable:
                problem = "missing" if value is None else f"{value!r}"
                raise InvalidInvocation(
                    f"input {name!r} ({path.name}) has no usable resolution: "
                    f"{key} is {problem}"
                )
        yield slide


class TileReader:
    """Reads model-sized tiles from one slide level."""

    def __init__(self, slide: OpenSlide, mpp: float) -> None:
        """Pick the slide level for the model.

        Args:
            slide: Open slide to read tiles from.
            mpp: Model resolution; the closest slide level is read.
        """
        self.slide = slide
        self.level = slide.closest_level(mpp)

    def read(self, x: int, y: int, tile_size: int) -> NDArray[np.uint8]:
        """Read one tile.

        Args:
            x: Tile origin x at the selected level.
            y: Tile origin y at the selected level.
            tile_size: Tile width and height in pixels.

        Returns:
            A CHW uint8 tile.
        """
        tile = self.slide.read_tile(
            x=x, y=y, extent_x=tile_size, extent_y=tile_size, level=self.level
        )
        # Contiguous here, in the read thread, so Ray need not copy it on the event loop.
        return np.ascontiguousarray(tile.transpose(2, 0, 1))


def read_regions(path: Path) -> tuple[Region, ...]:
    """Read a regions-of-interest file; a malformed one is the caller's error.

    Args:
        path: The file, in the `regions` format.

    Returns:
        The regions.

    Raises:
        InvalidInvocation: The file is not readable regions.
    """
    try:
        return regions_format.read(path)
    except (OSError, ValueError, TypeError, KeyError, ShapelyError) as error:
        raise InvalidInvocation(
            "input 'region_of_interest' is not a GeoJSON feature collection of polygons"
        ) from error
