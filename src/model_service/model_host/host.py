"""The model host core: one resolved model, ready to infer.

Per request, in order:

1. the value is checked against what the model takes (`input:`, e.g. a uint8
   `(3, 512, 512)` tile);
2. `pre:` transforms run on the value alone, as a batch of one;
3. values are batched (`batching.max_size`, `batching.wait_s`) and the runtime
   runs on the stacked batch;
4. the tile's output is checked against what the first `post:` transform takes,
   and the `post:` transforms run on it alone, as a batch of one, so only reduced
   data leaves the replica;
5. the output is checked against `output:` (shape, dtype, finite, range).

Transforms run one tile at a time, so a tile's result never depends on the batch
it arrived in.
"""

from __future__ import annotations

import logging
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from components import RuntimeContext
from model_service.model_host.batching import Batcher
from model_service.model_host.guards import (
    check_input,
    check_output,
    check_rows,
    check_weights_output,
)
from model_service.model_host.replies import raw_reply


if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from components import Transform
    from model_service.catalog.models import Model
    from model_service.model_host.replies import RawReply

logger = logging.getLogger(__name__)


class ModelHost:
    """Serves one model: batching, guards, the raw reply and `describe()`.

    It needs an asyncio event loop for `infer` and `raw`, but no Serve
    replica, so tests and tools use it directly.

    Attributes:
        model: The model.
    """

    def __init__(self, model: Model, *, cache_root: Path) -> None:
        """Fetch the weights and load the runtime.

        Args:
            model: The resolved model.
            cache_root: Where runtime caches go, under
                `<cache_root>/<id>/<first 12 hex digits of the digest>`.
        """
        self.model = model
        # The runtimes read the weights into memory while loading, so a
        # download is removed once the runtime holds them.
        with tempfile.TemporaryDirectory(prefix="weights-") as download:
            self._run = model.runtime.load(
                model.loader.fetch(Path(download)),
                RuntimeContext(
                    cache_dir=cache_root / model.id / model.digest[:12],
                    shape=model.weights_take.shape,
                    max_batch_size=model.batching.max_size,
                ),
            )
        self._batcher: Batcher[np.ndarray, np.ndarray] = Batcher(
            self._run_batch,
            max_size=model.batching.max_size,
            wait_s=model.batching.wait_s,
        )
        described = self.describe()
        logger.info(
            "model %s built: digest %s, weights %s, execution providers %s",
            model.id,
            described["digest"],
            described["weights_revision"],
            described["execution_providers"] or "not reported",
        )

    async def infer(self, value: np.ndarray) -> np.ndarray:
        """Infer one tile's value, batched with concurrent calls.

        Args:
            value: What the model takes, e.g. uint8 RGB `(3, 512, 512)`.

        Returns:
            Scores in the declared shape, or the embedding `(len(summaries),
            dim)`.

        Raises:
            ModelInputError: For a value that is not what the model takes.
            ModelOutputError: For an output of the weights the first `post:`
                transform does not take, or one that breaks `output:`.
        """
        check_input(self.model, value)
        output = await self._batcher.submit(_apply(self.model.pre, value))
        check_weights_output(self.model, output)
        output = _apply(self.model.post, output)
        check_output(self.model, output)
        return output

    async def raw(self, body: bytes, headers: Mapping[str, str]) -> RawReply:
        """Answer a raw-inference request; see `replies` for the contract.

        Args:
            body: The LZ4-compressed input, e.g. a uint8 tile `(3, 512, 512)`.
            headers: The request headers, `x-input-shape` among them.

        Returns:
            The reply.

        Raises:
            RawRequestError: For a request the route refuses.
        """
        return await raw_reply(self.model, body, headers, self.infer)

    def describe(self) -> dict[str, Any]:
        """What is running, for comparison with the catalog.

        Returns:
            `id`, `digest` (the catalog computes the same one),
            `weights_revision` and `execution_providers` (the ones actually
            in use, so a fallback from TensorRT is visible).
        """
        return {
            "id": self.model.id,
            "digest": self.model.digest,
            "weights_revision": self.model.loader.revision(),
            "execution_providers": self.model.runtime.active_providers(),
        }

    def _run_batch(self, tiles: list[np.ndarray]) -> list[np.ndarray]:
        """Run the runtime on one batch and split it back into tiles.

        Args:
            tiles: The batch's values, after the `pre:` transforms.

        Returns:
            One output per value.
        """
        output = np.asarray(self._run(np.stack(tiles, axis=0)))
        check_rows(self.model, output, len(tiles))
        return list(output)


def _apply(transforms: Sequence[Transform], value: np.ndarray) -> np.ndarray:
    """Run transforms on one value as a batch of one.

    Args:
        transforms: The transforms, in order.
        value: The value.

    Returns:
        The value after the transforms.
    """
    for transform in transforms:
        value = transform(value[None])[0]
    return value
