"""The `resize` transform: scale each uint8 RGB tile so its shorter edge has a size."""

from __future__ import annotations

from typing import Any, ClassVar, Literal

import numpy as np
from PIL import Image
from pydantic import Field

from components import Options, Transform, Value


class ResizeOptions(Options):
    """Options of the `resize` transform.

    Attributes:
        size: The shorter edge after resizing, in pixels.
        interpolation: The resampling filter.
    """

    size: int = Field(
        gt=0,
        description=(
            "The shorter edge after resizing, in pixels; the longer edge keeps "
            "the aspect ratio, so a square tile becomes `size` x `size`."
        ),
        strict=True,
    )
    interpolation: Literal["bilinear", "bicubic", "nearest"] = Field(
        "bilinear",
        description="The resampling filter: `bilinear`, `bicubic` or `nearest`.",
    )


class Resize(Transform):
    """Resizes uint8 RGB tiles, as torchvision's `Resize` does to a PIL image.

    `pre: [{use: resize, size: 256, interpolation: bicubic}]` scales the
    shorter side of each tile to 256 px; a tile already that size passes
    unchanged, as Virchow2's 224 px resize of 224 px tiles does. Pillow does the
    resampling, with its antialiasing, so the pixels match torchvision's bit
    for bit; Pillow must be installed where the transform runs.

    The value keeps its declared mpp: in a model's `pre:` that is the model's
    own recipe, but as a pipeline step it changes the magnification without
    the chain's mpp check seeing it.
    """

    name = "resize"
    Options = ResizeOptions
    example_options: ClassVar[dict[str, Any]] = {
        "size": 256,
        "interpolation": "bicubic",
    }
    takes: ClassVar[Value] = Value(type="image", dtype="uint8", shape=(3, None, None))
    gives: ClassVar[Value] = Value(type="image", dtype="uint8", shape=(3, None, None))
    options: ResizeOptions

    def __call__(self, values: np.ndarray) -> np.ndarray:
        """Resize every tile.

        Args:
            values: Tiles, uint8 RGB `(items, 3, height, width)`.

        Returns:
            The resized tiles.
        """
        tiles = values
        height, width = self._output_size(*tiles.shape[2:])
        if (height, width) == tiles.shape[2:]:
            return tiles
        resample = getattr(Image.Resampling, self.options.interpolation.upper())
        resized = [
            np.asarray(
                Image.fromarray(np.ascontiguousarray(tile.transpose(1, 2, 0))).resize(
                    (width, height), resample
                )
            ).transpose(2, 0, 1)
            for tile in tiles
        ]
        return np.stack(resized)

    def _output_size(self, height: int, width: int) -> tuple[int, int]:
        """The size torchvision gives for a shorter-edge resize.

        Args:
            height: The input's height.
            width: The input's width.

        Returns:
            The output's `(height, width)`.
        """
        short, long = sorted((height, width))
        new_long = int(self.options.size * long / short)
        if height <= width:
            return self.options.size, new_long
        return new_long, self.options.size
