"""A resolved model: what it takes and gives, and the digest of what it computes."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import TYPE_CHECKING, Any

from components import Contract, Value


if TYPE_CHECKING:
    from components import Loader, Runtime, Transform
    from model_service.catalog.models.fields import Batching, Resources, Serving
    from model_service.catalog.models.inputs import Input
    from model_service.catalog.models.outputs import Output


@dataclass(frozen=True)
class Model:
    """One model file, resolved: components built, blocks validated.

    Attributes:
        id: The model ID, the file name; also the Serve application's name.
        loader: The loader that fetches the weights.
        runtime: The runtime.
        pre: Transforms run on each tile before the runtime.
        post: Transforms run on each output after the runtime.
        input: What the model takes.
        takes: The value it takes, resolved from `input`.
        weights_shape: One item's shape the runtime takes: `takes` after `pre`.
        output: What the model returns.
        batching: How requests are batched.
        resources: What a replica reserves.
        serving: Scaling and queue limits.
        declaration: The file after the environment's patch, as the chart
            hands it to the host and a pipeline run records it.
    """

    id: str
    loader: Loader
    runtime: Runtime
    pre: tuple[Transform, ...]
    post: tuple[Transform, ...]
    input: Input
    takes: Value
    weights_shape: tuple[int, ...]
    output: Output
    batching: Batching
    resources: Resources
    serving: Serving
    declaration: dict[str, Any] = field(compare=False, repr=False)

    @property
    def gives(self) -> Value:
        """The value a model step gives in a pipeline.

        The output at the resolution the input's scales to: input mpp times
        input size over output size.
        """
        value = declared(self.id, self.output)
        mpp = self.output.resolution(self.input.mpp, self.input.shape)
        return replace(value, resolution=mpp)

    def link(self, incoming: Value) -> Contract:
        """What the model takes and gives after the value `incoming`.

        A model maps, so it keeps the item count of what it follows: tiles
        one by one, or the one stitched map, table or whole-slide image.

        Args:
            incoming: The value at the end of the chain so far.

        Returns:
            The contract, with `incoming`'s count on both sides.
        """
        return Contract(
            replace(self.takes, count=incoming.count),
            replace(self.gives, count=incoming.count),
        )

    @cached_property
    def digest(self) -> str:
        """A SHA-256 of everything that decides what the model computes.

        It covers the weights (whose options pin the revision), the runtime,
        `pre`, `post`, `input`, `output` and `batching.max_size`, which shapes
        a TensorRT profile. `resources`, `serving` and `batching.wait_s` only
        change how the model is scheduled, so they leave it alone; a replica
        without a GPU may still compute in another precision, which its
        `execution_providers` show. Defaults
        count as written, so spelling one out keeps the digest.

        The pipeline runner compares it with the running model's
        `describe()`, and the runtime cache directory is named after it.

        Returns:
            The hex digest.
        """
        canonical = {
            "loader": self.loader.spelled_out(),
            "runtime": self.runtime.spelled_out(),
            "pre": [t.spelled_out() for t in self.pre],
            "post": [t.spelled_out() for t in self.post],
            "input": self.input.model_dump(mode="json"),
            "output": self.output.model_dump(mode="json"),
            "batching": {"max_size": self.batching.max_size},
        }
        text = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(text.encode()).hexdigest()


def declared(model_id: str, output: Output) -> Value:
    """The value an `output:` block declares for each tile, always float32.

    Args:
        model_id: The model, named as the value's origin.
        output: The block.

    Returns:
        The block's type and shape, float32.
    """
    return Value(
        type=output.type,
        dtype="float32",
        shape=output.shape,
        origin=f"model {model_id}",
    )
