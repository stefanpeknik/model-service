"""`rectangle`: a rectangle drawn on the slide, as a region in the `regions` format."""

from __future__ import annotations

from typing import TYPE_CHECKING

from shapely import box

from components.providers.empaia.converters._drawn import DrawnShape
from components.providers.empaia.converters._regions import (
    Annotation,
    Point,
    PositiveNumber,
)


if TYPE_CHECKING:
    from shapely.geometry.base import BaseGeometry


class RectangleAnnotation(Annotation):
    """A rectangle from its upper-left corner and size."""

    upper_left: Point
    width: PositiveNumber
    height: PositiveNumber

    def geometry(self) -> BaseGeometry:
        """The rectangle as a polygon.

        Returns:
            A polygon in level-0 pixels.
        """
        x, y = self.upper_left
        return box(x, y, x + self.width, y + self.height)


class Rectangle(DrawnShape):
    """A rectangle, by its upper-left corner and size.

    The pipeline gets it as one region in level-0 pixels, keeping the
    annotation's ID.
    """

    name = "rectangle"
    ead_type = "rectangle"
    annotation = RectangleAnnotation
