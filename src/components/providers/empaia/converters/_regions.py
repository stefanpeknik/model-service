"""EMPAIA annotations a user drew, as regions in the `regions` format.

Each drawn shape's module holds its `Annotation` model, read with the App
Service's field names in slide level-0 pixels; shapely builds the geometry.
This module holds what they share: parsing, the region, and the file. Each
region keeps its annotation's ID; data without one (a test double) is named
after the input.
"""

from __future__ import annotations

import asyncio
from abc import abstractmethod
from typing import TYPE_CHECKING, Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from components import EmpaiaGatewayError
from components.value_types import regions as regions_format


if TYPE_CHECKING:
    from pathlib import Path

    from shapely.geometry.base import BaseGeometry

    from components.value_types.regions import Region


REGIONS_FILE = "regions.geojson"

type FiniteNumber = Annotated[float, Field(allow_inf_nan=False)]
type PositiveNumber = Annotated[FiniteNumber, Field(gt=0)]
type Point = Annotated[list[FiniteNumber], Field(min_length=2, max_length=2)]


class Annotation(BaseModel):
    """An annotation's ID, when the App Service gives one; a shape adds its geometry."""

    model_config = ConfigDict(strict=True, extra="ignore", allow_inf_nan=False)

    id: str | None = None

    @classmethod
    def parse(cls, value: object) -> Self:
        """Validate the annotation without exposing its content in errors.

        Args:
            value: The annotation, as the App Service answers it.

        Returns:
            The validated annotation.

        Raises:
            EmpaiaGatewayError: Not retryable if the data fails validation.
        """
        try:
            return cls.model_validate(value)
        except ValidationError as error:
            raise EmpaiaGatewayError.invalid(
                "EMPAIA AppService returned an invalid response"
            ) from error

    @abstractmethod
    def geometry(self) -> BaseGeometry:
        """The shape in level-0 pixels.

        Returns:
            The shape's geometry.
        """

    def region(self, fallback_id: str) -> Region:
        """The annotation as a region.

        Args:
            fallback_id: The input's name, with the item's index in a
                collection: the region's ID if the data has none, and what
                the error names.

        Returns:
            The region, in level-0 pixels.

        Raises:
            EmpaiaGatewayError: Not retryable if the shape encloses no area.
        """
        shape = self.geometry()
        if shape.is_empty or shape.area <= 0:
            raise EmpaiaGatewayError.invalid(
                f"EMPAIA input {fallback_id!r} encloses no area"
            )
        return regions_format.Region(self.id or fallback_id, shape)


async def write(directory: Path, found: tuple[Region, ...]) -> Path:
    """Write regions into `directory` in the `regions` format, on a thread.

    Args:
        directory: Where to write `regions.geojson`; it exists.
        found: The regions.

    Returns:
        The regions file.

    Raises:
        EmpaiaGatewayError: Retryable if the file cannot be written.
    """
    target = directory / REGIONS_FILE
    try:
        await asyncio.to_thread(regions_format.write, target, found)
    except OSError as error:
        raise EmpaiaGatewayError(
            "EMPAIA region input could not be materialized", retryable=True
        ) from error
    return target
