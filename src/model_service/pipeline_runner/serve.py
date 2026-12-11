"""The Ray Serve wrapper of the pipeline runner: `runner_app` executes any resolved pipeline.

The composition root binds it with the providers' input access, and the chart
deploys that, `model_service.composition.pipeline_runner:app`, as the
`pipeline-runner` application under `/pipelines` whenever a pipeline is
deployed. Its `user_config` holds only the replica's limits and allowed
shared-storage roots (`ReplicaSettings`); each request carries the resolved
pipeline. The wrapper only adapts Serve to `PipelineReplica`:

- `reconfigure(user_config)` builds a new replica core, with the input
  access built from the same settings;
- `GET /ready`: 200 once configured, so the control plane dispatches only
  to a runner that is up;
- `POST /`: one `PipelineRunRequest`, answered with the result or the error
  envelope of `contracts/pipeline_http.py`.

Models are reached through their Serve applications by ID
(`RayModel`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, status
from fastapi.exceptions import RequestValidationError
from ray import serve

from model_service.contracts.failures import ErrorResponse
from model_service.contracts.pipeline_http import PipelineRunRequest
from model_service.contracts.result import RunResult
from model_service.http.errors import ApiErrorCode, http_error
from model_service.pipeline_runner.http_errors import answer_http, invalid_request
from model_service.pipeline_runner.logs import configure_replica_logging
from model_service.pipeline_runner.replica import PipelineReplica
from model_service.pipeline_runner.settings import ReplicaSettings


if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from model_service.contracts.input_access import InputAccessFactory
    from model_service.contracts.invocation import InputAccessKind

    type InputAccess = Callable[
        [ReplicaSettings], Mapping[InputAccessKind, InputAccessFactory]
    ]


fastapi = FastAPI()
fastapi.add_exception_handler(RequestValidationError, invalid_request)  # type: ignore[arg-type]


@serve.deployment(name="PipelineRunner")
@serve.ingress(fastapi)
class PipelineRunnerDeployment:
    """One pipeline-runner replica, configured by its `user_config`."""

    def __init__(self, access: InputAccess) -> None:
        """Log model-service lines as JSON; the replica waits for config.

        Args:
            access: Builds the providers' input access from the replica's settings.
        """
        self._access = access
        self._replica: PipelineReplica | None = None
        configure_replica_logging()

    def reconfigure(self, user_config: dict[str, Any]) -> None:
        """Build the replica core from new `user_config`.

        Args:
            user_config: `num_threads`, `max_concurrent_tasks`,
                `shared_storage_roots` and `model_wait_seconds`, validated as
                `ReplicaSettings`.
        """
        settings = ReplicaSettings.model_validate(user_config)
        self._replica = PipelineReplica(settings, access=self._access(settings))

    @fastapi.get("/ready")
    async def ready(self) -> dict[str, bool]:
        """Answer once the replica is configured.

        Returns:
            `{"ready": true}`.

        Raises:
            HTTPException: 503 before the first reconfigure.
        """
        self._configured()
        return {"ready": True}

    @fastapi.post(
        "/",
        response_model=RunResult,
        responses={
            code: {"model": ErrorResponse} for code in (422, 429, 500, 502, 503, 504)
        },
    )
    async def run(self, body: PipelineRunRequest) -> RunResult:
        """Run one resolved pipeline over HTTP.

        Args:
            body: The resolved document, the invocation and the attempt.

        Returns:
            Each output's file and media type.

        Raises:
            HTTPException: 503 before the first reconfigure, or the error
                envelope `answer_http` maps the failure to.
        """
        return await answer_http(self._configured().run(body))

    def _configured(self) -> PipelineReplica:
        """The replica core, once `reconfigure` has built it.

        Returns:
            The replica core.

        Raises:
            HTTPException: 503 before the first reconfigure.
        """
        if self._replica is None:
            raise http_error(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                ApiErrorCode.RUNNER_UNAVAILABLE,
                "pipeline runner is not configured yet",
                retryable=True,
            )
        return self._replica


def runner_app(access: InputAccess) -> Any:
    """The pipeline-runner application, bound with the providers' input access.

    Args:
        access: Builds the input access by kind from the replica's settings;
            Serve pickles it, so it is a module-level function.

    Returns:
        The bound Serve application.
    """
    return PipelineRunnerDeployment.bind(access)  # type: ignore[attr-defined]
