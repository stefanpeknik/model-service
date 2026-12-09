"""`circle`: a circle drawn on the slide, as a region in the `regions` format."""

from __future__ import annotations

from typing import TYPE_CHECKING

from shapely import Point as ShapelyPoint

from components.providers.empaia.converters._drawn import DrawnShape
from components.providers.empaia.converters._regions import (
    Annotation,
    Point,
    PositiveNumber,
)


if TYPE_CHECKING:
    from shapely.geometry.base import BaseGeometry


class CircleAnnotation(Annotation):
    """A circle from its centre and radius."""

    center: Point
    radius: PositiveNumber

    def geometry(self) -> BaseGeometry:
        """The circle as a 64-sided polygon.

        Returns:
            A polygon in level-0 pixels.
        """
        return ShapelyPoint(self.center).buffer(self.radius, quad_segs=16)


class Circle(DrawnShape):
    """A circle, by its centre and radius, as a 64-sided polygon.

    The pipeline gets it as one region in level-0 pixels, keeping the
    annotation's ID.
    """

    name = "circle"
    ead_type = "circle"
    annotation = CircleAnnotation
