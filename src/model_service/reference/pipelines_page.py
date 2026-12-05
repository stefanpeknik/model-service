"""`docs/reference/pipelines.md`: every pipeline file of the catalog."""

from __future__ import annotations

from typing import TYPE_CHECKING

from model_service.catalog.errors import render_path
from model_service.catalog.pipelines import FOLDER
from model_service.catalog.pipelines.document import Fields
from model_service.providers.empaia.section import EMPAIA
from model_service.reference.markdown import (
    GENERATED,
    code,
    default,
    facts,
    schema_type,
    table,
)


if TYPE_CHECKING:
    from model_service.catalog import Catalog
    from model_service.catalog.pipelines import Pipeline, PipelineOutput, PipelineStep
    from model_service.providers.empaia.section import ResolvedEmpaiaApp


def pipelines_page(catalog: Catalog) -> str:
    """Render the pipelines reference.

    Args:
        catalog: The base catalog.

    Returns:
        The page.
    """
    parts = [
        GENERATED,
        "# Pipelines",
        "Each file in `catalog/pipelines/` is one slide-in, results-out job. The "
        "file name is its ID: `POST /v1/pipelines/<id>/run` runs it and waits, "
        "`POST /v1/pipelines/<id>/schedule` runs it durably, and "
        "`GET /v1/pipelines` lists the deployed ones with their parameters. To add "
        "one, see [Add a pipeline](../guides/adding-pipelines.md).",
        "## Keys of a pipeline file",
        table(
            ["Key", "Description"],
            [
                [code(name), info.description or ""]
                for name, info in Fields.model_fields.items()
            ],
        ),
    ]
    for pipeline in catalog.pipelines.values():
        parts += _pipeline(pipeline)
    return "\n\n".join(p for p in parts if p) + "\n"


def _pipeline(pipeline: Pipeline) -> list[str]:
    """One pipeline's section.

    Args:
        pipeline: The pipeline.

    Returns:
        The section's Markdown blocks.
    """
    written = pipeline.declaration
    file = f"catalog/{FOLDER}/{pipeline.id}.yaml"
    rows = [
        [
            "Steps",
            ", ".join(
                _step(s, w)
                for s, w in zip(pipeline.steps, written.get("steps") or [], strict=True)
            )
            or "none",
        ],
        ["Inputs", _inputs(pipeline)],
        ["Output", _output(pipeline.output)],
        ["EMPAIA", _empaia(app) if (app := pipeline.offer(EMPAIA)) else "not offered"],
        ["File", code(str(file))],
    ]
    parameters = table(
        ["Parameter", "Type", "Default", "Sets", "Description"],
        [
            [
                code(name),
                schema_type(parameter.schema, {}),
                default(parameter.default, False),
                ", ".join(
                    code(f"{render_path(b.path)}.{b.option}")
                    for b in parameter.bindings
                ),
                parameter.schema.get("description", ""),
            ]
            for name, parameter in pipeline.parameters.items()
        ],
    )
    return [
        f"## `{pipeline.id}`",
        pipeline.summary,
        facts(rows),
        "Parameters:" if parameters else "",
        parameters,
    ]


def _step(step: PipelineStep, written: object) -> str:
    """A step as the pipeline's table lists it.

    Args:
        step: The resolved step.
        written: The step as the file wrote it.

    Returns:
        A link to a model step's model, or the step as written.
    """
    if models := step.models():
        return ", ".join(f"model [`{m.id}`](models.md#{m.id})" for m in models)
    return code(written)


def _inputs(pipeline: Pipeline) -> str:
    """The pipeline's inputs and whether each is required.

    Args:
        pipeline: The resolved pipeline.

    Returns:
        The inputs, comma-separated.
    """
    return ", ".join(
        f"`{name}` ({'required' if required else 'optional'})"
        for name, required in pipeline.inputs.items()
    )


def _output(output: PipelineOutput) -> str:
    """The output with a link to its data format.

    Args:
        output: The output.

    Returns:
        `<name>: <format> (.<extension>)` in Markdown.
    """
    found = output.format
    return f"`{output.name}`: [`{found.name}`](formats.md#{found.name}) (`.{found.extension}`)"


def _empaia(app: ResolvedEmpaiaApp) -> str:
    """The EMPAIA app a pipeline becomes, in one line.

    Args:
        app: The resolved EMPAIA app.

    Returns:
        Its name, modes, published outputs, job parameters and triggers.
    """
    modes = ", ".join(str(m) for m in app.modes)
    outputs = ", ".join(
        f"`{name}` as `{publisher.options.type}`"
        for name, publisher in app.outputs.items()
    )
    text = f"app “{app.name}” ({app.name_short}), modes: {modes}; publishes {outputs}"
    if app.parameters:
        text += f"; job parameters: {', '.join(map(code, app.parameters))}"
    if app.triggers:
        triggers = ", ".join(f"{t.tissue}/{t.stain}" for t in app.triggers)
        text += f"; preprocesses {triggers} slides"
    return text
