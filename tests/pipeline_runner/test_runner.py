"""The pipeline runner core: progress, failures, gathers' results, the output file.

Most tests resolve a small pipeline over `fake_slide()` (256 x 256 px at 0.5
µm/px, a pink disc on glass) read as 64 px tiles with stride 32: a 7 x 7 grid.
What a failed or cancelled run leaves on shared storage is the replica's, in
`test_replica.py`.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import numpy as np
import pytest
from ratiopath.openslide import OpenSlide

from components import InvalidInvocation
from components.value_types import scores as score_grid
from components.value_types import table as embedding_table
from model_service.contracts.failures import RunFailure
from model_service.model_host.guards import ModelInputError
from model_service.pipeline_runner import Concurrency, run_pipeline
from model_service.pipeline_runner.models import ModelNotReady
from tests.components.helpers import FakeHandle, corner, fake_slide, positional_slide
from tests.support.pipeline_catalog import model_file, resolve, run


if TYPE_CHECKING:
    from pathlib import Path

    from model_service.catalog.pipelines import ResolvedPipeline


KEYS = 49
HEATMAP = "{use: tiles, tile_size: 64, mpp: 0.5}, {model: m1}, {use: stitch}"


def heatmap(tmp_path: Path, steps: str = HEATMAP) -> ResolvedPipeline:
    return resolve(tmp_path / "catalog", steps, "heatmap", {"m1": model_file()})


@pytest.fixture
def slide(tmp_path: Path) -> Path:
    return fake_slide(tmp_path / "slide.tiff")


@pytest.fixture
def out(tmp_path: Path) -> Path:
    directory = tmp_path / "out"
    directory.mkdir()
    return directory


def test_progress_is_the_share_of_keys_done_skipped_tiles_included(
    tmp_path: Path, slide: Path, out: Path
) -> None:
    model = FakeHandle()
    progress: list[float] = []

    run(
        heatmap(tmp_path, f"{{use: tissue_otsu}}, {HEATMAP}"),
        {"slide": slide},
        out / "heatmap.npz",
        {"m1": model},
        concurrency=Concurrency(in_flight=1),
        report_progress=progress.append,
    )

    assert 0 < model.calls < KEYS
    assert progress == [i / KEYS for i in range(1, KEYS + 1)]


def test_progress_counts_every_key_of_a_stage_whose_tiles_are_all_dropped(
    tmp_path: Path,
) -> None:
    small = positional_slide(
        tmp_path / "small.tiff", size=(2048, 1536), downsamples=(1, 4), mpp=0.25
    )
    resolved = resolve(
        tmp_path / "catalog",
        "{use: tiles, tile_size: 256, mpp: 0.25, stride_fraction: 1.0},"
        " {model: segmenter}, {use: stitch}, {use: score_threshold},"
        " {use: tiles, tile_size: 128, mpp: 0.25, stride_fraction: 1.0},"
        " {model: grader}, {use: stack}",
        "corners",
        {
            "segmenter": model_file(
                256, 0.25, output="type: scores, shape: [1, 256, 256]"
            ),
            "grader": model_file(
                128, 0.25, output="type: embedding, summaries: [corner], shape: [1, 2]"
            ),
        },
    )
    reports: list[float] = []

    written = run(
        resolved,
        {"slide": small},
        tmp_path / "corners.h5",
        {
            "segmenter": FakeHandle(lambda _: np.zeros((1, 256, 256), np.float32)),
            "grader": FakeHandle(lambda tile: corner(tile)[np.newaxis]),
        },
        report_progress=reports.append,
    )

    # Nothing was found, so no tile was read; the header still names the producer.
    table = embedding_table.read(written)
    assert len(table.coordinates) == 0
    assert table.header.model_id == "grader"
    first_stage, second_stage = 8 * 6, 16 * 12
    assert len(reports) == first_stage + second_stage
    assert reports == sorted(reports)
    assert reports[-1] == 1.0


def test_a_run_keeps_a_full_model_batch_in_flight(
    tmp_path: Path, slide: Path, out: Path
) -> None:
    resolved = heatmap(tmp_path)
    batch = resolved.pipeline.models["m1"].batching.max_size
    # Each call waits until a whole batch is open, so fewer in flight times out.
    model = FakeHandle(together=batch)

    run(
        resolved,
        {"slide": slide},
        out / "heatmap.npz",
        {"m1": model},
        concurrency=Concurrency(in_flight=1),
    )

    assert model.peak == batch


def test_stacked_embeddings_come_out_in_key_order_whatever_order_they_finish(
    tmp_path: Path, pyramid: Path
) -> None:
    resolved = resolve(
        tmp_path / "catalog",
        "{use: tissue_otsu}, {use: tiles, tile_size: 200, mpp: 0.475, stride_fraction: 0.5},"
        " {model: encoder}, {use: stack}",
        "embeddings",
        {
            "encoder": model_file(
                200,
                0.475,
                output="type: embedding, summaries: [global, local], shape: [2, 2]",
            )
        },
    )

    def two_summaries(tile: np.ndarray) -> np.ndarray:
        return np.stack([corner(tile), corner(tile) + 1])

    table = embedding_table.read(
        run(
            resolved,
            {"slide": pyramid},
            tmp_path / "embeddings.h5",
            {"encoder": FakeHandle(two_summaries, jitter=True)},
            concurrency=Concurrency(2, 16),
        )
    )

    rows = [(int(c[0]), int(c[1])) for c in table.coordinates]
    assert rows == sorted(rows, key=lambda xy: (xy[1], xy[0]))
    # Level 1 is 1600 x 1200: 15 x 11 tiles of 200 every 100; glass is skipped.
    assert 0 < len(rows) < 15 * 11
    # Each row is the model's answer to the tile at its own coordinates.
    with OpenSlide(pyramid) as opened:
        first = [
            corner(opened.read_tile(x, y, 200, 200, 1).transpose(2, 0, 1))
            for x, y in rows
        ]
    np.testing.assert_array_equal(table.features[:, 0], first)
    np.testing.assert_array_equal(table.features[:, 1], table.features[:, 0] + 1)
    header = table.header
    assert (header.model_id, header.summary_names) == ("encoder", ("global", "local"))
    assert (header.slide_level, header.slide_width, header.slide_height) == (
        1,
        1600,
        1200,
    )
    assert (header.model_mpp, header.tile_size, header.stride) == (0.475, 200, 100)
    assert header.level_downsample == 1.9


def test_a_gathers_result_is_released_once_the_next_stage_is_done(
    tmp_path: Path, pyramid: Path
) -> None:
    log = tmp_path / "log"

    def model(tag: str) -> FakeHandle:
        def compute(tile: np.ndarray) -> np.ndarray:
            with log.open("a") as lines:
                lines.write(f"model {tag}\n")
            return tile[:1].astype(np.float32)

        return FakeHandle(compute)

    tiling = "{use: tiles, tile_size: 200, mpp: 0.475, stride_fraction: 0.5}"
    stages = [
        f"{tiling}, {{model: {tag}}}, {{use: logged_stitch, log: '{log}', tag: {tag}}}"
        for tag in "abc"
    ]
    resolved = resolve(
        tmp_path / "catalog",
        ", {use: score_threshold, threshold: 0.0}, ".join(stages),
        "map",
        {
            tag: model_file(200, 0.475, output="type: scores, shape: [1, 200, 200]")
            for tag in "abc"
        },
    )

    run(
        resolved,
        {"slide": pyramid},
        tmp_path / "map.npz",
        {tag: model(tag) for tag in "abc"},
    )

    lines = log.read_text().splitlines()
    events = [line for i, line in enumerate(lines) if i == 0 or line != lines[i - 1]]
    assert events == [
        "a open",
        "model a",
        "a close",
        "b open",
        "model b",
        "b close",
        "a release",
        "c open",
        "model c",
        "c close",
        "b release",
        "c release",
    ]


@pytest.mark.parametrize("ending", ["failure", "cancellation"])
def test_a_run_that_stops_in_its_second_stage_releases_every_gather_it_opened(
    tmp_path: Path, pyramid: Path, ending: str
) -> None:
    log = tmp_path / "log"
    tiling = "{use: tiles, tile_size: 200, mpp: 0.475, stride_fraction: 0.5}"
    resolved = resolve(
        tmp_path / "catalog",
        ", {use: score_threshold, threshold: 0.0}, ".join(
            f"{tiling}, {{model: {tag}}}, {{use: logged_stitch, log: '{log}', tag: {tag}}}"
            for tag in "ab"
        ),
        "map",
        {
            tag: model_file(200, 0.475, output="type: scores, shape: [1, 200, 200]")
            for tag in "ab"
        },
    )
    first = FakeHandle(lambda tile: tile[:1].astype(np.float32))
    fail_at, held_from = (3, 0) if ending == "failure" else (0, 3)
    second = FakeHandle(
        lambda tile: tile[:1].astype(np.float32), fail_at=fail_at, held_from=held_from
    )

    async def stopped() -> None:
        task = asyncio.create_task(
            run_pipeline(
                resolved.pipeline,
                {"slide": pyramid},
                tmp_path / "map.npz",
                {"a": first, "b": second},
            )
        )
        if ending == "cancellation":
            await asyncio.wait_for(second.held.wait(), 30)
            task.cancel()
        await task

    with pytest.raises((RunFailure, asyncio.CancelledError)):
        asyncio.run(stopped())

    lines = log.read_text().splitlines()
    assert {"a release", "b release"} <= set(lines)
    assert not (tmp_path / "map.npz").exists()


def test_a_model_free_pipeline_runs_without_handles(
    tmp_path: Path, slide: Path, out: Path
) -> None:
    resolved = resolve(
        tmp_path / "catalog",
        "{use: tiles, tile_size: 64, mpp: 0.5}, {use: mean_intensity}, {use: stitch}",
        "heatmap",
    )

    grid = score_grid.read(run(resolved, {"slide": slide}, out / "heatmap.npz"))

    assert grid.values.shape == (1, 8, 8)
    assert grid.scored.all()


def refuse(_: np.ndarray) -> np.ndarray:
    """A model host refusing the value it was sent, as its input guard does."""
    raise ModelInputError("m1 takes another value")


@pytest.mark.parametrize(
    ("model", "code", "retryable"),
    [
        (FakeHandle(fail_at=5), "model_failed", True),
        (
            FakeHandle(lambda _: np.full((1, 1, 1), np.nan, np.float32)),
            "invalid_model_output",
            False,
        ),
        (
            FakeHandle(lambda _: np.zeros((2, 1, 1), np.float32)),
            "invalid_model_output",
            False,
        ),
        (FakeHandle(refuse), "run_internal_error", False),
    ],
    ids=["call fails", "not finite", "wrong shape", "input refused"],
)
def test_a_failing_model_fails_the_run_with_its_code_and_writes_nothing(
    tmp_path: Path,
    slide: Path,
    out: Path,
    model: FakeHandle,
    code: str,
    retryable: bool,
) -> None:
    with pytest.raises(RunFailure) as raised:
        run(heatmap(tmp_path), {"slide": slide}, out / "heatmap.npz", {"m1": model})

    assert (raised.value.code, raised.value.retryable) == (code, retryable)
    assert list(out.iterdir()) == []


def test_a_model_call_that_fails_once_is_retried_and_the_run_succeeds(
    tmp_path: Path, slide: Path, out: Path
) -> None:
    model = FakeHandle(fail_at=5, failures=1)

    grid = score_grid.read(
        run(heatmap(tmp_path), {"slide": slide}, out / "heatmap.npz", {"m1": model})
    )

    assert grid.scored.all()
    assert model.calls == KEYS + 1


def test_a_model_at_capacity_hands_the_run_back_without_retrying(
    tmp_path: Path, slide: Path, out: Path
) -> None:
    class Full(FakeHandle):
        async def infer(self, value: np.ndarray) -> np.ndarray:
            self.calls += 1
            raise ModelNotReady("m1", "is at capacity")

    model = Full()

    with pytest.raises(ModelNotReady):
        run(heatmap(tmp_path), {"slide": slide}, out / "heatmap.npz", {"m1": model})

    assert model.calls < KEYS
    assert list(out.iterdir()) == []


@pytest.mark.parametrize(
    ("error", "retryable"),
    [(RuntimeError("bug"), False), (OSError(28, "No space left on device"), True)],
    ids=["bug", "storage"],
)
def test_an_unexpected_error_fails_the_run_as_internal_retrying_storage_errors(
    tmp_path: Path, slide: Path, out: Path, error: Exception, retryable: bool
) -> None:
    def broken(_: float) -> None:
        raise error

    with pytest.raises(RunFailure) as raised:
        run(
            heatmap(tmp_path),
            {"slide": slide},
            out / "heatmap.npz",
            {"m1": FakeHandle()},
            report_progress=broken,
        )

    assert (raised.value.code, raised.value.retryable) == (
        "run_internal_error",
        retryable,
    )
    assert list(out.iterdir()) == []


def test_features_of_another_shape_than_declared_fail_the_run(
    tmp_path: Path, slide: Path, out: Path
) -> None:
    resolved = resolve(
        tmp_path / "catalog",
        "{use: tiles, tile_size: 64, mpp: 0.5}, {model: m1}, {use: stack}",
        "embeddings",
        {"m1": model_file(output="type: embedding, summaries: [tile], shape: [1, 4]")},
    )
    growing = FakeHandle(
        lambda _: np.ones((1, 4 if growing.calls < 5 else 5), np.float32)
    )

    with pytest.raises(RunFailure) as raised:
        run(resolved, {"slide": slide}, out / "embeddings.h5", {"m1": growing})

    assert (raised.value.code, raised.value.retryable) == (
        "invalid_model_output",
        False,
    )
    assert list(out.iterdir()) == []


def test_cancelling_a_run_twice_still_waits_for_running_reads_before_closing_the_split(
    tmp_path: Path, slide: Path, out: Path
) -> None:
    resolved = resolve(
        tmp_path / "catalog",
        "{use: slow_tiles, load_s: 0.5}, {use: mean_intensity}, {use: stitch}",
        "heatmap",
    )

    async def cancel_while_reading() -> None:
        task = asyncio.create_task(
            run_pipeline(resolved.pipeline, {"slide": slide}, out / "t.npz", {})
        )
        await asyncio.sleep(0.1)
        task.cancel()
        await asyncio.sleep(0.05)
        task.cancel()
        await task

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cancel_while_reading())
    assert list(out.iterdir()) == []


def test_the_run_logs_the_time_each_step_takes(
    tmp_path: Path, slide: Path, out: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="model_service.pipeline_runner"):
        run(heatmap(tmp_path), {"slide": slide}, out / "h.npz", {"m1": FakeHandle()})

    summary = caplog.records[-1].getMessage()
    assert "1 stages" in summary
    for stage in ("tiles", "model m1", "stitch", "output"):
        assert f"{stage} " in summary and " ms" in summary


@pytest.mark.parametrize(
    ("inputs", "output", "message"),
    [
        ({}, "h.npz", "missing required ['slide']"),
        (
            {"slide": "slide.tiff", "mask": "slide.tiff"},
            "h.npz",
            "unknown ['mask']",
        ),
        ({"slide": "slide.tiff"}, "slide.tiff", "must not replace an input"),
        ({"slide": "slide.tiff"}, "slide.tiff/h.npz", "not a directory"),
        ({"slide": "slide.tiff"}, "x" * 250 + ".npz", "name is too long"),
    ],
)
def test_inputs_and_an_output_that_do_not_fit_are_refused(
    tmp_path: Path,
    slide: Path,
    out: Path,
    inputs: dict[str, str],
    output: str,
    message: str,
) -> None:
    with pytest.raises(InvalidInvocation) as raised:
        run(
            heatmap(tmp_path),
            {k: tmp_path / v for k, v in inputs.items()},
            tmp_path / output,
            {"m1": FakeHandle()},
        )

    assert message in str(raised.value)


def test_a_directory_given_as_an_output_is_refused_and_left_intact(
    tmp_path: Path, slide: Path, out: Path
) -> None:
    (out / "keep.txt").write_text("results")

    with pytest.raises(InvalidInvocation, match="is a directory"):
        run(heatmap(tmp_path), {"slide": slide}, out, {"m1": FakeHandle()})

    assert (out / "keep.txt").read_text() == "results"


def test_a_pipeline_runs_again_with_components_of_its_own(
    tmp_path: Path, slide: Path, out: Path
) -> None:
    resolved = heatmap(tmp_path)

    first = run(resolved, {"slide": slide}, out / "a.npz", {"m1": FakeHandle()})
    second = run(resolved, {"slide": slide}, out / "b.npz", {"m1": FakeHandle()})

    a, b = score_grid.read(first), score_grid.read(second)
    # Tiles arrive in key order, so the maps are the same to the bit.
    np.testing.assert_array_equal(a.values, b.values)
    np.testing.assert_array_equal(a.scored, b.scored)
