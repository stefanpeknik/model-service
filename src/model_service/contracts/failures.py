"""The errors every process shares, each safe to show to a caller, and their envelope.

`InvalidInvocation` lives in `components`, which raises it for unusable inputs.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated

from pydantic import Field, StrictBool


class FailureCode(StrEnum):
    """Why a run failed."""

    DEADLINE_EXCEEDED = "run_deadline_exceeded"
    INTERNAL_ERROR = "run_internal_error"
    INPUT_UNAVAILABLE = "input_unavailable"
    MODEL_FAILED = "model_failed"
    MODEL_CONTRACT_MISMATCH = "model_contract_mismatch"
    INVALID_MODEL_OUTPUT = "invalid_model_output"


_FINAL_STATUS: dict[str, int] = {
    FailureCode.DEADLINE_EXCEEDED: 504,
    FailureCode.INVALID_MODEL_OUTPUT: 502,
}


def failure_status(code: str, retryable: bool) -> int:
    """The HTTP status a caller-safe run failure is answered with.

    A run failure is the service's, never the request's: a request the run
    can't take is `InvalidInvocation`, answered 422 on its own.

    Args:
        code: The failure's code.
        retryable: Whether a retry may succeed.

    Returns:
        503 for a retryable failure, 504 for the deadline, 502 for a model's
        invalid output, 500 for any other failure that will fail again.
    """
    if retryable:
        return 503
    return _FINAL_STATUS.get(code, 500)


class UnknownModelError(KeyError):
    """No model has the requested id."""


class UnknownPipelineError(KeyError):
    """No deployed pipeline has the requested id."""


class RunFailure(RuntimeError):
    """A caller-safe failure with a stable code and a retry decision."""

    def __init__(self, *, code: str, safe_message: str, retryable: bool) -> None:
        """Record a caller-safe failure.

        Args:
            code: Stable failure code, usually a `FailureCode`.
            safe_message: Message safe to show callers.
            retryable: Whether a retry may succeed.
        """
        super().__init__(safe_message)
        self.code = code
        self.safe_message = safe_message
        self.retryable = retryable


@dataclass(frozen=True, slots=True)
class ErrorDetail:
    """An error a route answers with: the control plane's, the runner's, a model's.

    Attributes:
        code: Machine-readable error code.
        message: Message safe to show callers.
        retryable: Whether the same request may succeed later.
    """

    code: Annotated[str, Field(strict=True, min_length=1)]
    message: Annotated[str, Field(strict=True, min_length=1)]
    retryable: StrictBool


@dataclass(frozen=True, slots=True)
class ErrorResponse:
    """The `{"detail": {code, message, retryable}}` body of every error.

    Attributes:
        detail: The error.
    """

    detail: ErrorDetail
