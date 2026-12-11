"""JSON Schemas of catalog files, built from the component classes.

`model_schema` and `pipeline_schema` give a pydantic model of their
file in which every component slot is a union of the components usable there, each
a `{use: <name>, …options}` object. Editors read the generated schemas for
autocompletion and inline errors; the catalog loader stays the authority, so
a file the schema accepts can still fail a load-time check.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, Literal, Union, cast

from pydantic import BaseModel, ConfigDict, Field, create_model


if TYPE_CHECKING:
    from collections.abc import Callable

    from components import Component, Slot
    from model_service.registry import Registry


SCALARS = frozenset({"boolean", "integer", "number", "string"})


class ParameterRef(BaseModel):
    """An option bound to a pipeline parameter: `{parameter: <name>}`."""

    model_config = ConfigDict(extra="forbid", title="parameter binding")

    parameter: str = Field(description="A parameter declared under `parameters:`.")


def with_use(component: type[Component]) -> type[BaseModel]:
    """A component's options plus the `use:` key that names it.

    Args:
        component: A component class.

    Returns:
        A model titled `<name> (<kind>)`, which forbids unknown keys as the
        component's `Options` do.
    """
    namespace = {
        "__module__": component.__module__,
        "__doc__": first_paragraph(component.__doc__),
        "__annotations__": {"use": Literal[component.name]},
        "model_config": ConfigDict(title=f"{component.name} ({component.kind})"),
        "use": Field(description=f"The {component.kind} `{component.name}`."),
    }
    name = f"{component.kind}_{component.name}"
    return cast("type[BaseModel]", type(name, (component.Options,), namespace))


def with_bindings(model: type[BaseModel]) -> type[BaseModel]:
    """A component's schema model whose scalar options also take `{parameter: <name>}`.

    Args:
        model: What `with_use` gave.

    Returns:
        A subclass in which each scalar option other than `use` is that
        option's type or a `ParameterRef`; the other options are unchanged.
    """
    schema = model.model_json_schema()
    defs = schema.get("$defs", {})
    fields: dict[str, Any] = {}
    for name, info in model.model_fields.items():
        if name == "use" or not _scalar(schema["properties"][name], defs):
            continue
        spec: dict[str, Any] = {"description": info.description}
        if not info.is_required():
            spec["default"] = info.default
        kind = (
            Annotated[info.annotation, *info.metadata]
            if info.metadata
            else info.annotation
        )
        fields[name] = (Union[kind, ParameterRef], Field(**spec))  # noqa: UP007
    return create_model(
        model.__name__,
        __base__=model,
        __module__=model.__module__,
        __doc__=model.__doc__,
        **fields,
    )


def usable(
    registry: Registry,
    slot: Slot[Any],
    shape: Callable[[type[Component]], type[BaseModel]] = with_use,
) -> Any:
    """The type of one `{use: …}` value in a slot: any component usable there.

    Args:
        registry: The components.
        slot: The slot.
        shape: Gives the schema model of one component.

    Returns:
        A type for a pydantic field: one model, a union told apart by `use`,
        or `Any` when no component fits the slot yet.
    """
    models = [shape(c) for c in registry.usable_in(slot)]
    if not models:
        return Any
    if len(models) == 1:
        (model,) = models
        return model
    return Annotated[Union[tuple(models)], Field(discriminator="use")]  # noqa: UP007


def _scalar(prop: dict[str, Any], defs: dict[str, Any]) -> bool:
    """Whether a JSON Schema property is one plain value, or that or null.

    Args:
        prop: The property's schema.
        defs: The schema's `$defs`, for references.

    Returns:
        True for a boolean, number, string or enumeration, optionally nullable.
    """
    if "$ref" in prop:
        return _scalar(defs[prop["$ref"].rsplit("/", 1)[-1]], defs)
    if "anyOf" in prop:
        return all(
            _scalar(branch, defs) or branch.get("type") == "null"
            for branch in prop["anyOf"]
        )
    return prop.get("type") in SCALARS or "enum" in prop or "const" in prop


def file_schema(model: type[BaseModel]) -> dict[str, Any]:
    """The JSON Schema of a whole catalog file.

    Args:
        model: The file's model.

    Returns:
        A draft 2020-12 schema.
    """
    schema = _without_attributes(model.model_json_schema())
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", **schema}


def patch_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """The schema of an environment patch: the file's, with nothing required.

    A patch holds only what differs, so no key is required and a component's
    options may change without repeating its `use:`; unions become `anyOf`
    because, without `use:`, more than one component may fit.

    Args:
        schema: A file schema.

    Returns:
        The patch schema.
    """

    def relax(node: Any) -> Any:
        """Drop `required` and discriminators, turning `oneOf` into `anyOf`.

        Args:
            node: A part of the schema.

        Returns:
            The relaxed part.
        """
        if isinstance(node, dict):
            relaxed = {
                ("anyOf" if k == "oneOf" else k): relax(v)
                for k, v in node.items()
                if k not in {"required", "discriminator"}
            }
            return relaxed
        if isinstance(node, list):
            return [relax(v) for v in node]
        return node

    patch: dict[str, Any] = relax(schema)
    patch["title"] = f"{schema['title']} (environment patch)"
    return patch


def _without_attributes(node: Any) -> Any:
    """Drop the `Attributes:` section models' docstrings bring into descriptions.

    Args:
        node: A part of a schema.

    Returns:
        The part, descriptions trimmed.
    """
    if isinstance(node, dict):
        return {
            k: v.split("\n\nAttributes:", 1)[0]
            if k == "description" and isinstance(v, str)
            else _without_attributes(v)
            for k, v in node.items()
        }
    if isinstance(node, list):
        return [_without_attributes(v) for v in node]
    return node


def first_paragraph(doc: str | None) -> str:
    """The first paragraph of a docstring, on one line.

    Args:
        doc: A docstring.

    Returns:
        Its first paragraph with line breaks joined; empty for no docstring.
    """
    return " ".join((doc or "").strip().split("\n\n", 1)[0].split())
