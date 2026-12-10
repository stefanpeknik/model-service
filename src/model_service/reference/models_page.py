"""`docs/reference/models.md`: every model file of the catalog."""

from __future__ import annotations

from typing import TYPE_CHECKING

from model_service.catalog.models import FOLDER
from model_service.catalog.models.fields import Fields
from model_service.reference.markdown import GENERATED, code, facts, table


if TYPE_CHECKING:
    from model_service.catalog import Catalog


def models_page(catalog: Catalog) -> str:
    """Render the models reference.

    Args:
        catalog: The base catalog.

    Returns:
        The page.
    """
    callers: dict[str, list[str]] = {}
    for pipeline in catalog.pipelines.values():
        for model_id in pipeline.models:
            callers.setdefault(model_id, []).append(
                f"[`{pipeline.id}`](pipelines.md#{pipeline.id})"
            )
    parts = [
        GENERATED,
        "# Models",
        "Each file in `catalog/models/` is one trained model behind the "
        "generic host. The file name is the model ID and its raw route, "
        "`POST /<id>/` on Ray Serve; `GET /v1/models/<id>` on the control plane returns "
        "its declaration and digest. To add one, see "
        "[Add a model](../guides/adding-models.md); the components named below "
        "are in [Components](components.md).",
        "## Keys of a model file",
        table(
            ["Key", "Description"],
            [
                [code(name), info.description or ""]
                for name, info in Fields.model_fields.items()
            ],
        ),
    ]
    for model_id, model in catalog.models.items():
        written = model.declaration
        file = f"catalog/{FOLDER}/{model_id}.yaml"
        rows = [
            ["Weights", code(written["loader"])],
            ["Runtime", code(written["runtime"])],
            ["Pre", ", ".join(map(code, written.get("pre") or [])) or "none"],
            ["Post", ", ".join(map(code, written.get("post") or [])) or "none"],
            ["Input", code(written["input"])],
            ["Takes", code(str(model.takes))],
            ["Gives", code(str(model.gives))],
            ["Output", model.output.describe()],
            [
                "Batching",
                f"up to {model.batching.max_size} tiles, waiting "
                f"{model.batching.wait_s} s to fill",
            ],
            ["Resources", code(written["resources"])],
            ["Called by", ", ".join(callers.get(model_id, [])) or "no pipeline"],
            ["File", code(str(file))],
        ]
        parts += [f"## `{model_id}`", facts(rows)]
    return "\n\n".join(parts) + "\n"
