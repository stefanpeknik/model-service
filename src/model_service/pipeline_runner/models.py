"""Model steps at run time: a model's handle per tile's value, with failure codes.

`RayModel` is the handle on the cluster: the model's Serve
application, called through `infer` and `describe`.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Protocol, cast

import numpy as np

from model_service.contracts.failures import FailureCode, RunFailure
from model_service.model_host.guards import (
    ModelInputError,
    ModelOutputError,
    check_output,
)


if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

    from model_service.catalog.models import Model

logger = logging.getLogger(__name__)

ATTEMPTS = 3
"""Calls per tile before a failing model fails the run."""


class ModelNotReady(RuntimeError):
    """A model can't take the run now; the job goes back to the queue at no cost.

    Before any work, no replica answered in time; during the run, the model's
    queue was full (Ray Serve's backpressure).
    """

    def __init__(self, model_id: str, reason: str = "has no replica ready yet") -> None:
        """Name the model and why it can't take the run.

        Args:
            model_id: The model.
            reason: Why, after the model's name.
        """
        super().__init__(f"model {model_id!r} {reason}")
        self.model_id = model_id


class ModelHandle(Protocol):
    """A model as the runner calls it: the host's `infer(value)`."""

    async def infer(self, value: np.ndarray) -> np.ndarray:
        """Infer one tile's value.

        Args:
            value: What the model takes, e.g. a uint8 `(3, tile_size,
                tile_size)` tile.

        Returns:
            The tile's scores or embedding.
        """
        ...


class DescribedModel(ModelHandle, Protocol):
    """A model's handle that also says what it runs: the host's `describe()`."""

    async def describe(self) -> dict[str, Any]:
        """Report what the replica runs.

        Returns:
            At least `digest` (the declaration digest), `weights_revision` and
            `execution_providers`, which the run's result records.
        """
        ...


class RayModel:
    """A model's Ray Serve application handle, as the runner calls it."""

    def __init__(self, model_id: str) -> None:
        """Look up the application named after the model.

        Args:
            model_id: The model ID, also its application's name.
        """
        from ray import serve

        self._model_id = model_id
        self._handle = serve.get_app_handle(model_id)

    async def infer(self, value: np.ndarray) -> np.ndarray:
        """Infer one tile's value on the model.

        Args:
            value: What the model takes.

        Returns:
            The tile's output.

        Raises:
            ModelNotReady: The model's queue is full.
        """
        with self._busy_is_not_ready():
            return cast("np.ndarray", await self._handle.infer.remote(value))

    async def describe(self) -> dict[str, Any]:
        """Ask the model what it runs.

        Returns:
            Its `describe()` reply.

        Raises:
            ModelNotReady: The model's queue is full.
        """
        with self._busy_is_not_ready():
            return cast("dict[str, Any]", await self._handle.describe.remote())

    @contextmanager
    def _busy_is_not_ready(self) -> Iterator[None]:
        """Turn Ray Serve's backpressure into `ModelNotReady`."""
        from ray.serve.exceptions import BackPressureError

        try:
            yield
        except BackPressureError as error:
            raise ModelNotReady(self._model_id, "is at capacity") from error


def model_call(
    model: Model, handle: ModelHandle
) -> Callable[[np.ndarray], Awaitable[np.ndarray]]:
    """Turn a model and its handle into a function of values.

    Each tile is its own call, so the model batches tiles across runs. A
    failed call is retried, up to `ATTEMPTS` calls in all. Every output has
    the declared shape, so what collects them fits together.

    Args:
        model: The model a step calls.
        handle: The model's handle.

    Returns:
        A function from a batch of one value the model takes to the value it
        gives: its output, float32, in the declared shape.

    Raises:
        RunFailure: From the returned function: `model_failed` (retryable)
            when every attempt at a call fails; not retryable, `invalid_model_output`
            when an output breaks the model's `output:` declaration and
            `run_internal_error` when the model refuses the value.
        ModelNotReady: From the returned function, when the model's queue is full.
    """

    def invalid() -> RunFailure:
        """The failure of an output that breaks the model's declaration.

        Returns:
            `invalid_model_output`, not retryable.
        """
        return RunFailure(
            code=FailureCode.INVALID_MODEL_OUTPUT,
            safe_message=f"model {model.id!r} returned an invalid output",
            retryable=False,
        )

    async def request(value: np.ndarray) -> np.ndarray:
        """Call the handle, retrying a failed call.

        Args:
            value: What the model takes.

        Returns:
            The handle's output.

        Raises:
            ModelInputError: At once, since a retry would break it again.
            ModelOutputError: At once, likewise.
            ModelNotReady: At once; the job goes back to the queue.
            Exception: The last attempt's failure.
        """
        for attempt in range(1, ATTEMPTS):
            try:
                return await handle.infer(value)
            except (ModelInputError, ModelOutputError, ModelNotReady):
                raise
            except Exception:
                logger.warning(
                    "model %s call failed, retrying (attempt %d of %d)",
                    model.id,
                    attempt,
                    ATTEMPTS,
                    exc_info=True,
                )
        return await handle.infer(value)

    async def infer(value: np.ndarray) -> np.ndarray:
        """Infer one tile's value and check the output against the declaration.

        Args:
            value: What the model takes.

        Returns:
            The checked output.

        Raises:
            RunFailure: `model_failed` (retryable) when every attempt fails,
                `invalid_model_output` when the output breaks the declaration,
                `run_internal_error` when the model refuses the value.
        """
        try:
            output = await request(value)
        except ModelOutputError as error:
            raise invalid() from error
        except ModelInputError as error:
            # The catalog checked the chain, so the runner built a wrong value.
            raise RunFailure(
                code=FailureCode.INTERNAL_ERROR,
                safe_message=f"model {model.id!r} refused the value it was given",
                retryable=False,
            ) from error
        except ModelNotReady:
            raise
        except Exception as error:
            raise RunFailure(
                code=FailureCode.MODEL_FAILED,
                safe_message=f"model {model.id!r} request failed",
                retryable=True,
            ) from error
        output = np.asarray(output)
        try:
            check_output(model, output)
        except ModelOutputError as error:
            raise invalid() from error
        return output

    async def call(values: np.ndarray) -> np.ndarray:
        """Infer one tile's value; the runner maps one key at a time.

        Args:
            values: The value the model takes, as a batch of one.

        Returns:
            The model's output, float32, as a batch of one.
        """
        (value,) = values
        return (await infer(value))[np.newaxis]

    return call
