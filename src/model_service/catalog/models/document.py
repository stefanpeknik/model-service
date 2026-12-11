"""Model files: resolving one, alone or in a catalog, and their schema.

A model file names a loader, a runtime and transforms, and says what goes
in and out. It is a chain too: `input:` gives the value `pre:` takes, and
`post:` must end in the value `output:` declares. A model names no other
model: a head is a model whose `input:` happens to be an embedding.

```yaml
loader: {use: mlflow, uri: "mlflow-artifacts:/…/model.onnx"}
runtime: {use: onnx, tensorrt: true, threads: 4}
input: {type: image, shape: [3, 512, 512], mpp: 0.468}
output: {type: scores, shape: [1, 1, 1], range: [0, 1]}
batching: {max_size: 256, wait_s: 0.05}
resources: {gpus: 1, cpus: 4, memory_gib: 12}
```
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import Field, create_model

from components import Transform, slots
from model_service.catalog import chain
from model_service.catalog.context import ResolveContext
from model_service.catalog.errors import CatalogInvalid
from model_service.catalog.models.declaration import Model, declared
from model_service.catalog.models.fields import Fields
from model_service.catalog.schema import usable
from model_service.registry import default_registry


if TYPE_CHECKING:
    from collections.abc import Sequence

    from pydantic import BaseModel

    from components import Value
    from model_service.catalog.models.outputs import Output
    from model_service.registry import Registry


FOLDER = "models"
SUMMARY = "Model files: a loader, a runtime, transforms, and what goes in and out."


def build_model(document: dict[str, Any], ctx: ResolveContext) -> Model | None:
    """Build the components and validate the blocks of one model file.

    Args:
        document: The model file after the environment's patch.
        ctx: Resolves components and collects errors.

    Returns:
        The `Model`, or None if anything failed.
    """
    fields = ctx.fields(Fields, document)
    loader = ctx.component(slots.LOADER, document.get("loader"), ("loader",))
    runtime = ctx.component(slots.RUNTIME, document.get("runtime"), ("runtime",))
    pre = ctx.components(slots.PRE, document.get("pre"), ("pre",))
    post = ctx.components(slots.POST, document.get("post"), ("post",))
    if fields is None or loader is None or runtime is None or ctx.errors:
        return None
    takes = fields.input.value(ctx.document_id)
    weights_take = _chain(ctx, takes, pre, post, fields.output)
    if weights_take is None:
        return None
    shape = weights_take.shape or ()
    weights_shape = tuple(d for d in shape if isinstance(d, int))
    if not shape or len(weights_shape) != len(shape):
        ctx.error(
            ("pre",),
            f"the weights take {weights_take}, which has no fixed shape",
            "A fixed shape after `pre:`, such as [3, 224, 224]",
            "give `input:` or a `pre:` transform a fixed size",
        )
        return None
    return Model(
        id=ctx.document_id,
        loader=loader,
        runtime=runtime,
        pre=tuple(pre),
        post=tuple(post),
        input=fields.input,
        takes=takes,
        weights_shape=weights_shape,
        output=fields.output,
        batching=fields.batching,
        resources=fields.resources,
        serving=fields.serving,
        declaration=document,
    )


def _chain(
    ctx: ResolveContext,
    takes: Value,
    pre: Sequence[Transform],
    post: Sequence[Transform],
    output: Output,
) -> Value | None:
    """Check `pre:` takes the input, and `post:` ends in the declared output.

    The weights' output is not declared, so the first `post:` transform is taken
    to get what it takes.

    Args:
        ctx: Collects errors.
        takes: The value the model takes.
        pre: The transforms before the weights.
        post: The transforms after them.
        output: The `output:` block.

    Returns:
        The value the weights take, after `pre:`, or None if a chain breaks.
    """
    before = chain.follow(ctx, chain.End(takes, "`input:`"), "pre", pre)
    if before is None:
        return None
    weights_take = before.end.value
    if not post:
        return weights_take
    first = post[0].takes.resolve(post[0].options)
    walk = chain.follow(ctx, chain.End(first, "the weights"), "post", post)
    if walk is None:
        return None
    end = walk.end
    want = declared(ctx.document_id, output)
    if want.fits(end.value):
        return weights_take
    ctx.error(
        ("output",),
        f"`output:` declares {want}, but {end.giver} gives {end.value}",
        f"The value the last `post:` transform gives, {end.value}",
        "fix `output:` or the `post:` transforms",
    )
    return None


def model_schema(registry: Registry) -> type[BaseModel]:
    """A model file, with the loaders, runtimes and transforms there are.

    Args:
        registry: The components files may name.

    Returns:
        The file's model, for its JSON Schema.
    """
    pre = list[usable(registry, slots.PRE)]  # type: ignore[misc, valid-type]
    post = list[usable(registry, slots.POST)]  # type: ignore[misc, valid-type]
    return create_model(
        "model",
        __base__=Fields,
        __doc__=SUMMARY,
        loader=(usable(registry, slots.LOADER), _field("loader")),
        runtime=(usable(registry, slots.RUNTIME), _field("runtime")),
        pre=(pre, _field("pre")),
        post=(post, _field("post")),
    )


def _field(name: str) -> Any:
    """A component field of the file schema, with `Fields`' description and default.

    Args:
        name: The field, e.g. `loader`.

    Returns:
        The pydantic field.
    """
    info = Fields.model_fields[name]
    if info.is_required():
        return Field(description=info.description)
    return Field(info.default, description=info.description)


def resolve_model(
    model_id: str,
    document: dict[str, Any],
    registry: Registry | None = None,
) -> Model:
    """Resolve one model document, as the host does from its user_config.

    The document must be the one the catalog resolved (after its environment's
    patch), so the host and the catalog agree on the digest.

    Args:
        model_id: The model ID.
        document: The model document.
        registry: The components it may name; this repo's by default.

    Returns:
        The model.

    Raises:
        CatalogInvalid: With every error, attributed to
            `models/<id>.yaml`.
    """
    ctx = ResolveContext(
        registry or default_registry(),
        lambda _: f"{FOLDER}/{model_id}.yaml",
        model_id,
    )
    model = build_model(document, ctx)
    if ctx.errors or model is None:
        raise CatalogInvalid(ctx.errors)
    return model
