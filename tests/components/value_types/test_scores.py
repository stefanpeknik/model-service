"""The `score_grid` data format: the npz layout under a versioned media type."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import numpy as np
import pytest

from components import Items, Placement
from components.value_types import scores as score_grid


if TYPE_CHECKING:
    from pathlib import Path

    from numpy.typing import ArrayLike


def write_layout(path: Path) -> Path:
    """An npz with the keys and dtypes of score_grid v2."""
    arrays: dict[str, ArrayLike] = {
        "values": np.array([[[0.25, 1.0], [np.nan, 0.5]]], np.float32),
        "level": np.int64(1),
        "level_size": np.array([300, 200], np.int64),
        "cell_size": np.float64(128.0),
        "mpp": np.array([0.5, 0.52], np.float64),
    }
    with path.open("wb") as file:
        np.savez_compressed(file, allow_pickle=False, **arrays)
    return path


def test_a_file_in_the_layout_reads(tmp_path: Path) -> None:
    path = write_layout(tmp_path / "grid.npz")

    grid = score_grid.read(path)

    assert grid.values.dtype == np.float32
    assert grid.values.shape == (1, 2, 2)
    assert grid.scored.tolist() == [[True, True], [False, True]]
    assert (grid.level, grid.level_size, grid.cell_size, grid.mpp) == (
        1,
        (300, 200),
        128.0,
        (0.5, 0.52),
    )


def test_what_write_writes_reads_back_unchanged(tmp_path: Path) -> None:
    original = score_grid.read(write_layout(tmp_path / "a.npz"))

    score_grid.write(tmp_path / "b.npz", original)
    copy = score_grid.read(tmp_path / "b.npz")

    assert copy.values.tobytes() == original.values.tobytes()
    assert copy.scored.tolist() == original.scored.tolist()
    assert (copy.level, copy.level_size, copy.cell_size, copy.mpp) == (
        original.level,
        original.level_size,
        original.cell_size,
        original.mpp,
    )


def test_a_reader_refuses_a_version_it_does_not_know(tmp_path: Path) -> None:
    path = write_layout(tmp_path / "grid.npz")
    newer = score_grid.FORMAT.media_type.replace("version=2", "version=3")

    assert score_grid.FORMAT.media_type == (
        "application/vnd.rationai.score-grid+npz; version=2"
    )
    with pytest.raises(score_grid.UnsupportedFormat, match="version=3"):
        score_grid.read(path, media_type=newer)


# ---- writing an item as `stitch` or `stack` leaves it ----

LEVEL_1 = Placement(1, 0, 0, 300, 200, 2.0, (300, 200), (0.52, 0.51))


def test_scores_are_written_as_a_score_grid(tmp_path: Path) -> None:
    values = np.arange(2 * 3 * 4, dtype=np.float32).reshape(2, 3, 4) / 24
    scored = np.array([[1, 1, 0, 0], [1, 0, 0, 1], [0, 0, 0, 0]], bool)
    # A cell no tile scored is NaN in the map and in the file.
    item = Items.one(np.where(scored, values, np.nan), replace(LEVEL_1, scale=1 / 80))
    path = tmp_path / "map.npz"

    score_grid.write_item(path, item)

    grid = score_grid.read(path)
    np.testing.assert_array_equal(grid.values, np.where(scored, values, np.nan))
    np.testing.assert_array_equal(grid.scored, scored)
    assert (grid.level, grid.level_size, grid.cell_size, grid.mpp) == (
        1,
        (300, 200),
        80.0,
        (0.52, 0.51),
    )


def test_scores_without_nan_count_every_cell_and_take_the_cell_size_from_the_scale(
    tmp_path: Path,
) -> None:
    item = Items.one(
        np.zeros((1, 2, 2), np.float32),
        Placement(0, 0, 0, 16, 16, 1.0, (16, 16), (0.5, 0.5), 0.125),
    )

    score_grid.write_item(tmp_path / "map.npz", item)

    grid = score_grid.read(tmp_path / "map.npz")
    assert grid.scored.all()
    assert grid.cell_size == 8.0


def test_a_score_map_names_the_whole_level_it_lies_on(tmp_path: Path) -> None:
    # A map over the top-left 160 x 96 px of a 300 x 200 level.
    corner = replace(LEVEL_1, width=160, height=96, scale=1 / 32)
    item = Items.one(np.zeros((1, 3, 5), np.float32), corner)

    score_grid.write_item(tmp_path / "map.npz", item)

    assert score_grid.read(tmp_path / "map.npz").level_size == (300, 200)
