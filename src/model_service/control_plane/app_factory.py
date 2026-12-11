"""Build the control plane.

create_app assembles the FastAPI app from its routes; build_control_plane wires
the catalog, scheduler, the providers' contributions and dispatch into it. The
composition root (model_service/composition/control_plane.py) picks the
providers.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import httpx
from asgi_correlation_id import CorrelationIdMiddleware
from fastapi import FastAPI, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from model_service.catalog.pipelines import resolve_run
from model_service.contracts.scheduling import (
    SHARED_STORAGE_PROVIDER,
    SchedulingUnavailableError,
)
from model_service.control_plane.catalog_mount import CatalogState, CatalogStatus
from model_service.control_plane.health import (
    DeploymentHealth,
    DeploymentState,
    DeploymentStatus,
)
from model_service.control_plane.http.handlers import install_error_handlers
from model_service.control_plane.routes.v1 import executions, models, pipelines
from model_service.control_plane.scheduler.dispatch import HTTPPipelineDispatch
from model_service.control_plane.scheduler.execution_scheduler import ExecutionScheduler
from model_service.control_plane.scheduler.internal_state import RetryPolicy
from model_service.control_plane.scheduler.settings import SchedulerSettings
from model_service.control_plane.scheduler.store.protected_context import (
    ProtectedContextCipher,
)
from model_service.control_plane.scheduler.store.repository import ExecutionRepository
from model_service.control_plane.scheduler.targets import CapacityKind
from model_service.control_plane.synchronous_runs import SynchronousPipelineService
from model_service.http.auth import Access
from model_service.http.errors import ApiErrorCode, http_error


if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Sequence

    from starlette.types import Lifespan

    from model_service.catalog import Catalog
    from model_service.catalog.pipelines import ResolvedPipeline
    from model_service.contracts.json_values import JsonObject
    from model_service.contracts.scheduling import Scheduler
    from model_service.control_plane.catalog_mount import MountedCatalog
    from model_service.control_plane.scheduler.protocols import PipelineResolver
    from model_service.control_plane.scheduler.store.storage import ExecutionStorage
    from model_service.control_plane.scheduler.targets import (
        CapacityKey,
        CapacityLimits,
    )
    from model_service.http.contribution import (
        ControlPlaneContribution,
        RouteFactory,
    )


def pipeline_resolver(catalog: Callable[[], Catalog]) -> PipelineResolver:
    """Make the scheduler's resolver of a deployed pipeline with a run's parameters.

    Args:
        catalog: Gives the catalog in use; it may reload between admissions.

    Returns:
        A function giving the resolved pipeline, raising `UnknownPipelineError`
        or `InvalidInvocation`.
    """

    def resolve(pipeline_id: str, parameters: JsonObject | None) -> ResolvedPipeline:
        """Resolve a pipeline of the current catalog.

        Args:
            pipeline_id: The pipeline.
            parameters: Parameter values; None keeps the defaults.

        Returns:
            The pipeline and its document.
        """
        return resolve_run(catalog(), pipeline_id, parameters)

    return resolve


def capacity_limits(catalog: Callable[[], Catalog], default: int) -> CapacityLimits:
    """Make the scheduler's slots per capacity key.

    A model's `serving.max_concurrent_runs` sets its slots; a model
    without it, one no longer deployed and a model-free pipeline get the
    default.

    Args:
        catalog: Gives the catalog in use; it may reload between claims.
        default: Slots where the catalog sets none (`PER_MODEL_LIMIT`).

    Returns:
        The limits.
    """

    def limit(key: CapacityKey) -> int:
        """Slots of one capacity key in the current catalog.

        Args:
            key: A model or a model-free pipeline.

        Returns:
            How many attempts may hold a slot at once.
        """
        if key.kind is CapacityKind.MODEL:
            model = catalog().models.get(key.id)
            if model is not None and model.serving.max_concurrent_runs:
                return model.serving.max_concurrent_runs
        return default

    return limit


def create_app(
    scheduler: Scheduler,
    *,
    catalog: Callable[[], Catalog],
    pipeline_runner: SynchronousPipelineService | None = None,
    lifespan: Lifespan[FastAPI] | None = None,
    deployment_health: DeploymentHealth | None = None,
    catalog_status: Callable[[], CatalogStatus] | None = None,
    catalog_watcher_stopped: Callable[[], bool] | None = None,
    access: Access | None = None,
    provider_routes: Sequence[RouteFactory] = (),
) -> FastAPI:
    """Build the FastAPI app with health checks, public routes and provider routes.

    Args:
        scheduler: Admits, reads and cancels durable executions.
        catalog: Gives the catalog in use: models under `/v1/models`,
            pipelines under `/v1/pipelines`.
        pipeline_runner: Runs pipelines synchronously; None makes
            `/v1/pipelines/{id}/run` answer 503.
        lifespan: Startup and shutdown context for the app.
        deployment_health: Checks Ray Serve routes; None reports `not_configured`.
        catalog_status: Whether the mounted catalog is the one in use; None
            for a catalog that never reloads, always `loaded`.
        catalog_watcher_stopped: Whether the catalog watcher has stopped; liveness
            fails once it stopped. None for a catalog that never reloads.
        access: Guards the public API; the default lets everyone in. Providers
            guard their own routes.
        provider_routes: Router factories contributed by providers.

    Returns:
        The assembled application.
    """
    access = access or Access()
    app = FastAPI(title="model-service", lifespan=lifespan)
    # Reads `X-Request-ID` or makes one, returns it, and names it in log lines.
    # Any caller's ID is kept: it only labels the request.
    app.add_middleware(CorrelationIdMiddleware, validator=None)
    install_error_handlers(app)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(
        _request: Request, error: RequestValidationError
    ) -> JSONResponse:
        """Answer a request that fails validation without echoing its body.

        Args:
            _request: The rejected request.
            error: The validation error.

        Returns:
            A 422 response with the `invalid_request` error envelope.
        """
        # Do not echo the body: it may contain provider credentials.
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={
                "detail": {
                    "code": ApiErrorCode.INVALID_REQUEST,
                    "message": _invalid_body_message(error),
                    "retryable": False,
                }
            },
        )

    @app.get("/healthz")
    async def health() -> JSONResponse:
        """Report liveness: unhealthy once the scheduler's worker or the catalog watcher stopped.

        Returns:
            200 while both run, 503 after one stopped.
        """
        # Liveness: a control plane whose worker stopped would hold jobs forever.
        if not scheduler.alive:
            return JSONResponse({"status": "worker stopped"}, status_code=503)
        # One whose watcher stopped would never pick up a catalog change.
        if catalog_watcher_stopped is not None and catalog_watcher_stopped():
            return JSONResponse({"status": "catalog watcher stopped"}, status_code=503)
        return JSONResponse({"status": "ok"})

    @app.get("/readyz")
    async def readiness() -> dict[str, str]:
        """Report readiness: whether the execution repository answers.

        Returns:
            `{"status": "ok"}` when ready.

        Raises:
            HTTPException: 503 `scheduling_unavailable` when the repository does
                not answer.
        """
        try:
            await scheduler.check_ready()
        except SchedulingUnavailableError as error:
            raise http_error(
                503,
                ApiErrorCode.SCHEDULING_UNAVAILABLE,
                "execution repository is temporarily unavailable",
                retryable=True,
            ) from error
        return {"status": "ok"}

    @app.get("/healthz/deployments")
    async def deployment_status(response: Response) -> DeploymentStatus:
        """Report whether Ray Serve exposes every model and runner route.

        Args:
            response: The response, set to 503 when routes are missing or Ray
                Serve is unreachable.

        Returns:
            The deployment state and any missing routes.
        """
        if deployment_health is None:
            return DeploymentStatus(DeploymentState.NOT_CONFIGURED)
        result = await deployment_health.check()
        if result.status is not DeploymentState.READY:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return result

    @app.get("/healthz/catalog")
    async def catalog_health(response: Response) -> CatalogStatus:
        """Report whether the mounted catalog loaded, or why the control plane kept an older one.

        Args:
            response: The response, set to 503 after a failed reload.

        Returns:
            The catalog's state and the reload error, if any.
        """
        result = (
            catalog_status() if catalog_status else CatalogStatus(CatalogState.LOADED)
        )
        if result.status is not CatalogState.LOADED:
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return result

    app.include_router(models.create_router(catalog, access))
    app.include_router(
        pipelines.create_router(
            catalog, pipeline_runner, scheduler, access, SHARED_STORAGE_PROVIDER
        )
    )
    for routes in provider_routes:
        app.include_router(routes(scheduler))
    app.include_router(executions.create_router(scheduler, access))
    return app


def build_control_plane(
    settings: SchedulerSettings,
    *,
    storage: ExecutionStorage,
    client: httpx.AsyncClient,
    mounted: MountedCatalog,
    contributions: Sequence[ControlPlaneContribution],
) -> FastAPI:
    """Wire the control plane: catalog, repository, providers, scheduler and HTTP routes.

    The storage is initialized, provider background tasks start and the
    scheduler runs only inside the app lifespan, which also closes the client
    and the storage.

    Args:
        settings: Process settings.
        storage: Where executions live.
        client: The HTTP client to Ray Serve: pipeline runs and route health.
        mounted: The catalog in use, reloaded while the app serves.
        contributions: What each provider adds; the shared-storage provider's
            adapter serves the public pipeline routes.

    Returns:
        The FastAPI application served by Uvicorn.

    Raises:
        ValueError: If no contribution is the shared-storage provider's, or the
            provider context key is not a valid base64 key.
    """
    adapters = {c.adapter.name: c.adapter for c in contributions}
    if SHARED_STORAGE_PROVIDER not in adapters:
        raise ValueError(
            f"the public pipeline routes need the {SHARED_STORAGE_PROVIDER!r} provider's adapter"
        )

    def catalog() -> Catalog:
        """The catalog in use; a reload swaps it."""
        return mounted.resolved

    resolve_pipeline = pipeline_resolver(catalog)
    cipher = ProtectedContextCipher.from_base64(settings.provider_context_key)
    repository = ExecutionRepository(
        storage,
        cipher=cipher,
        capacity_limits=capacity_limits(catalog, settings.per_model_limit),
        processing_policy=RetryPolicy(
            max_attempts=settings.processing_attempts,
            initial_backoff=settings.initial_backoff,
            maximum_backoff=settings.maximum_backoff,
        ),
        finish_policy=RetryPolicy(
            max_attempts=settings.provider_finish_attempts,
            initial_backoff=settings.initial_backoff,
            maximum_backoff=settings.maximum_backoff,
        ),
    )
    dispatch = HTTPPipelineDispatch(
        client,
        origin=settings.ray_serve_origin,
        ready_timeout=settings.runner_ready_seconds,
    )
    scheduler = ExecutionScheduler(
        repository=repository,
        dispatch=dispatch,
        providers=adapters,
        resolve_pipeline=resolve_pipeline,
        default_timeout=settings.default_deadline,
        maximum_timeout=settings.maximum_deadline,
        lease_duration=settings.lease_duration,
        poll_interval=settings.poll_interval,
        max_concurrent=settings.max_concurrent_executions,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        """Run the scheduler and provider background work for the app's lifetime.

        Initializes the repository first, and on shutdown cancels background
        work and closes the HTTP client and the repository.

        Args:
            _app: The FastAPI app.

        Yields:
            Control while the app serves requests.
        """
        background: list[asyncio.Task[None]] = []
        try:
            await repository.initialize()
            background = [
                asyncio.create_task(c.background())
                for c in contributions
                if c.background is not None
            ]
            background.append(
                asyncio.create_task(mounted.watch(settings.catalog_reload_seconds))
            )
            async with scheduler.running():
                yield
        finally:
            for task in background:
                task.cancel()
            await asyncio.gather(*background, return_exceptions=True)
            await client.aclose()
            await repository.aclose()

    return create_app(
        scheduler,
        catalog=catalog,
        pipeline_runner=SynchronousPipelineService(resolve_pipeline, dispatch),
        lifespan=lifespan,
        provider_routes=[c.routes for c in contributions if c.routes is not None],
        deployment_health=DeploymentHealth(
            client,
            origin=settings.ray_serve_origin,
            routes=lambda: (
                [f"/{model_id}" for model_id in catalog().models]
                + (["/pipelines"] if catalog().pipelines else [])
            ),
        ),
        catalog_status=mounted.status,
        catalog_watcher_stopped=lambda: mounted.watcher_stopped,
    )


def _invalid_body_message(error: RequestValidationError) -> str:
    """Name the failing fields and why, without the values sent.

    Args:
        error: The validation error.

    Returns:
        The message, e.g. `request is invalid: deadline_at: ...`; a field
        outside the body is named with where it is, e.g. `header
        idempotency-key: ...`.
    """
    # Pydantic's `msg` describes the rule; the rejected value is only in `input`.
    problems = [f"{_where(item['loc'])}: {item['msg']}" for item in error.errors()[:5]]
    if not problems:
        return "request is invalid"
    return f"request is invalid: {'; '.join(problems)}"


def _where(loc: tuple[int | str, ...]) -> str:
    """Name a failing field of a request.

    Args:
        loc: Where FastAPI found it: `body`, `header`, `query` or `path`, then
            the field's path.

    Returns:
        The dotted path of a body field, or `body`; another field with its
        place before it.
    """
    place, *path = (str(part) for part in loc)
    name = ".".join(path)
    if place == "body":
        return name or "body"
    return f"{place} {name}"
