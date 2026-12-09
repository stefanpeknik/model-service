"""A fake EMPAIA job for testing converters and publishers without the App Service.

`FakeGateway` answers a job's input reads with example data by EAD type and
records every write, so a test sees whether a publisher wrote during
`prepare` (it must not) and during `commit` (it must). `sample_artifact`
writes a small file of a data format for a publisher to read.

A converter for a new EAD type adds example data to `EXAMPLE_INPUTS`; a
publisher for a new data format adds a writer to `SAMPLES`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import numpy as np

from tests.components.helpers.slides import fake_slide
from tests.support.empaia_fixtures import StrictGateway, slide_info


if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from rationai.empaia.typing import SlideInfo
    from rationai.empaia.utils.scalar_output import PixelmapTileSet

    from components.value_types import Format
    from model_service.contracts.json_values import JsonValue


SLIDE_SIZE = 256
SLIDE_LEVELS = 4

EXAMPLE_INPUTS: dict[str, JsonValue] = {
    "rectangle": {"upper_left": [32, 32], "width": 64, "height": 64},
    "polygon": {"id": "p1", "coordinates": [[32, 32], [96, 32], [64, 96]]},
    "circle": {"id": "c1", "center": [128, 128], "radius": 32},
    "collection": {
        "item_type": "polygon",
        "items": [
            {"id": "p1", "coordinates": [[32, 32], [96, 32], [64, 96]]},
            {"id": "p2", "coordinates": [[128, 128], [192, 128], [160, 192]]},
        ],
    },
    "string": "text",
}
"""Example input data by EAD type, as the App Service answers it."""


class FakeGateway(StrictGateway):
    """One fake EMPAIA job: example inputs in, writes recorded.

    Calls a converter or publisher has no reason to make fail the check, as
    `StrictGateway`'s do.

    Attributes:
        input_types: The EAD type of each input name, for `EXAMPLE_INPUTS`.
        writes: `(call, name)` for every output posted or pixelmap published.
    """

    def __init__(
        self, directory: Path, *, input_types: dict[str, str] | None = None
    ) -> None:
        """Set up the job; its slide is a fake slide file in `directory`.

        Args:
            directory: Where the slide file goes.
            input_types: The EAD type of each input name.
        """
        self._slide_file = fake_slide(directory / "slide.tiff")
        self.input_types = dict(input_types or {})
        self.writes: list[tuple[str, str]] = []

    async def has_input(self, name: str) -> bool:
        """Every input is present.

        Args:
            name: The input key.

        Returns:
            True.
        """
        return True

    async def get_input_data(self, name: str) -> JsonValue:
        """Answer example data by the input's EAD type.

        Args:
            name: The input key.

        Returns:
            The input data.

        Raises:
            KeyError: For an input without a type in `EXAMPLE_INPUTS`.
        """
        return EXAMPLE_INPUTS[self.input_types.get(name, name)]

    async def slide_path(self, name: str) -> Path | None:
        """Point every slide input at the fake slide file.

        Args:
            name: The input key.

        Returns:
            The fake slide.
        """
        return self._slide_file

    async def slide_info(self, name: str) -> SlideInfo:
        """Answer a square slide of `SLIDE_SIZE` px with `SLIDE_LEVELS` levels.

        Args:
            name: The slide's input key.

        Returns:
            The slide as the SDK types it.
        """
        return slide_info(SLIDE_SIZE, SLIDE_SIZE, SLIDE_LEVELS)

    async def post_output(self, name: str, body: Any) -> None:
        """Record a posted output.

        Args:
            name: The output key.
            body: The output's body.
        """
        self.writes.append(("post_output", name))

    async def publish_pixelmap(
        self, name: str, slide_id: str, tile_sets: tuple[PixelmapTileSet, ...]
    ) -> None:
        """Record a published pixelmap.

        Args:
            name: The output key.
            slide_id: The slide it lies on.
            tile_sets: Its levels.
        """
        self.writes.append(("publish_pixelmap", name))


def _value(path: Path) -> None:
    """Write a `value` file holding one probability.

    Args:
        path: Where to write it.
    """
    from components.value_types import value

    value.write(path, 0.5)


def _score_grid(path: Path) -> None:
    """Write a one-channel `score_grid` over level 0 of the fake job's slide.

    Args:
        path: Where to write it.
    """
    from components.value_types import scores as score_grid

    cells = 8
    score_grid.write(
        path,
        score_grid.ScoreGrid(
            values=np.full((1, cells, cells), 0.5, dtype=np.float32),
            level=0,
            level_size=(SLIDE_SIZE, SLIDE_SIZE),
            cell_size=SLIDE_SIZE / cells,
            mpp=(0.5, 0.5),
        ),
    )


SAMPLES: dict[str, Callable[[Path], None]] = {
    "value": _value,
    "score_grid": _score_grid,
}
"""A writer of a small file per data format, for publishers to read."""


def sample_artifact(found: Format, directory: Path) -> tuple[Path, str] | None:
    """Write a small file of a data format.

    Args:
        found: The format, e.g. `score_grid`'s.
        directory: Where to write it.

    Returns:
        The file and its media type, or None if `SAMPLES` has no writer for it.
    """
    write = SAMPLES.get(found.name)
    if write is None:
        return None
    path = directory / f"sample.{found.extension}"
    write(path)
    return path, found.media_type
