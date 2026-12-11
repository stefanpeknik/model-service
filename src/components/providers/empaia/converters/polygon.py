"""`polygon`: a polygon drawn on the slide, as a region in the `regions` format."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

import shapely
from pydantic import Field

from components.providers.empaia.converters._drawn import DrawnShape
from components.providers.empaia.converters._regions import Annotation, Point
from components.value_types.regions import polygonal


if TYPE_CHECKING:
    from shapely.geometry.base import BaseGeometry


class PolygonAnnotation(Annotation):
    """A polygon from its corners."""

    coordinates: Annotated[list[Point], Field(min_length=3)]

    def geometry(self) -> BaseGeometry:
        """The polygon, made valid if it crosses itself.

        Returns:
            A polygon or multipolygon in level-0 pixels.
        """
        return polygonal(shapely.Polygon(self.coordinates))


class Polygon(DrawnShape):
    """A polygon, by its corners; one that crosses itself is made valid.

    The pipeline gets it as one region in level-0 pixels, keeping the
    annotation's ID.
    """

    name = "polygon"
    ead_type = "polygon"
    annotation = PolygonAnnotation
