"""Answer a run request and map exceptions to the runner's HTTP error envelope.

The format is in contracts/pipeline_http.py; the control plane's is
model_service/http/errors.py.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from components import InvalidInvocation
from model_service.contracts.failures import RunFailure, failure_status
from model_service.contracts.pipeline_http import ErrorCode
from model_service.pipeline_runner.models import ModelNotReady


if TYPE_CHECKING:
    from collections.abc import Awaitable

    from model_service.contracts.result import RunResult


def error(
    status_code: int, code: str, message: str, *, retryable: bool
) -> HTTPException:
    """Build the internal error envelope as an HTTP exception.

    Args:
        status_code: HTTP status to answer with.
        code: Stable error code.
        message: Message safe to show callers.
        retryable: Whether a retry may succeed.

    Returns:
        The exception for FastAPI to answer with.
    """
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message, "retryable": retryable},
    )


async def answer_http(run: Awaitable[RunResult]) -> RunResult:
    """Await a run and translate its exceptions into the safe error envelope.

    Args:
        run: The run of one request.

    Returns:
        The run's result.

    Raises:
        HTTPException: 422 for an invalid invocation, 429 for a model with no
            replica ready (the job goes back to the queue at no cost), and for
            a run failure the status `failure_status` gives: 503 retryable,
            504 deadline, 502 invalid model output, 500 otherwise.
    """
    try:
        return await run
    except InvalidInvocation as exc:
        raise error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            ErrorCode.INVALID_INVOCATION,
            str(exc),
            retryable=False,
        ) from exc
    except ModelNotReady as exc:
        raise error(
            status.HTTP_429_TOO_MANY_REQUESTS,
            ErrorCode.MODEL_NOT_READY,
            str(exc),
            retryable=True,
        ) from exc
    except RunFailure as exc:
        raise error(
            failure_status(exc.code, exc.retryable),
            exc.code,
            exc.safe_message,
            retryable=exc.retryable,
        ) from exc


async def invalid_request(
    _request: Request, _error: RequestValidationError
) -> JSONResponse:
    """Answer a malformed request without echoing it, since it may hold credentials.

    Args:
        _request: The rejected request.
        _error: The validation error.

    Returns:
        A 422 response with the invalid-invocation envelope.
    """
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={
            "detail": {
                "code": ErrorCode.INVALID_INVOCATION,
                "message": "pipeline run request is invalid",
                "retryable": False,
            }
        },
    )
