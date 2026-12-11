"""The pipeline-runner replica core: one run request, checked and executed.

Per request, in order, before the deadline:

1. the resolved document is read back and its digest checked;
2. each model it names is asked for `describe()`; one that doesn't answer
   within `model_wait_seconds` (no replica yet, e.g. no GPU free) is
   `ModelNotReady`, so the job goes back to the queue before any work; a
   digest that
   differs from the document's, or weights other than the ones its file pins
   (a Hugging Face commit, an MLflow `sha256`), is `model_contract_mismatch`,
   retryable since Ray may not have caught up with a catalog change yet;
3. the provider's input access opens the inputs and says where the output
   goes: below the request's shared-storage root, which must lie within the
   replica's allowed roots, or in an EMPAIA job's workspace, with each input
   converted by its recorded EAD type;
4. `run_pipeline` runs it, with progress passed to the access;
5. the result names the output's file and its format's media type, and
   what each model ran (digest, weights, execution providers).

No Ray here: the Serve wrapper (`serve.py`) gives it Ray handles, tests give
it fakes.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from pydantic import TypeAdapter, ValidationError

from components import InvalidInvocation
from model_service.catalog.pipelines import ResolvedPipelineInvalid, load_resolved
from model_service.contracts.failures import FailureCode, RunFailure
from model_service.contracts.input_access import close_resource
from model_service.contracts.log_context import logging_execution
from model_service.contracts.result import ModelRun, RunResult, SharedArtifact
from model_service.pipeline_runner.engine import Concurrency
from model_service.pipeline_runner.models import ModelNotReady, RayModel
from model_service.pipeline_runner.progress import reporting_progress
from model_service.pipeline_runner.run import run_pipeline


if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping
    from pathlib import Path

    from model_service.catalog.pipelines import Pipeline, ResolvedPipeline
    from model_service.contracts.input_access import (
        InputAccess,
        InputAccessFactory,
    )
    from model_service.contracts.invocation import InputAccessKind, Invocation
    from model_service.contracts.pipeline_http import PipelineRunRequest
    from model_service.pipeline_runner.models import DescribedModel
    from model_service.pipeline_runner.settings import ReplicaSettings


logger = logging.getLogger(__name__)

_MODEL_RUN: TypeAdapter[ModelRun] = TypeAdapter(ModelRun)
# The `describe()` keys a run's result records, beside `id`.
_DESCRIBED = ("digest", "weights_revision", "execution_providers")


class PipelineReplica:
    """Runs resolved pipelines for one runner replica."""

    def __init__(
        self,
        settings: ReplicaSettings,
        *,
        access: Mapping[InputAccessKind, InputAccessFactory],
        models: Callable[[str], DescribedModel] = RayModel,
        progress_interval_seconds: float = 10,
        cleanup_timeout_seconds: float = 10,
    ) -> None:
        """Take the replica's limits and allowed roots.

        Args:
            settings: Threads and tiles in flight per run.
            access: The providers' input access, by the kind each serves.
            models: Gives a model's handle by ID.
            progress_interval_seconds: Time between two progress sends.
            cleanup_timeout_seconds: Time allowed for closing the access.
        """
        self._concurrency = Concurrency(
            read_threads=settings.num_threads,
            in_flight=settings.max_concurrent_tasks,
        )
        self._access = access
        self._models = models
        self._model_wait_seconds = settings.model_wait_seconds
        self._progress_interval_seconds = progress_interval_seconds
        self._cleanup_timeout_seconds = cleanup_timeout_seconds

    async def run(self, request: PipelineRunRequest) -> RunResult:
        """Check and run one request before its deadline.

        Args:
            request: The resolved document, the invocation and the attempt.

        Returns:
            The output's file and media type.

        Raises:
            InvalidInvocation: The document was changed or doesn't resolve,
                or the inputs, root or output path are invalid.
            ModelNotReady: A model had no replica answering in time.
            RunFailure: `model_contract_mismatch` (a model runs
                another declaration), `run_deadline_exceeded`, or what
                the run raised (`model_failed`, `invalid_model_output`,
                `run_internal_error`).
        """
        with logging_execution(request.execution_context.execution_id):
            try:
                resolved = load_resolved(request.pipeline)
            except ResolvedPipelineInvalid as error:
                raise InvalidInvocation(str(error)) from error
            remaining = (
                request.invocation.deadline_at - datetime.now(UTC)
            ).total_seconds()
            timeout = asyncio.timeout(max(0, remaining))
            try:
                async with timeout:
                    return await self._run(resolved, request)
            except TimeoutError as error:
                if not timeout.expired():
                    raise
                raise RunFailure(
                    code=FailureCode.DEADLINE_EXCEEDED,
                    safe_message="pipeline deadline was exceeded",
                    retryable=False,
                ) from error

    async def _run(
        self, resolved: ResolvedPipeline, request: PipelineRunRequest
    ) -> RunResult:
        """Verify the models, open the access, run, and close the access.

        Args:
            resolved: The pipeline read back from the request's document.
            request: The run request.

        Returns:
            The output's file and media type.

        Raises:
            InvalidInvocation: For an unsupported access kind or inputs that
                don't fit the pipeline.
            RunFailure: From the model checks and the run.
        """
        pipeline = resolved.pipeline
        invocation = request.invocation
        _check_inputs(pipeline, invocation.inputs)
        verified = {
            model_id: await self._verified(
                model_id, digest, pipeline.models[model_id].loader.expected_revision()
            )
            for model_id, digest in resolved.model_digests.items()
        }
        models = {model_id: handle for model_id, (handle, _) in verified.items()}
        factory = self._access.get(invocation.input_access.kind)
        if factory is None:
            raise InvalidInvocation("unsupported input access kind")
        access = await factory.create(invocation, request.execution_context)
        try:
            inputs = {name: access.input_path(name) for name in invocation.inputs}
            destination = _destination(pipeline, invocation, access)
            async with reporting_progress(
                access.report_progress, interval_seconds=self._progress_interval_seconds
            ) as report_progress:
                written = await run_pipeline(
                    pipeline,
                    inputs,
                    destination,
                    models,
                    concurrency=self._concurrency,
                    report_progress=report_progress,
                )
        finally:
            await self._close(access)
        output = pipeline.output
        return RunResult(
            outputs={
                output.name: SharedArtifact(str(written), output.format.media_type)
            },
            models={model_id: ran for model_id, (_, ran) in verified.items()},
        )

    async def _verified(
        self, model_id: str, digest: str, weights: str | None
    ) -> tuple[DescribedModel, ModelRun]:
        """A model's handle, after its `describe()` matched the document.

        Args:
            model_id: The model.
            digest: Its digest in the resolved document.
            weights: The weights revision its file pins, or None if it pins none.

        Returns:
            The handle, and what it runs for the run's result.

        Raises:
            ModelNotReady: `describe()` didn't answer in `model_wait_seconds`.
            RunFailure: `model_failed` (retryable) if `describe()` fails;
                `model_contract_mismatch` (retryable: Ray may still be rolling out
                the catalog the pipeline was admitted with) if the digest or pinned
                weights differ.
        """
        wait = asyncio.timeout(self._model_wait_seconds)
        try:
            handle = self._models(model_id)
            async with wait:
                running = await handle.describe()
        except TimeoutError as error:
            if not wait.expired():
                raise RunFailure(
                    code=FailureCode.MODEL_FAILED,
                    safe_message=f"model {model_id!r} could not be reached",
                    retryable=True,
                ) from error
            logger.warning("model %s has no replica ready; requeueing", model_id)
            raise ModelNotReady(model_id) from error
        except ModelNotReady:
            raise
        except Exception as error:
            raise RunFailure(
                code=FailureCode.MODEL_FAILED,
                safe_message=f"model {model_id!r} could not be reached",
                retryable=True,
            ) from error
        if not isinstance(running, dict) or running.get("digest") != digest:
            raise RunFailure(
                code=FailureCode.MODEL_CONTRACT_MISMATCH,
                safe_message=(
                    f"model {model_id!r} is running a declaration that differs "
                    "from the one the pipeline was admitted with"
                ),
                retryable=True,
            )
        if weights is not None and running.get("weights_revision") != weights:
            raise RunFailure(
                code=FailureCode.MODEL_CONTRACT_MISMATCH,
                safe_message=(
                    f"model {model_id!r} is running other weights than its file pins"
                ),
                retryable=True,
            )
        try:
            ran = _MODEL_RUN.validate_python(
                {key: running.get(key) for key in _DESCRIBED}
            )
        except ValidationError as error:
            raise RunFailure(
                code=FailureCode.MODEL_CONTRACT_MISMATCH,
                safe_message=f"model {model_id!r} does not report what it runs",
                retryable=True,
            ) from error
        return handle, ran

    async def _close(self, access: InputAccess) -> None:
        """Close the access, logging a failure rather than hiding the run's outcome.

        Args:
            access: The run's input access.

        Raises:
            asyncio.CancelledError: If the close is cancelled.
        """
        try:
            await close_resource(
                access.aclose, timeout_seconds=self._cleanup_timeout_seconds
            )
        except Exception:
            logger.warning("input access cleanup failed", exc_info=True)


def _check_inputs(pipeline: Pipeline, names: Collection[str]) -> None:
    """Refuse missing required inputs and inputs the pipeline doesn't read.

    Checked first, before any model is asked or input opened.

    Args:
        pipeline: The pipeline.
        names: The input names the invocation gives.

    Raises:
        InvalidInvocation: Naming the missing and unknown inputs.
    """
    declared = pipeline.inputs
    missing = sorted(
        n for n, required in declared.items() if required and n not in names
    )
    unknown = sorted(set(names) - set(declared))
    if missing or unknown:
        raise InvalidInvocation(
            f"inputs of {pipeline.id}: {', '.join(sorted(declared))}; "
            f"missing required {missing or 'none'}, unknown {unknown or 'none'}"
        )


def _destination(
    pipeline: Pipeline, invocation: Invocation, access: InputAccess
) -> Path:
    """Where the output goes: `output_path`, else `<output>.<format extension>` at the root.

    Args:
        pipeline: The pipeline.
        invocation: The run's invocation.
        access: The run's input access, which resolves the path.

    Returns:
        The local path to write.
    """
    output = pipeline.output
    return access.output_path(
        invocation.output_path or f"{output.name}.{output.format.extension}"
    )
