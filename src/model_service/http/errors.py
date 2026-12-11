"""The `{"detail": {code, message, retryable}}` error envelope of every control plane route and of the raw-inference route."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from fastapi import HTTPException

from model_service.contracts.failures import ErrorResponse


class ApiErrorCode(StrEnum):
    """Error codes the control plane answers with."""

    INVALID_REQUEST = "invalid_request"
    UNKNOWN_MODEL = "unknown_model"
    UNKNOWN_PIPELINE = "unknown_pipeline"
    SCHEDULE_CONFLICT = "schedule_conflict"
    SCHEDULING_UNAVAILABLE = "scheduling_unavailable"
    UNKNOWN_EXECUTION = "unknown_execution"
    RUNNER_BACKPRESSURE = "pipeline_runner_backpressure"
    RUNNER_UNAVAILABLE = "pipeline_runner_unavailable"
    UNAUTHENTICATED = "unauthenticated"
    FORBIDDEN = "forbidden"


ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorResponse} for code in (404, 409, 422, 429, 503)
}
# A synchronous run also answers a final run failure (`failure_status`).
RUN_ERRORS: dict[int | str, dict[str, Any]] = {
    **ERRORS,
    **{code: {"model": ErrorResponse} for code in (500, 502, 504)},
}


def http_error(
    status_code: int,
    code: str,
    message: str,
    *,
    retryable: bool = False,
    headers: dict[str, str] | None = None,
) -> HTTPException:
    """Build an HTTP error with the control plane's `{code, message, retryable}` detail.

    Args:
        status_code: The HTTP status.
        code: The API error code.
        message: A message safe to show the caller.
        retryable: Whether the caller may retry the same request.
        headers: Extra response headers.

    Returns:
        The exception to raise.
    """
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message, "retryable": retryable},
        headers=headers,
    )
