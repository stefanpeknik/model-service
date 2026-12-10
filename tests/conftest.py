"""Slides shared by every test."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest


if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(scope="session")
def positional(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """`positional_slide` with its defaults: five levels, no glass."""
    from tests.components.helpers import positional_slide

    return positional_slide(tmp_path_factory.mktemp("positional") / "slide.tiff")


@pytest.fixture(scope="session")
def pyramid(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """`positional_slide` with `GLASS` painted on, for tissue detection to skip."""
    from tests.components.helpers import GLASS, positional_slide

    return positional_slide(
        tmp_path_factory.mktemp("pyramid") / "slide.tiff", glass=GLASS
    )


@pytest.fixture(scope="session")
def tissue_slide(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """`fake_slide`: 256 x 256 px at 0.5 µm/px, a pink disc on glass."""
    from tests.components.helpers import fake_slide

    return fake_slide(tmp_path_factory.mktemp("tissue") / "slide.tiff")
