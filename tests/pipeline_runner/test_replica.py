"""The pipeline-runner replica core: a run request in, the output on shared storage out.

Each test resolves a small pipeline the way the control plane does and runs it
with fake model handles below a shared-storage root. What a failed or
cancelled run leaves behind, and the progress its provider hears, are checked
here once for every pipeline.
"""

from __future__ import annotations

import asyncio
import copy
import re
import shutil
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest

from components import InvalidInvocation
from components.value_types import scores as score_grid
from model_service.contracts.failures import FailureCode, RunFailure
from model_service.contracts.input_access import (
    InputAccess,
    InputAccessFactory,
)
from model_service.contracts.invocation import (
    ExecutionContext,
    InputAccessContext,
    Invocation,
    SharedPathInput,
)
from model_service.contracts.pipeline_http import PipelineRunRequest
from model_service.contracts.result import ModelRun, RunResult, SharedArtifact
from model_service.pipeline_runner.models import ModelNotReady
from model_service.pipeline_runner.replica import PipelineReplica
from model_service.pipeline_runner.settings import ReplicaSettings
from model_service.providers.shared_storage.access import SharedStorageAccessFactory
from model_service.providers.shared_storage.runner import input_access
from tests.components.helpers import FakeHandle, fake_slide
from tests.support.pipeline_catalog import model_file, resolve


if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from model_service.catalog.pipelines import ResolvedPipeline


HEATMAP = "{use: tiles, tile_size: 64, mpp: 0.5}, {model: m1}, {use: stitch}"
WEIGHTS = "/weights/model.onnx"


@pytest.fixture
def resolved(tmp_path: Path) -> ResolvedPipeline:
    return resolve(tmp_path / "catalog", HEATMAP, "heatmap", {"m1": model_file()})


def handle(resolved: ResolvedPipeline, **options: Any) -> FakeHandle:
    """Model `m1`'s handle, running what the pipeline was resolved with."""
    return FakeHandle(
        digest=resolved.model_digests["m1"], weights_revision=WEIGHTS, **options
    )


@pytest.fixture
def storage(tmp_path: Path) -> Path:
    root = tmp_path / "shared"
    root.mkdir()
    fake_slide(root / "slide.tiff")
    return root


def request(
    resolved: ResolvedPipeline,
    root: Path,
    *,
    output_path: str | None = "out/heatmap.npz",
    deadline: timedelta = timedelta(minutes=5),
    **inputs: str,
) -> PipelineRunRequest:
    return PipelineRunRequest(
        invocation=Invocation(
            inputs={
                name: SharedPathInput(path)
                for name, path in ({"slide": "slide.tiff"} | inputs).items()
            },
            parameters=None,
            input_access=InputAccessContext("shared_storage", {"root": str(root)}),
            deadline_at=datetime.now(UTC) + deadline,
            output_path=output_path,
        ),
        pipeline=resolved.document,
    )


def run(
    run_request: PipelineRunRequest,
    handle: FakeHandle,
    allowed: Path,
) -> RunResult:
    replica = PipelineReplica(
        ReplicaSettings(shared_storage_roots=(allowed,)),
        access=input_access((allowed,)),
        models=lambda model_id: handle,
    )
    return asyncio.run(replica.run(run_request))


def test_a_run_writes_its_output_where_the_request_says(
    resolved: ResolvedPipeline, storage: Path
) -> None:
    model = handle(resolved)

    result = run(request(resolved, storage), model, storage)

    path = storage / "out" / "heatmap.npz"
    assert result == RunResult(
        {"heatmap": SharedArtifact(str(path), score_grid.FORMAT.media_type)},
        models={
            "m1": ModelRun(
                digest=resolved.model_digests["m1"],
                weights_revision=WEIGHTS,
                execution_providers=["CPUExecutionProvider"],
            )
        },
    )
    assert score_grid.read(path).values.shape == (1, 8, 8)
    assert model.calls == 49


def test_without_an_output_path_the_output_is_named_after_itself(
    resolved: ResolvedPipeline, storage: Path
) -> None:
    result = run(
        request(resolved, storage, output_path=None), handle(resolved), storage
    )

    assert result.outputs["heatmap"].path == str(storage / "heatmap.npz")


def test_a_model_running_another_declaration_is_a_retryable_contract_mismatch(
    resolved: ResolvedPipeline, storage: Path
) -> None:
    other = FakeHandle(digest="0" * 64, weights_revision=WEIGHTS)

    with pytest.raises(RunFailure) as raised:
        run(request(resolved, storage), other, storage)

    assert (raised.value.code, raised.value.retryable) == (
        "model_contract_mismatch",
        True,
    )
    assert "m1" in raised.value.safe_message
    assert other.calls == 0
    assert not (storage / "out").exists()


def test_a_model_without_a_replica_hands_the_run_back_before_any_work(
    resolved: ResolvedPipeline, storage: Path
) -> None:
    class Unplaced(FakeHandle):
        async def describe(self) -> dict[str, Any]:
            await asyncio.Event().wait()
            raise AssertionError

    model = Unplaced()
    replica = PipelineReplica(
        ReplicaSettings(shared_storage_roots=(storage,), model_wait_seconds=0.01),
        access=input_access((storage,)),
        models=lambda model_id: model,
    )

    with pytest.raises(ModelNotReady):
        asyncio.run(replica.run(request(resolved, storage)))

    assert model.calls == 0
    assert not (storage / "out").exists()


def test_a_model_that_does_not_say_what_it_runs_is_a_contract_mismatch(
    resolved: ResolvedPipeline, storage: Path
) -> None:
    class Silent(FakeHandle):
        async def describe(self) -> dict[str, Any]:
            return {"id": "m1", "digest": resolved.model_digests["m1"]}

    silent = Silent()

    with pytest.raises(RunFailure) as raised:
        run(request(resolved, storage), silent, storage)

    assert (raised.value.code, raised.value.retryable) == (
        "model_contract_mismatch",
        True,
    )
    assert silent.calls == 0


URI = "file:///weights/model.onnx"
SHA256 = "a" * 64


@pytest.mark.parametrize(
    ("running", "refused"),
    [(f"{URI}@sha256:{SHA256}", False), (f"{URI}@sha256:{'b' * 64}", True)],
)
def test_a_model_must_run_the_weights_its_file_pins(
    tmp_path: Path, storage: Path, running: str, refused: bool
) -> None:
    pinned = model_file().replace(
        "{use: local, path: /weights/model.onnx}",
        f'{{use: mlflow, uri: "{URI}", sha256: "{SHA256}"}}',
    )
    resolved = resolve(tmp_path / "catalog", HEATMAP, "heatmap", {"m1": pinned})
    model = FakeHandle(digest=resolved.model_digests["m1"], weights_revision=running)

    if not refused:
        run(request(resolved, storage), model, storage)
        assert model.calls > 0
        return
    with pytest.raises(RunFailure) as raised:
        run(request(resolved, storage), model, storage)
    assert (raised.value.code, raised.value.retryable) == (
        "model_contract_mismatch",
        True,
    )
    assert "weights" in raised.value.safe_message
    assert model.calls == 0


@pytest.mark.parametrize(
    ("inputs", "message"),
    [
        ({}, "missing required ['slide']"),
        ({"slide": "slide.tiff", "mask": "slide.tiff"}, "unknown ['mask']"),
    ],
    ids=["missing", "unknown"],
)
def test_inputs_that_do_not_fit_are_refused_before_any_model_is_asked(
    resolved: ResolvedPipeline, storage: Path, inputs: dict[str, str], message: str
) -> None:
    sent = request(resolved, storage)
    invocation = replace(
        sent.invocation,
        inputs={name: SharedPathInput(path) for name, path in inputs.items()},
    )
    model = handle(resolved)

    with pytest.raises(InvalidInvocation, match=re.escape(message)):
        run(replace(sent, invocation=invocation), model, storage)
    assert model.calls == 0


def test_a_root_outside_the_allowed_ones_is_refused(
    resolved: ResolvedPipeline, storage: Path, tmp_path: Path
) -> None:
    other = tmp_path / "elsewhere"
    other.mkdir()
    model = handle(resolved)

    with pytest.raises(InvalidInvocation, match="not allowed"):
        run(request(resolved, storage), model, other)
    with pytest.raises(InvalidInvocation):
        run(request(resolved, storage, output_path="../escape.npz"), model, storage)
    assert model.calls == 0


def test_a_document_changed_after_admission_is_refused(
    resolved: ResolvedPipeline, storage: Path
) -> None:
    changed = copy.deepcopy(resolved.document)
    changed["steps"][0]["stride_fraction"] = 0.25
    run_request = request(resolved, storage)
    run_request = PipelineRunRequest(run_request.invocation, changed)

    with pytest.raises(InvalidInvocation, match="digest"):
        run(run_request, handle(resolved), storage)


def test_a_run_past_its_deadline_fails_without_output(
    resolved: ResolvedPipeline, storage: Path
) -> None:
    run_request = request(resolved, storage, deadline=timedelta(seconds=-1))

    with pytest.raises(RunFailure) as raised:
        run(run_request, handle(resolved), storage)

    assert raised.value.code == "run_deadline_exceeded"
    assert [p for p in storage.rglob("*") if p.is_file()] == [storage / "slide.tiff"]


class Watched(InputAccess):
    """Shared-storage access that hands progress and its close to the test."""

    def __init__(
        self,
        shared: InputAccess,
        close: Callable[[], Awaitable[None]] | None,
        progress: Callable[[float], None] | None,
    ) -> None:
        self._shared = shared
        self._close = close
        self._progress = progress

    def input_path(self, name: str) -> Path:
        return self._shared.input_path(name)

    def output_path(self, relative_path: str) -> Path:
        return self._shared.output_path(relative_path)

    async def report_progress(self, fraction: float) -> None:
        if self._progress is not None:
            self._progress(fraction)

    async def aclose(self) -> None:
        if self._close is None:
            await self._shared.aclose()
        else:
            await self._close()


class Access(InputAccessFactory):
    """Shared-storage access factory whose accesses the test watches."""

    def __init__(
        self,
        storage: Path,
        close: Callable[[], Awaitable[None]] | None = None,
        progress: Callable[[float], None] | None = None,
    ) -> None:
        self._storage = storage
        self._close = close
        self._progress = progress

    async def create(
        self, invocation: Invocation, execution_context: ExecutionContext
    ) -> InputAccess:
        shared = await SharedStorageAccessFactory([self._storage]).create(
            invocation, execution_context
        )
        return Watched(shared, self._close, self._progress)


def replica(storage: Path, access: Any, **options: Any) -> PipelineReplica:
    return PipelineReplica(
        ReplicaSettings(shared_storage_roots=(storage,)),
        access={"shared_storage": access},
        **options,
    )


async def failing_close() -> None:
    raise OSError("provider credential is secret")


def test_a_failed_cleanup_keeps_the_runs_outcome(
    resolved: ResolvedPipeline, storage: Path
) -> None:
    models = {"m1": handle(resolved)}
    core = replica(storage, Access(storage, failing_close), models=models.__getitem__)

    result = asyncio.run(core.run(request(resolved, storage)))
    with pytest.raises(RunFailure) as raised:
        models["m1"] = FakeHandle(digest="0" * 64, weights_revision=WEIGHTS)
        asyncio.run(core.run(request(resolved, storage)))

    assert set(result.outputs) == {"heatmap"}
    assert raised.value.code == "model_contract_mismatch"


def test_the_deadline_covers_opening_the_inputs(
    resolved: ResolvedPipeline, storage: Path
) -> None:
    cancelled = asyncio.Event()

    class Blocking:
        async def create(self, *_args: object) -> InputAccess:
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
            raise AssertionError

    model = handle(resolved)
    run_request = request(resolved, storage, deadline=timedelta(milliseconds=50))

    with pytest.raises(RunFailure) as raised:
        asyncio.run(
            asyncio.wait_for(
                replica(storage, Blocking(), models=lambda _: model).run(run_request),
                timeout=1,
            )
        )

    assert (raised.value.code, raised.value.retryable) == (
        "run_deadline_exceeded",
        False,
    )
    assert cancelled.is_set()


def test_cleanup_is_bounded(resolved: ResolvedPipeline, storage: Path) -> None:
    async def scenario() -> RunResult:
        close_cancelled = asyncio.Event()

        async def hanging_close() -> None:
            try:
                await asyncio.Event().wait()
            finally:
                close_cancelled.set()

        model = handle(resolved)
        core = replica(
            storage,
            Access(storage, hanging_close),
            models=lambda _: model,
            cleanup_timeout_seconds=0.02,
        )
        result = await asyncio.wait_for(core.run(request(resolved, storage)), 5)
        await asyncio.wait_for(close_cancelled.wait(), 1)
        return result

    assert set(asyncio.run(scenario()).outputs) == {"heatmap"}


def test_a_cancelled_run_waits_for_cleanup_however_often_cancelled(
    resolved: ResolvedPipeline, storage: Path
) -> None:
    async def scenario() -> None:
        closing = asyncio.Event()
        release = asyncio.Event()
        closed = asyncio.Event()

        async def slow_close() -> None:
            closing.set()
            await release.wait()
            closed.set()

        stuck = handle(resolved, held_from=1)
        core = replica(storage, Access(storage, slow_close), models=lambda _: stuck)
        task = asyncio.create_task(core.run(request(resolved, storage)))
        await asyncio.wait_for(stuck.held.wait(), 5)
        task.cancel()
        await asyncio.wait_for(closing.wait(), 1)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1)
        assert closed.is_set()

    asyncio.run(scenario())


# ---- two stages: what a failed or cancelled run leaves, and its progress ----

CASCADE = (
    "{use: tiles, tile_size: 200, mpp: 0.475, stride_fraction: 0.5}, {model: first},"
    " {use: stitch}, {use: score_threshold},"
    " {use: tiles, tile_size: 96, mpp: 0.475, stride_fraction: 0.5}, {model: second},"
    " {use: stitch}"
)
CASCADE_MODELS = {
    "first": model_file(200, 0.475, output="type: scores, shape: [1, 200, 200]"),
    "second": model_file(96, 0.475, output="type: scores, shape: [3, 96, 96]"),
}


def halve(tile: np.ndarray) -> np.ndarray:
    """One channel of 0.5 or more wherever there is a tile, so every cell passes."""
    return tile[:1].astype(np.float32) / 510 + np.float32(0.5)


def as_scores(tile: np.ndarray) -> np.ndarray:
    return tile.astype(np.float32)


@pytest.fixture
def cascade(tmp_path: Path, storage: Path, pyramid: Path) -> ResolvedPipeline:
    """Two stages over `positional_slide`, the output `map`."""
    shutil.copy(pyramid, storage / "slide.tiff")
    return resolve(tmp_path / "cascade", CASCADE, "map", CASCADE_MODELS)


def cascade_handles(resolved: ResolvedPipeline, **second: Any) -> dict[str, FakeHandle]:
    """The first model's handle as is, the second's with `second`'s options."""
    digests = resolved.model_digests
    return {
        "first": FakeHandle(halve, digests["first"]),
        "second": FakeHandle(as_scores, digests["second"], **second),
    }


def files(storage: Path) -> list[str]:
    return sorted(p.name for p in storage.rglob("*") if p.is_file())


def test_a_model_failing_in_the_second_stage_keeps_the_file_it_would_have_replaced(
    storage: Path, cascade: ResolvedPipeline
) -> None:
    (storage / "map.npz").write_bytes(b"the previous map")
    models = cascade_handles(cascade, fail_at=3)
    core = PipelineReplica(
        ReplicaSettings(shared_storage_roots=(storage,)),
        access=input_access((storage,)),
        models=models.__getitem__,
    )

    with pytest.raises(RunFailure) as raised:
        asyncio.run(core.run(request(cascade, storage, output_path=None)))

    assert raised.value.code == FailureCode.MODEL_FAILED
    assert models["second"].calls >= 3
    assert (storage / "map.npz").read_bytes() == b"the previous map"
    assert files(storage) == ["map.npz", "slide.tiff"]


def test_cancelling_a_run_in_its_second_stage_leaves_nothing_behind(
    storage: Path, cascade: ResolvedPipeline
) -> None:
    models = cascade_handles(cascade, held_from=2)
    core = PipelineReplica(
        ReplicaSettings(shared_storage_roots=(storage,)),
        access=input_access((storage,)),
        models=models.__getitem__,
    )

    async def cancelled() -> None:
        task = asyncio.create_task(core.run(request(cascade, storage)))
        await asyncio.wait_for(models["second"].held.wait(), 30)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancelled())

    assert models["first"].calls > 0
    assert files(storage) == ["slide.tiff"]


def test_progress_across_both_stages_reaches_the_provider_in_order_and_ends_at_one(
    storage: Path, cascade: ResolvedPipeline
) -> None:
    sent: list[float] = []
    first_half, second_half = asyncio.Event(), asyncio.Event()

    def heard(fraction: float) -> None:
        sent.append(fraction)
        if fraction < 0.5:
            first_half.set()
        elif fraction < 1:
            second_half.set()

    # Each model holds its later tiles until the provider heard of its stage.
    # The second stage has about 33 x 25 keys, half the run: its first 59 tiles move
    # the run by more than the percentage point a send needs.
    models = {
        "first": FakeHandle(
            halve,
            cascade.model_digests["first"],
            held_from=9,
            until=first_half,
        ),
        "second": FakeHandle(
            as_scores,
            cascade.model_digests["second"],
            held_from=60,
            until=second_half,
        ),
    }
    core = replica(
        storage,
        Access(storage, progress=heard),
        models=models.__getitem__,
        progress_interval_seconds=0.001,
    )

    asyncio.run(core.run(request(cascade, storage, output_path=None)))

    assert sent == sorted(sent)
    # Full once, at the end; a share of half belongs to each stage before it.
    assert sent.count(1.0) == 1
    assert first_half.is_set() and second_half.is_set()
    assert files(storage) == ["map.npz", "slide.tiff"]
