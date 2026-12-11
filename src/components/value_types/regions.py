"""`regions` v1: named areas on a slide, such as regions of interest a user drew.

Media type `application/vnd.rationai.regions+json; version=1`. A GeoJSON
`FeatureCollection` whose coordinates are pixels of the slide's level 0,
x to the right and y down. Each feature is one region: its `id` is a
string, unique in the file, and its geometry a `Polygon` or `MultiPolygon`.
An empty collection selects nothing. A pipeline takes it as an input, e.g.
`region_of_interest`; the EMPAIA rectangle, polygon, circle and collection
converters write it from the annotations a user drew.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, Literal, Self

from pydantic import BaseModel, Field, model_validator
from shapely import make_valid
from shapely.errors import ShapelyError
from shapely.geometry import mapping, shape

from components.value_types.declaration import (
    Format,
    UnsupportedFormat,
    ValueType,
)


if TYPE_CHECKING:
    from pathlib import Path

    from shapely.geometry.base import BaseGeometry


FORMAT = Format(
    name="regions",
    version=1,
    extension="geojson",
    type_name="regions",
    container="json",
)

__all__ = [
    "FORMAT",
    "VALUE_TYPE",
    "Region",
    "UnsupportedFormat",
    "read",
    "write",
]


@dataclass(frozen=True)
class Region:
    """One named area.

    Attributes:
        id: Unique in its file; an EMPAIA region keeps its annotation's ID.
        geometry: A polygon or multipolygon in level-0 pixels.
    """

    id: str
    geometry: BaseGeometry


def write(path: Path, regions: tuple[Region, ...]) -> None:
    """Write regions as a GeoJSON feature collection.

    Args:
        path: File to write.
        regions: The regions, in order.
    """
    path.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "id": region.id,
                        "properties": {},
                        "geometry": mapping(region.geometry),
                    }
                    for region in regions
                ],
            }
        ),
        encoding="utf-8",
    )


class _Geometry(BaseModel):
    """A stored area: a GeoJSON polygon or multipolygon."""

    type: Literal["Polygon", "MultiPolygon"]
    coordinates: Any


class _Feature(BaseModel):
    """A stored region: a non-empty string `id` and its area."""

    id: Annotated[str, Field(min_length=1, strict=True)]
    geometry: _Geometry


class _Stored(BaseModel):
    """The stored GeoJSON feature collection; region IDs are unique."""

    type: Literal["FeatureCollection"]
    features: list[_Feature] = []

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        """Refuse two regions with one ID.

        Returns:
            The collection.

        Raises:
            ValueError: If an ID repeats.
        """
        ids = [f.id for f in self.features]
        if len(set(ids)) != len(ids):
            raise ValueError("region IDs must be unique")
        return self


def read(path: Path, media_type: str = FORMAT.media_type) -> tuple[Region, ...]:
    """Read the regions, each geometry made valid.

    Args:
        path: The file.
        media_type: The media type the file was stored with.

    Returns:
        The regions, in file order.

    Raises:
        UnsupportedFormat: For a media type or version this reader doesn't know.
        ValueError: If the file is not a feature collection of polygons with
            unique string IDs.
    """
    FORMAT.require(media_type)
    stored = _Stored.model_validate_json(path.read_text(encoding="utf-8"))
    try:
        return tuple(
            Region(f.id, polygonal(shape(f.geometry.model_dump())))
            for f in stored.features
        )
    except (TypeError, ShapelyError) as error:
        raise ValueError(f"not a polygon geometry: {error}") from error


def polygonal(geometry: BaseGeometry) -> BaseGeometry:
    """A geometry made valid, keeping only its polygon parts.

    A polygon that crosses itself or retraces an edge stays a polygon or
    multipolygon; a part that collapses to a line or point is dropped.

    Args:
        geometry: A polygon or multipolygon, possibly invalid.

    Returns:
        A valid polygon or multipolygon, empty if nothing has area.
    """
    return make_valid(geometry, method="structure", keep_collapsed=False)


VALUE_TYPE = ValueType(
    description=(
        "Named areas in level-0 pixels; callers send them as an input, such "
        "as a region of interest."
    ),
    format=FORMAT,
)
