"""`embedding_table` v3: one feature row per tile of a slide level.

Media type `application/vnd.rationai.embedding-table+hdf5; version=3`. An
HDF5 file (`.h5`), whose `schema_version` attribute is 3:

- `coordinates`: int64 (tiles, 2), each tile's top-left corner (x, y) in
  pixels of the slide level the tiles were read at;
- `features`: float32 (tiles, summaries, dim), row i belonging to coordinate
  i and holding one vector per summary, in `summary_names` order. A table
  with no tile (every tile was background) is (0, summaries, 0);
- file attributes, the header:
  - `schema_version`: 3;
  - `model_id`: the model that computed the features;
  - `summary_names`: the names of its summaries, e.g. `global`,
    `local_mean` (strings);
  - `coordinate_space`: `slide_level`, as `coordinates` are given;
  - `slide_level`: the level read;
  - `level_downsample`: that level's downsample from level 0, so level-0
    pixels are `coordinates * level_downsample`;
  - `slide_width`, `slide_height`: that level's size in pixels;
  - `mpp_x`, `mpp_y`: microns per pixel of that level;
  - `model_mpp`: the microns per pixel the model asks for (the level read is
    the closest one);
  - `tile_size`: tile edge in pixels of the level; a tile covers
    `coordinates` to `coordinates + tile_size`;
  - `stride`: pixels between neighbouring grid tiles;
  - `tile_count`: rows in the table.

Rows follow the grid in row-major order (y, then x), and tiles the tissue
filter or the region of interest dropped get no row. Reading it needs only
`h5py` (`h5py.File(path)["features"][()]`). Written by the `stack`
gather, whose `TableWriter` appends rows as they come.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import h5py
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
    name="embedding_table",
    version=3,
    extension="h5",
    type_name="embedding-table",
    container="hdf5",
)
# `coordinates` are pixels of the slide level the tiles were read at.
_COORDINATE_SPACE = "slide_level"

__all__ = [
    "FORMAT",
    "VALUE_TYPE",
    "EmbeddingTable",
    "Header",
    "RowShapeError",
    "TableFile",
    "TableWriter",
    "UnsupportedFormat",
    "read",
]


class RowShapeError(ValueError):
    """Features whose shape doesn't fit the table's rows."""


@dataclass(frozen=True, slots=True)
class Header:
    """The header attributes, as described in the module docstring.

    `schema_version`, `coordinate_space` and `tile_count` are not here: the
    first two are fixed, and the writer counts the rows.

    Attributes:
        model_id: The model that computed the features.
        summary_names: Its summaries, one vector each per tile.
        slide_level: The slide level read.
        level_downsample: That level's downsample from level 0.
        slide_width: That level's width in pixels.
        slide_height: That level's height in pixels.
        mpp_x: Microns per pixel of that level along x.
        mpp_y: Microns per pixel of that level along y.
        model_mpp: The microns per pixel the model asks for.
        tile_size: Tile edge in pixels of the level.
        stride: Pixels between neighbouring grid tiles.
    """

    model_id: str
    summary_names: tuple[str, ...]
    slide_level: int
    level_downsample: float
    slide_width: int
    slide_height: int
    mpp_x: float
    mpp_y: float
    model_mpp: float
    tile_size: int
    stride: int

    def attributes(self) -> dict[str, Any]:
        """The file attributes, in the order they are written.

        Returns:
            Attribute name to value, `tile_count` aside.
        """
        return {
            "schema_version": FORMAT.version,
            "model_id": self.model_id,
            "summary_names": self.summary_names,
            "coordinate_space": _COORDINATE_SPACE,
            "slide_level": self.slide_level,
            "level_downsample": self.level_downsample,
            "slide_width": self.slide_width,
            "slide_height": self.slide_height,
            "mpp_x": self.mpp_x,
            "mpp_y": self.mpp_y,
            "model_mpp": self.model_mpp,
            "tile_size": self.tile_size,
            "stride": self.stride,
        }


@dataclass(frozen=True, slots=True)
class EmbeddingTable:
    """An embedding table, as described in the module docstring.

    Attributes:
        header: Where the tiles come from and what computed them.
        coordinates: int64 (tiles, 2), each tile's top-left (x, y).
        features: float32 (tiles, summaries, dim).
    """

    header: Header
    coordinates: NDArray[np.int64]
    features: NDArray[np.float32]


class TableWriter:
    """Writes a table row by row, as tiles finish.

    The file is complete only after `close()`; `release()` instead (on an
    error) just closes it.
    """

    def __init__(self, path: Path, header: Header) -> None:
        """Create the file with its header and an empty `coordinates`.

        Args:
            path: The file to create.
            header: The table's header.
        """
        self._summaries = len(header.summary_names)
        self._file = h5py.File(path, "w")
        try:
            self._file.attrs.update(header.attributes())
            self._coordinates = self._file.create_dataset(
                "coordinates", shape=(0, 2), maxshape=(None, 2), dtype="int64"
            )
        except BaseException:
            self._file.close()
            raise
        self._features: h5py.Dataset | None = None

    def release(self) -> None:
        """Close the file without finishing it, if it is still open."""
        self._file.close()

    def append(self, coordinates: NDArray[Any], features: NDArray[Any]) -> None:
        """Append rows after the ones written so far.

        Args:
            coordinates: (rows, 2) tile corners.
            features: (rows, summaries, dim).

        Raises:
            RowShapeError: If a row's shape is not the summaries' or differs
                from the rows before it.
        """
        rows = len(coordinates)
        shape = features.shape[1:]
        if self._features is None:
            if len(shape) != 2 or shape[0] != self._summaries:
                raise RowShapeError(
                    f"features shaped {shape} per tile; {self._summaries} "
                    "summaries make one row per summary"
                )
            self._features = self._file.create_dataset(
                "features",
                shape=(0, *shape),
                maxshape=(None, *shape),
                dtype="float32",
            )
        if self._features.shape[1:] != shape:
            raise RowShapeError(
                f"features shaped {shape} per tile after "
                f"{self._features.shape[1:]}; every tile has the same shape"
            )
        count = len(self._coordinates)
        # Grow both datasets before writing either, so their lengths never
        # differ, even if the second write fails.
        self._coordinates.resize(count + rows, axis=0)
        self._features.resize(count + rows, axis=0)
        self._coordinates[count:] = coordinates
        self._features[count:] = features

    def close(self) -> None:
        """Finish the table: `features` when no row came, `tile_count`, then the file."""
        if self._features is None:
            self._features = self._file.create_dataset(
                "features", shape=(0, self._summaries, 0), dtype="float32"
            )
        self._file.attrs["tile_count"] = len(self._coordinates)
        self._file.close()


def read(path: Path, media_type: str = FORMAT.media_type) -> EmbeddingTable:
    """Read an embedding table.

    Args:
        path: `.h5` file to read.
        media_type: The media type the file was stored with.

    Returns:
        The table.

    Raises:
        UnsupportedFormat: For a media type or version this reader doesn't
            know, or a file whose `schema_version` is not 3.
    """
    FORMAT.require(media_type)
    with h5py.File(path, "r") as file:
        attrs = file.attrs
        if attrs.get("schema_version") != FORMAT.version:
            raise UnsupportedFormat(
                f"{path} has schema_version {attrs.get('schema_version')}; "
                f"this reader knows {FORMAT.version}"
            )
        header = Header(
            model_id=_text(attrs["model_id"]),
            summary_names=tuple(_text(name) for name in attrs["summary_names"]),
            slide_level=int(attrs["slide_level"]),
            level_downsample=float(attrs["level_downsample"]),
            slide_width=int(attrs["slide_width"]),
            slide_height=int(attrs["slide_height"]),
            mpp_x=float(attrs["mpp_x"]),
            mpp_y=float(attrs["mpp_y"]),
            model_mpp=float(attrs["model_mpp"]),
            tile_size=int(attrs["tile_size"]),
            stride=int(attrs["stride"]),
        )
        return EmbeddingTable(header, file["coordinates"][()], file["features"][()])


def _text(value: Any) -> str:
    """An HDF5 string attribute as `str`, whether stored as bytes or text.

    Args:
        value: The attribute.

    Returns:
        The text.
    """
    return value.decode() if isinstance(value, bytes) else str(value)


@dataclass(frozen=True, slots=True)
class TableFile:
    """A finished embedding table file: the data of the one item `stack` gives.

    Written as the pipeline's output, the file is moved into place.

    Attributes:
        path: The `.h5` file.
    """

    path: Path


def write_item(path: Path, item: Items) -> None:
    """Move the table file `stack` finished into place.

    Args:
        path: The file to write.
        item: One table, whose data is a `TableFile`.

    Raises:
        TypeError: If the data is anything else; only `stack` gives a table.
    """
    (table,) = item.values
    if not isinstance(table, TableFile):
        raise TypeError(
            f"a table's data is the TableFile `stack` finishes, not "
            f"{type(table).__name__}"
        )
    shutil.move(table.path, path)


VALUE_TYPE = ValueType(
    description=(
        "Stacked rows (rows, summaries, dim), each with its placement, in key order."
    ),
    format=FORMAT,
    writer=write_item,
)
