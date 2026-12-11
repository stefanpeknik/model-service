"""A pipeline's `steps:`: each entry is a component reference or a model reference.

```yaml
steps:
  - {use: tiles, stride_fraction: 0.5}   # a component reference
  - {model: prostate-classifier-1}       # a model reference
```

An entry's key says which: `use` or `model`. Each form is parsed by its own
pydantic model, and each parsed reference resolves itself into a step, so the
loader asks nothing about which kind it holds. An entry with neither key, or
both, gets an error naming both forms.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field

from components import slots
from model_service.catalog.pipelines.steps import ModelStep


if TYPE_CHECKING:
    from model_service.catalog.context import ResolveContext
    from model_service.catalog.errors import YamlPath
    from model_service.catalog.pipelines.steps import PipelineStep


FORMS = (
    "A component `{use: <name>, <option>: <value>, …}` or a model `{model: <model id>}`"
)


class ComponentRef(BaseModel):
    """A component step: `use` names the component, the other keys are its options."""

    model_config = ConfigDict(extra="allow", title="component step")
    owner: ClassVar[str] = "a component step"

    use: str = Field(description="A transform, split or gather of `components/`.")

    def resolve(self, ctx: ResolveContext, path: YamlPath) -> PipelineStep | None:
        """Build the component, binding options to parameters.

        Args:
            ctx: Resolves components and collects errors.
            path: Where the entry is in the file.

        Returns:
            The step, or None after an error.
        """
        value = {"use": self.use, **(self.model_extra or {})}
        component = ctx.component(slots.STEPS, value, path)
        return component


class ModelRef(BaseModel):
    """A model step: calls a model on every item."""

    model_config = ConfigDict(extra="forbid", title="model step")
    owner: ClassVar[str] = "a model step"

    model: str = Field(description="A model ID, the name of a file in `models/`.")

    def resolve(self, ctx: ResolveContext, path: YamlPath) -> PipelineStep | None:
        """Follow the reference to the model.

        Args:
            ctx: Resolves models and collects errors.
            path: Where the entry is in the file.

        Returns:
            The step, or None after an error.
        """
        found = ctx.model(self.model, (*path, "model"))
        return None if found is None else ModelStep(found)


REFERENCES: dict[str, type[ComponentRef | ModelRef]] = {
    "use": ComponentRef,
    "model": ModelRef,
}


def steps(ctx: ResolveContext, value: object) -> list[PipelineStep] | None:
    """Resolve `steps:`.

    Args:
        ctx: Collects errors and resolves references.
        value: The `steps:` value.

    Returns:
        The steps in order, or None if any failed.
    """
    if value is None:
        return []
    if not isinstance(value, list):
        ctx.not_a_list(slots.STEPS, ("steps",))
        return None
    found = [_step(ctx, item, ("steps", i)) for i, item in enumerate(value)]
    return None if None in found else [s for s in found if s is not None]


def _step(ctx: ResolveContext, item: object, path: YamlPath) -> PipelineStep | None:
    """Parse one entry by its key and resolve it.

    Args:
        ctx: Collects errors and resolves references.
        item: The entry as the file wrote it.
        path: Where it is in the file.

    Returns:
        The step, or None after an error.
    """
    keys = [key for key in REFERENCES if isinstance(item, dict) and key in item]
    if len(keys) != 1:
        _malformed(ctx, item, path)
        return None
    (key,) = keys
    form = REFERENCES[key]
    reference = ctx.fields(form, item, path, form.owner)
    return None if reference is None else reference.resolve(ctx, path)


def _malformed(ctx: ResolveContext, item: object, path: YamlPath) -> None:
    """Report an entry that is neither form, or both.

    Args:
        ctx: Collects errors.
        item: The entry.
        path: Where it is in the file.
    """
    shown: Any = sorted(item, key=str) if isinstance(item, dict) else item
    what = (
        "has both `use:` and `model:`"
        if isinstance(item, dict) and set(REFERENCES) <= set(item)
        else f"is neither a component nor a model step: {shown}"
    )
    ctx.error(
        path,
        f"the step {what}",
        FORMS,
        "start the entry with `use: <component>` or with `model: <model id>`",
    )
