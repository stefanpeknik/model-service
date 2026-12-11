"""A resolved pipeline: its steps, output, models, inputs and parameters."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match

from model_service.catalog.errors import CatalogInvalid
from model_service.catalog.pipelines.parameters import InvalidParameters


if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from model_service.catalog.chain import Link
    from model_service.catalog.models import Model
    from model_service.catalog.pipelines.output import PipelineOutput
    from model_service.catalog.pipelines.parameters import Parameter
    from model_service.catalog.pipelines.section import PipelineSection
    from model_service.catalog.pipelines.steps import PipelineStep


@dataclass(frozen=True)
class Pipeline:
    """One pipeline file, resolved and checked.

    Attributes:
        id: The pipeline ID, the file name.
        summary: One line saying what it does.
        parameters: What callers may change, by name.
        steps: Component steps and model steps, in order.
        links: One link per step, as the load-time walk met it: the value
            before the step and what it takes and gives there. The runner
            compiles from them without checking the chain again.
        output: The output: its name and the final value, one item.
        inputs: Input name to whether a run must give it: the slide, and the
            union of what the components read.
        declaration: The file after the environment's patch.
        reload: Loads the file again with the parameter values it is given,
            raising `CatalogInvalid` for what fails.
        offers: How each provider offers it, by its key under `providers:`;
            read one with `offer`.
    """

    id: str
    summary: str
    parameters: Mapping[str, Parameter]
    steps: tuple[PipelineStep, ...]
    links: tuple[Link, ...] = field(compare=False, repr=False)
    output: PipelineOutput
    inputs: Mapping[str, bool]
    declaration: dict[str, Any] = field(compare=False, repr=False)
    reload: Callable[[Mapping[str, Any]], Pipeline] = field(compare=False, repr=False)
    offers: Mapping[str, object] = field(default_factory=dict)

    @property
    def models(self) -> dict[str, Model]:
        """The models the model steps call, by ID, in step order."""
        return {m.id: m for s in self.steps for m in s.models()}

    def offer[T](self, section: PipelineSection[T]) -> T | None:
        """How a provider offers the pipeline.

        Args:
            section: The provider's section of `providers:`.

        Returns:
            What the section resolved, or None if the pipeline is not offered there.
        """
        # Only `section.resolve` stores under its key, so the value is its T.
        return cast("T | None", self.offers.get(section.key))

    def parameter_values(self) -> dict[str, Any]:
        """The value each parameter has in this pipeline.

        Returns:
            Parameter name to value: the file's defaults, or what
            `with_parameters` set.
        """
        return {name: p.value for name, p in self.parameters.items()}

    def parameters_schema(self) -> dict[str, Any]:
        """The JSON Schema of the parameters a run may send.

        Returns:
            An object schema with one property per parameter: the schema
            its bound options share, with the file's default.
        """
        return {
            "title": f"{self.id} parameters",
            "type": "object",
            "additionalProperties": False,
            "properties": {
                name: {**p.schema, "default": p.default}
                for name, p in self.parameters.items()
            },
        }

    def with_parameters(self, values: Mapping[str, Any]) -> Pipeline:
        """The pipeline loaded again with a caller's parameter values.

        Each value must first fit its parameter's schema as sent, with no
        conversion (`"0.5"` is not a number), so the recorded value is the one
        that runs. Then the file goes through the whole load: each value is
        bound where its parameter is bound and every check runs on it.

        Args:
            values: Parameter name to value.

        Returns:
            A new pipeline; this one is unchanged.

        Raises:
            InvalidParameters: For a name that is not a parameter, or values
                the load refuses; the message names the parameters sent and
                what the load reported.
        """
        unknown = sorted(set(values) - set(self.parameters))
        if unknown:
            raise InvalidParameters(
                f"unknown parameters of {self.id}: {', '.join(unknown)}; "
                f"parameters: {', '.join(self.parameters) or 'none'}"
            )
        for name, value in values.items():
            error = best_match(
                Draft202012Validator(self.parameters[name].schema).iter_errors(value)
            )
            if error is not None:
                raise InvalidParameters(
                    f"invalid parameters of {self.id}: {name}; {error.message}"
                )
        try:
            return self.reload({**self.parameter_values(), **values})
        except CatalogInvalid as error:
            raise InvalidParameters(
                f"invalid parameters of {self.id}: {', '.join(sorted(values))}; "
                + "; ".join(map(str, error.errors))
            ) from error
