"""`docs/reference/formats.md`: every data format, from its module docstring."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

from components import Gather, slots
from components.value_types import VALUE_TYPES
from model_service.reference.markdown import GENERATED, code, docstring, facts


if TYPE_CHECKING:
    from model_service.registry import Registry


def formats_page(registry: Registry) -> str:
    """Render the data-formats reference.

    Args:
        registry: The components, to list who writes and reads each format.

    Returns:
        The page.
    """
    parts = [
        GENERATED,
        "# Data formats",
        "A data format is a named, versioned file shape that a value type is "
        "written in. A pipeline writes its final value in one, publishers read one, "
        "and callers open them with the value type's module under "
        "`src/components/value_types/` or the RationAI SDK's `rationai.formats`. "
        "A stored output carries its media type; a reader refuses a version it "
        "doesn't know. `regions` goes the other way: callers send it as an input.",
    ]
    typed = [(t.format, t) for t in VALUE_TYPES.values() if t.format is not None]
    for found, kind in sorted(typed, key=lambda pair: pair[0].name):
        makers = [
            f"[`{c.name}`](components.md#{c.name}-{c.kind})"
            for c in registry
            if issubclass(c, Gather) and c.gives.type == kind.name
        ]
        readers = [
            f"[`{c.name}`](components.md#{c.name}-{c.kind}) as "
            + ", ".join(map(code, sorted(c.emits)))
            for c in registry.usable_in(slots.EMPAIA_OUTPUTS)
            if c.reads_type == kind.name
        ]
        path = kind.module.replace(".", "/")
        rows = [
            ["Media type", code(found.media_type)],
            ["File suffix", code(f".{found.extension}")],
            ["Value type", code(kind.name)],
            *(
                [["Made by", ", ".join(makers) or "no gather yet"]]
                if kind.writer
                else []
            ),
            ["Published to EMPAIA by", "; ".join(readers) or "no publisher yet"],
            ["Code", code(f"src/{path}.py")],
        ]
        parts += [
            f"## `{found.name}`",
            facts(rows),
            docstring(importlib.import_module(kind.module)),
        ]
    return "\n\n".join(parts) + "\n"
