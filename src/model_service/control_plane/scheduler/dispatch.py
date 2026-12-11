"""Send a pipeline run to the runner over HTTP, and sort out how the send ended.

Each run first asks the runner `GET /pipelines/ready`; a runner that isn't up
in time (its CPU worker still starting, Ray down) is a confirmed rejection, as
is a 429. Transport failures and malformed responses after the run was sent
leave the outcome unknown, because the pipeline may have run.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import httpx
from pydantic import TypeAdapter, ValidationError

from model_service.contracts.failures import ErrorResponse, FailureCode
from model_service.contracts.pipeline_http import PIPELINE_RUN_REQUEST
from model_service.contracts.result import RESULT
from model_service.control_plane.scheduler.protocols import (
    ConfirmedRejectionError,
    RemoteFailureError,
    UnknownOutcomeError,
)


if TYPE_CHECKING:
    from model_service.contracts.pipeline_http import PipelineRunRequest
    from model_service.contracts.result import RunResult


_ERROR_RESPONSE = TypeAdapter(ErrorResponse)


class HTTPPipelineDispatch:
    """Sends pipeline runs to the pipeline runner over Ray Serve's HTTP proxy."""

    def __init__(
        self, client: httpx.AsyncClient, *, origin: str, ready_timeout: float = 60
    ) -> None:
        """Dispatch pipeline runs to a Ray Serve origin.

        Args:
            client: HTTP client used for the requests.
            origin: Base URL of the Ray Serve HTTP proxy; a trailing slash is dropped.
            ready_timeout: Seconds to wait for the runner to answer as ready.
        """
        self._client = client
        self._origin = origin.rstrip("/")
        self._ready_timeout = ready_timeout

    async def run_pipeline(self, request: PipelineRunRequest) -> RunResult:
        """Post one resolved pipeline to the pipeline runner and classify the outcome.

        Args:
            request: The resolved document, the invocation and the attempt.

        Returns:
            The runner's result from a 200 response.

        Raises:
            ConfirmedRejectionError: The runner wasn't ready in time, answered
                429, or Ray Serve answered a non-JSON 503, so the work never
                started.
            UnknownOutcomeError: The transport failed or the response was
                malformed, so the pipeline may have run.
            RemoteFailureError: The runner returned a well-formed error envelope.
        """
        await self._await_ready(request.invocation.deadline_at)
        return await self._post(
            "/pipelines/",
            PIPELINE_RUN_REQUEST.dump_python(request, mode="json"),
            request.invocation.deadline_at,
        )

    async def _await_ready(self, deadline_at: datetime) -> None:
        """Wait until the runner answers as ready, or reject the run.

        The request also makes Ray start a runner replica when none runs.

        Args:
            deadline_at: When the run must finish; the wait never outlasts it.

        Raises:
            ConfirmedRejectionError: The runner didn't answer 200 in time.
        """
        remaining = (deadline_at - datetime.now(UTC)).total_seconds()
        timeout = max(min(self._ready_timeout, remaining), 0.001)
        try:
            response = await self._client.get(
                f"{self._origin}/pipelines/ready", timeout=timeout
            )
        except httpx.TransportError as error:
            raise ConfirmedRejectionError(
                reason=f"pipeline runner not ready: {error!r}"
            ) from error
        if response.status_code != 200:
            raise ConfirmedRejectionError(
                reason=f"pipeline runner not ready: HTTP {response.status_code}"
            )

    async def _post(
        self, path: str, payload: object, deadline_at: datetime
    ) -> RunResult:
        """Post a run request with the time left as timeout, and classify the answer.

        Args:
            path: The runner route, e.g. `/pipelines/`.
            payload: The JSON run request.
            deadline_at: When the run must finish.

        Returns:
            The runner's result.

        Raises:
            ConfirmedRejectionError: The runner or Ray Serve refused it for capacity.
            RemoteFailureError: The runner answered a caller-safe failure.
            UnknownOutcomeError: The call failed in a way that leaves the outcome unknown.
        """
        timeout = max((deadline_at - datetime.now(UTC)).total_seconds(), 0.001)
        try:
            response = await self._client.post(
                f"{self._origin}{path}", json=payload, timeout=timeout
            )
        except httpx.TimeoutException as error:
            # The timeout is the deadline, so past it the run ran out of time.
            if datetime.now(UTC) >= deadline_at:
                raise RemoteFailureError(
                    code=FailureCode.DEADLINE_EXCEEDED,
                    safe_message="pipeline deadline was exceeded",
                    retryable=False,
                ) from error
            raise UnknownOutcomeError("pipeline dispatch timed out") from error
        except httpx.TransportError as error:
            raise UnknownOutcomeError("pipeline dispatch transport failed") from error
        if response.status_code == 429:
            raise ConfirmedRejectionError(
                _retry_after(response.headers.get("retry-after")),
                reason=_rejection_reason(response),
            )
        try:
            body = response.json()
        except ValueError as error:
            # Ray Serve's own 503 (replica queue full, none running): the runner
            # answers JSON, so the request never reached it.
            if response.status_code == 503:
                raise ConfirmedRejectionError(
                    _retry_after(response.headers.get("retry-after"))
                ) from error
            raise UnknownOutcomeError("runner returned an invalid response") from error
        if response.status_code == 200:
            try:
                return RESULT.validate_python(body)
            except ValidationError as error:
                raise UnknownOutcomeError(
                    "runner returned an invalid result"
                ) from error
        try:
            detail = _ERROR_RESPONSE.validate_python(body).detail
        except ValidationError as error:
            raise UnknownOutcomeError(
                f"runner returned HTTP {response.status_code}"
            ) from error
        raise RemoteFailureError(
            code=detail.code, safe_message=detail.message, retryable=detail.retryable
        )


def _rejection_reason(response: httpx.Response) -> str:
    """The runner's message for a 429, e.g. which model has no replica.

    Args:
        response: The 429 response.

    Returns:
        The envelope's message, or a generic reason when the body has none
        (Ray Serve's own backpressure).
    """
    try:
        return _ERROR_RESPONSE.validate_python(response.json()).detail.message
    except (ValueError, ValidationError):
        return "runner rejected the request before starting it"


def _retry_after(value: str | None) -> timedelta | None:
    """Parse a `Retry-After` header given in seconds.

    Args:
        value: Header value, or None when absent.

    Returns:
        The delay, or None when the header is absent, negative or not an integer
        (HTTP dates are not supported).
    """
    try:
        seconds = int(value) if value is not None else -1
    except ValueError:
        return None
    return timedelta(seconds=seconds) if seconds >= 0 else None
