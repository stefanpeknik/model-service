"""`stitch`: a score grid from a split's grid, and where each score lands.

A slide is cut with `tiles` and each tile scored by a function of its pixels,
then stitched and read back through the `score_grid` reader. Identity scores
on `positional_slide` must give back the level they were cut from; landmark
scores on a checkerboard show a misplaced tile or a wrong overlap mean. The
exact grids of the catalog's pipelines are pinned by the golden outputs.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import numpy as np
import pytest
from ratiopath.openslide import OpenSlide

from components import Items, Placement, Value
from components.gathers.stitch import Stitch
from components.splits.tiles import Tiles
from components.transforms.tissue_otsu import TissueOtsu
from components.value_types import scores as score_grid
from tests.components.helpers import fake_slide
from tests.components.helpers.splitting import run_split


if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


def cut_and_stitch(
    tmp_path: Path,
    slide: Path,
    tile_options: dict[str, Any],
    score: Callable[[np.ndarray], np.ndarray],
    *,
    tissue: bool = False,
    chunk: int = 5,
) -> tuple[Items, score_grid.ScoreGrid]:
    """Cut a slide with `tiles`, stitch `score` of each tile, read the file back.

    With `tissue`, the slide is narrowed to its tissue first, so glass tiles are
    skipped. The result is released once the file is written.
    """
    cut = run_split(
        Tiles.from_options(tile_options),
        {"slide": slide},
        narrowing=[TissueOtsu.from_options({})] if tissue else [],
    )
    scores = np.stack([score(tile) for tile in cut.items.values]).astype(np.float32)
    stitch = Stitch.from_options({})
    path = tmp_path / "heatmap.npz"
    stitch.open(
        cut.grid, Value(type="scores", dtype="float32", shape=scores.shape[1:]), None
    )
    items = cut.items
    for i in range(0, len(scores), chunk):
        part = slice(i, i + chunk)
        stitch.add(Items(items.keys[part], scores[part], items.placements[part]))
    result = stitch.close()
    try:
        score_grid.write_item(path, result)
        return result, score_grid.read(path)
    finally:
        stitch.release()


# ---- identity scores give the level back ----------------------------------


def level_pixels(slide: Path, mpp: float) -> tuple[int, np.ndarray]:
    """The level closest to `mpp` and its pixels, channels first, as float32."""
    with OpenSlide(slide) as opened:
        level = opened.closest_level(mpp)
        width, height = opened.level_dimensions[level]
        rgb = opened.read_tile(0, 0, width, height, level)
    return level, rgb.transpose(2, 0, 1).astype(np.float32)


@pytest.mark.parametrize(
    ("tile_size", "mpp", "stride_fraction", "tissue"),
    [
        (256, 0.25, 0.5, False),
        (200, 0.475, 0.5, False),
        (200, 0.475, 1.0, True),
        (256, 0.25, 0.5, True),
        (64, 1.0, 0.6875, False),
    ],
    ids=str,
)
# At a non-integer downsample OpenSlide resamples each read, so a tile
# is the level's pixels only where its origin is whole in level-0 pixels:
# multiples of 10 at 1.9. These tiles and strides stay on them.
def test_identity_scores_stitched_reproduce_the_level(
    tmp_path: Path,
    pyramid: Path,
    tile_size: int,
    mpp: float,
    stride_fraction: float,
    tissue: bool,
) -> None:
    options = {"tile_size": tile_size, "mpp": mpp, "stride_fraction": stride_fraction}

    _, stitched = cut_and_stitch(
        tmp_path, pyramid, options, lambda tile: tile, tissue=tissue, chunk=50
    )

    level, pixels = level_pixels(pyramid, mpp)
    _, height, width = pixels.shape
    assert (stitched.level, stitched.level_size) == (level, (width, height))
    assert stitched.cell_size == 1.0
    scored = stitched.scored[:height, :width]
    np.testing.assert_array_equal(
        stitched.values[:, :height, :width][:, scored], pixels[:, scored]
    )
    if tissue:
        assert not stitched.scored.all()
        # Tissue far from any glass edge is scored.
        ds = 3040 / width
        assert scored[
            int(300 / ds) : int(500 / ds), int(1000 / ds) : int(1400 / ds)
        ].all()
    else:
        assert scored.all()


# ---- landmark scores on a checkerboard ------------------------------------
# Checkerboards of 16 px squares at 0.5 µm/px, read as 32 px tiles: stride 0.5
# puts one tile every 16 px.


def checkerboard(tmp_path: Path, width: int, height: int) -> Path:
    y, x = np.indices((height, width))
    pixels = np.zeros((height, width, 3), dtype=np.uint8)
    pixels[..., 0] = ((x // 16 + y // 16) % 2) * 255
    folder = tmp_path / f"{width}x{height}"
    folder.mkdir(parents=True, exist_ok=True)
    return fake_slide(folder / "slide.tiff", pixels)


def landmark(size: int = 1) -> Callable[[np.ndarray], np.ndarray]:
    """Scores a tile with its origin's red value over 255, `size` x `size` times."""
    return lambda tile: np.full((1, size, size), tile[0, 0, 0] / 255, np.float32)


def board_grid(
    tmp_path: Path,
    width: int,
    height: int,
    score: Callable[[np.ndarray], np.ndarray],
    stride: float = 0.5,
) -> score_grid.ScoreGrid:
    slide = checkerboard(tmp_path, width, height)
    options = {"tile_size": 32, "mpp": 0.5, "stride_fraction": stride}
    _, grid = cut_and_stitch(tmp_path / slide.parent.name, slide, options, score)
    assert (grid.level, grid.level_size, grid.mpp) == (0, (width, height), (0.5, 0.5))
    return grid


def render(grid: score_grid.ScoreGrid) -> np.ndarray:
    """The level's pixels, each with the score of the cell it falls in."""
    width, height = grid.level_size
    rows = (np.arange(height) / grid.cell_size).astype(int)
    columns = (np.arange(width) / grid.cell_size).astype(int)
    return grid.values[0][np.ix_(rows, columns)]


@pytest.mark.parametrize(
    ("width", "height", "stride", "size"),
    [
        (112, 80, 0.5, 1),
        (128, 96, 1.0, 1),
        (112, 82, 0.3125, 1),
        (112, 80, 0.5, 2),
        (112, 80, 0.5, 3),
        (112, 80, 0.5, 64),
    ],
)
def test_padding_does_not_move_tile_placement(
    tmp_path: Path, width: int, height: int, stride: float, size: int
) -> None:
    aligned = board_grid(tmp_path / "a", width, height, landmark(size), stride)
    unaligned = board_grid(tmp_path / "u", 107, 75, landmark(size), stride)

    np.testing.assert_array_equal(render(unaligned), render(aligned)[:75, :107])


def test_scores_land_on_their_tiles_and_overlaps_are_averaged(tmp_path: Path) -> None:
    grid = board_grid(tmp_path, 112, 80, landmark())
    pixels = render(grid)

    # A tile every 16 px yields one score per 16 px.
    assert grid.cell_size == 16.0
    assert pixels[0, 0] == 0
    assert pixels[0, -1] == 1
    assert pixels[-1, 0] == 1
    assert pixels[-1, -1] == 0
    # Inside, four tiles overlap a cell: two black and two red origins.
    assert pixels[39, 55] == 0.5


def test_constant_scores_remain_constant_through_overlap_and_padding(
    tmp_path: Path,
) -> None:
    grid = board_grid(
        tmp_path, 107, 75, lambda _: np.full((1, 1, 1), 0.375, np.float32)
    )

    assert grid.scored.all()
    np.testing.assert_array_equal(render(grid), np.full((75, 107), 0.375))


# ---- the result -----------------------------------------------------------


def test_the_batch_size_does_not_change_the_grid(
    tmp_path: Path, tissue_slide: Path
) -> None:
    options = {"tile_size": 64, "mpp": 0.5}
    (tmp_path / "one").mkdir()
    (tmp_path / "many").mkdir()

    _, by_one = cut_and_stitch(
        tmp_path / "one", tissue_slide, options, landmark(8), chunk=1
    )
    _, by_many = cut_and_stitch(
        tmp_path / "many", tissue_slide, options, landmark(8), chunk=100
    )

    np.testing.assert_array_equal(by_one.values, by_many.values)
    np.testing.assert_array_equal(by_one.scored, by_many.scored)


def test_the_result_is_one_item_placed_over_the_level_with_the_cells_scale(
    tmp_path: Path, pyramid: Path
) -> None:
    options = {"tile_size": 128, "mpp": 0.475, "stride_fraction": 0.5}

    result, new = cut_and_stitch(tmp_path, pyramid, options, landmark(32))

    assert len(result) == 1
    assert result.keys == ((),)
    assert result.placements[0] == Placement(
        1, 0, 0, 1600, 1200, 1.9, (1600, 1200), new.mpp, 1 / new.cell_size
    )
    assert new.cell_size == 4.0
    assert new.level_size == (1600, 1200)
    assert result.values.shape == (1, 1, *new.values.shape[1:])


def test_a_stitch_with_no_tiles_gives_an_unscored_map(
    tmp_path: Path, tissue_slide: Path
) -> None:
    cut = run_split(
        Tiles.from_options({"tile_size": 64, "mpp": 0.5}), {"slide": tissue_slide}
    )
    stitch = Stitch.from_options({})
    path = tmp_path / "heatmap.npz"

    stitch.open(
        cut.grid,
        Value(type="scores", dtype="float32", shape=(1, 8, 8)),
        None,
    )
    score_grid.write_item(path, stitch.close())
    stitch.release()

    grid = score_grid.read(path)
    assert grid.values.shape == (1, 32, 32)
    assert np.isnan(grid.values).all()
