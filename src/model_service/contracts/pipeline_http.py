"""The pipeline runner's HTTP format: the run request and its error codes, used by both ends."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from pydantic import TypeAdapter

from model_service.contracts.invocation import ExecutionContext, Invocation
from model_service.contracts.json_values import JsonObject


@dataclass(frozen=True, slots=True)
class PipelineRunRequest:
    """One run of a resolved pipeline.

    Attributes:
        invocation: Inputs, their access, deadline and output path. Its
            `parameters` are only a record: they are already in `pipeline`.
        pipeline: The document `catalog.pipelines.resolve_run` made at admission.
        execution_context: Attempt identity and protected provider state.
    """

    invocation: Invocation
    pipeline: JsonObject
    execution_context: ExecutionContext = field(default_factory=ExecutionContext)


PIPELINE_RUN_REQUEST: TypeAdapter[PipelineRunRequest] = TypeAdapter(PipelineRunRequest)


class ErrorCode(StrEnum):
    """Error codes the pipeline runner answers with over HTTP."""

    INVALID_INVOCATION = "invalid_run_request"
    MODEL_NOT_READY = "model_not_ready"
