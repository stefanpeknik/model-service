"""`docs/reference/components.md`: every registered component, by kind."""

from __future__ import annotations

import inspect
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

from components import KINDS
from model_service.providers.empaia.section import EMPAIA
from model_service.reference.markdown import (
    GENERATED,
    code,
    docstring,
    facts,
    flow,
    options_table,
    table,
)


if TYPE_CHECKING:
    from components import Component, Slot
    from model_service.catalog import Catalog
    from model_service.catalog.pipelines import Pipeline
    from model_service.registry import Registry


SRC = Path(__file__).resolve().parents[2]


def components_page(registry: Registry, catalog: Catalog) -> str:
    """Render the components reference.

    Args:
        registry: The components.
        catalog: The base catalog, to list where each component is used.

    Returns:
        The page.
    """
    used = _used_in(catalog)
    parts = [
        GENERATED,
        "# Components",
        "A catalog file names a component with `{use: <name>, …options}`; "
        "EMPAIA converters and publishers are picked by `type:` instead. A "
        "component's kind decides where it may be named, and its folder under "
        "`src/components/` says the same. To write one, see "
        "[Write a component](../guides/writing-components.md).",
        table(
            ["Kind", "Usable in", "Folder"],
            [
                [
                    f"[{kind.kind}](#{_plural(kind.kind)})",
                    _slots(kind.kind_slots()),
                    code(f"src/components/{kind.folder}/"),
                ]
                for kind in KINDS
            ],
        ),
    ]
    for kind in KINDS:
        members = [c for c in registry if c.kind == kind.kind]
        parts += [f"## {_plural(kind.kind).capitalize()}", docstring(kind)]
        if not members:
            parts.append("None yet.")
        parts += [_component(c, used[(c.kind, c.name)]) for c in members]
    return "\n\n".join(p for p in parts if p) + "\n"


def _component(component: type[Component], used: list[str]) -> str:
    """One component's section.

    Args:
        component: The component class.
        used: Links to the catalog files that name it.

    Returns:
        The section in Markdown.
    """
    built = component.from_options(component.example_options)
    rows = [
        ["Usable in", _slots(component.slots)],
        ["Example", code(flow(component.example()))],
        *built.facts(),
        ["Used in", ", ".join(used) or "no catalog file yet"],
        ["Code", _source_path(component)],
    ]
    options = options_table(component.Options)
    return "\n\n".join(
        p
        for p in (
            f"### `{component.name}` ({component.noun()})",
            docstring(component),
            facts(rows),
            options,
        )
        if p
    )


def _slots(slots: tuple[Slot[Any], ...]) -> str:
    """Where a component may be named.

    Args:
        slots: Its kind's slots.

    Returns:
        Each slot's document kind and key, comma-separated.
    """
    return ", ".join(dict.fromkeys(f"{slot.document} `{slot.key}:`" for slot in slots))


def _plural(kind: str) -> str:
    """A kind's name in the plural, for headings.

    Args:
        kind: E.g. `loader`.

    Returns:
        E.g. `loaders`.
    """
    return f"{kind}s"


def _source_path(component: type[Component]) -> str:
    """The path of the file that defines a component.

    Args:
        component: The component class.

    Returns:
        The repository path as inline code.
    """
    path = Path(inspect.getfile(component)).resolve().relative_to(SRC.parent)
    return code(str(path))


def _used_in(catalog: Catalog) -> dict[tuple[str, str], list[str]]:
    """Links to the catalog files naming each component, by (kind, name).

    Args:
        catalog: The repository's catalog.

    Returns:
        Each component's links, in file order, without repeats.
    """
    named: list[tuple[str, list[Component]]] = [
        (
            f"[`{model.id}`](models.md#{model.id})",
            [model.loader, model.runtime, *model.pre, *model.post],
        )
        for model in catalog.models.values()
    ]
    named += [
        (f"[`{pipeline.id}`](pipelines.md#{pipeline.id})", _components_of(pipeline))
        for pipeline in catalog.pipelines.values()
    ]
    used: dict[tuple[str, str], list[str]] = defaultdict(list)
    for link, components in named:
        for component in components:
            key = (component.kind, component.name)
            if link not in used[key]:
                used[key].append(link)
    return used


def _components_of(pipeline: Pipeline) -> list[Component]:
    """Every component a pipeline names.

    Args:
        pipeline: The pipeline.

    Returns:
        Its steps' components, model steps left out, and the EMPAIA app's.
    """
    steps = [c for s in pipeline.steps for c in s.components()]
    offered: list[Component] = []
    if (app := pipeline.offer(EMPAIA)) is not None:
        offered = [*app.inputs.values(), *app.outputs.values()]
    return [*steps, *offered]
