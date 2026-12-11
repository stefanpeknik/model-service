"""`score_grid` v2: scores, one per cell of a grid laid over a slide level.

Media type `application/vnd.rationai.score-grid+npz; version=2`. A NumPy
`.npz` archive holding what the model produced, at the resolution it produced
it:

- `values`: float32 scores in 0..1, shaped (channels, rows, columns); NaN in
  the cells no tile covered, so a cell the model gave 0 differs from one it
  never scored;
- `level`: int64, the slide level the scores were computed at;
- `level_size`: int64 (2,), that level's width and height in pixels;
- `cell_size`: float64, pixels of that level one cell covers along each axis;
- `mpp`: float64 (2,), microns per pixel of that level, x and y.

Cell (r, c) covers the level's pixels from (c, r) * cell_size; the grid may
reach past the level's edge. Reading it needs only NumPy (`numpy.load`), and an
image of the slide's size is the grid scaled by `cell_size`. Several channels
are allowed; a consumer that needs one (an EMPAIA continuous pixelmap) checks
it itself. Written by the `stitch` gather that ends a pipeline.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

from components.value_types.declaration import (
    Format,
    UnsupportedFormat,
    ValueType,
)


if TYPE_CHECKING:
    from pathlib import Path

    from numpy.typing import NDArray

    from components import Items


FORMAT = Format(
    name="score_grid",
    version=2,
    extension="npz",
    type_name="score-grid",
    container="npz",
)

__all__ = [
    "FORMAT",
    "VALUE_TYPE",
    "ScoreGrid",
    "UnsupportedFormat",
    "read",
    "write",
]


@dataclass(frozen=True, slots=True)
class ScoreGrid:
    """A score grid, as described in the module docstring.

    Attributes:
        values: float32 scores in 0..1, shaped (channels, rows, columns), NaN
            where no tile covered the cell.
        level: The slide level the scores were computed at.
        level_size: That level's width and height in pixels.
        cell_size: Pixels of that level one cell covers along each axis.
        mpp: Microns per pixel of that level, x and y.
    """

    values: NDArray[np.float32]
    level: int
    level_size: tuple[int, int]
    cell_size: float
    mpp: tuple[float, float]

    @property
    def scored(self) -> NDArray[np.bool_]:
        """Bool (rows, columns): whether any tile covered the cell."""
        return ~np.all(np.isnan(self.values), axis=0)


def write(path: Path, grid: ScoreGrid) -> None:
    """Write a score grid as a compressed `.npz` archive.

    Args:
        path: File to write; NumPy keeps the name as given.
        grid: Scores and their placement on the slide level.
    """
    # A file object, so NumPy keeps the name as given.
    with path.open("wb") as file:
        np.savez_compressed(
            file,
            values=grid.values,
            level=np.int64(grid.level),
            level_size=np.asarray(grid.level_size, dtype=np.int64),
            cell_size=np.float64(grid.cell_size),
            mpp=np.asarray(grid.mpp, dtype=np.float64),
        )


def read(path: Path, media_type: str = FORMAT.media_type) -> ScoreGrid:
    """Read a score grid.

    Args:
        path: `.npz` file to read; pickled arrays are refused.
        media_type: The media type the file was stored with.

    Returns:
        The score grid.

    Raises:
        UnsupportedFormat: For a media type or version this reader doesn't know.
    """
    FORMAT.require(media_type)
    with np.load(path, allow_pickle=False) as stored:
        width, height = (int(value) for value in stored["level_size"])
        mpp_x, mpp_y = (float(value) for value in stored["mpp"])
        return ScoreGrid(
            values=stored["values"],
            level=int(stored["level"]),
            level_size=(width, height),
            cell_size=float(stored["cell_size"]),
            mpp=(mpp_x, mpp_y),
        )


def write_item(path: Path, item: Items) -> None:
    """Write a score map as a `score_grid` file.

    The map's geometry comes from its placement: the level, its size and
    resolution, and the cell size as the placement's scale inverted. Cells no tile
    scored stay NaN in the file.

    Args:
        path: The file to write.
        item: One score map `(channels, rows, columns)`.
    """
    (values,), (placement,) = item.values, item.placements
    write(
        path,
        ScoreGrid(
            values=np.asarray(values, dtype=np.float32),
            level=placement.level,
            level_size=placement.level_size,
            cell_size=1 / placement.scale,
            mpp=placement.level_mpp,
        ),
    )


VALUE_TYPE = ValueType(
    description=(
        "Float score maps, shaped (channels, height, width); a gathered map "
        "is NaN in the cells no tile covered, and its file keeps them NaN."
    ),
    format=FORMAT,
    writer=write_item,
)
