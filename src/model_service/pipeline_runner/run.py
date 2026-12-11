"""The pipeline runner core: one resolved pipeline, run on one set of inputs.

The pipeline compiles into stages with new instances of its components (a run
owns the components it uses) and the stage engine runs the plan. Wrapping
failures and checking inputs happen here, digest checks in the replica before
the run.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from components import InvalidInvocation
from model_service.contracts.failures import FailureCode, RunFailure
from model_service.pipeline_runner.engine import Concurrency, ignore_progress, run_plan
from model_service.pipeline_runner.models import ModelNotReady
from model_service.pipeline_runner.plan import compile_plan


if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from model_service.catalog.pipelines import Pipeline
    from model_service.pipeline_runner.models import ModelHandle


logger = logging.getLogger(__name__)


async def run_pipeline(
    pipeline: Pipeline,
    inputs: Mapping[str, Path],
    output: Path,
    models: Mapping[str, ModelHandle],
    *,
    concurrency: Concurrency = Concurrency(),  # noqa: B008 - frozen dataclass
    report_progress: Callable[[float], None] = ignore_progress,
) -> Path:
    """Run a pipeline and write its output, or nothing.

    Cancelling the calling task stops the run; like any failure, it leaves no
    output and no staging file behind, and the destination as it was.

    Args:
        pipeline: The resolved pipeline, with the run's parameters applied.
        inputs: Input name to local path.
        output: The path to write the pipeline's output to.
        models: Model ID to its handle, for every model step.
        concurrency: Read threads and keys in flight.
        report_progress: Takes the share of the run done, 0 to 1: the stages
            completed plus the current stage's share of its keys, over the
            number of stages; called once per key, so it must be cheap.

    Returns:
        The written path.

    Raises:
        InvalidInvocation: For missing, unknown or unreadable inputs, or an
            output path that replaces an input or cannot be written.
        RunFailure: `model_failed`, `invalid_model_output`, or
            `run_internal_error` for anything else that went wrong: retryable
            for a file that could not be read or written, as storage errors
            are everywhere, else not.
        ModelNotReady: A model's queue was full; the job goes back to the queue.
        ValueError: If a model step has no handle.
    """
    _check_inputs(pipeline, inputs)
    plan = compile_plan(pipeline, models)
    try:
        return await run_plan(
            plan,
            inputs,
            output,
            concurrency=concurrency,
            report_progress=report_progress,
        )
    except (InvalidInvocation, RunFailure, ModelNotReady):
        raise
    except OSError as error:
        logger.exception("pipeline %s failed reading or writing a file", pipeline.id)
        raise RunFailure(
            code=FailureCode.INTERNAL_ERROR,
            safe_message=f"pipeline {pipeline.id!r} could not read or write a file",
            retryable=True,
        ) from error
    except Exception as error:
        logger.exception("pipeline %s failed unexpectedly", pipeline.id)
        raise RunFailure(
            code=FailureCode.INTERNAL_ERROR,
            safe_message=f"pipeline {pipeline.id!r} failed unexpectedly",
            retryable=False,
        ) from error


def _check_inputs(pipeline: Pipeline, inputs: Mapping[str, Path]) -> None:
    """Refuse missing required inputs and inputs the pipeline doesn't read.

    Args:
        pipeline: The pipeline.
        inputs: Local path by input name.

    Raises:
        InvalidInvocation: Naming the missing and unknown inputs.
    """
    declared = pipeline.inputs
    missing = sorted(
        n for n, required in declared.items() if required and n not in inputs
    )
    unknown = sorted(set(inputs) - set(declared))
    if missing or unknown:
        raise InvalidInvocation(
            f"inputs of {pipeline.id}: {', '.join(sorted(declared))}; "
            f"missing required {missing or 'none'}, unknown {unknown or 'none'}"
        )
