"""A compiled plan: the stages of one run, each ended by a gather.

A pipeline is one chain through which a value flows: maps, splits and gathers
in a list. `compile_plan` cuts the list into stages at the gathers. A stage
starts from one item (the slide, or what the gather before it made) and maps
it. Then it either ends, or fans out: a split makes many items, the stage
streams them through more maps, and a gather ends it by making one again. A
stage has at most one split, because a split takes one item and the value
after it is many. The last stage has no fan when a model maps the whole slide
to one item; a gather that ends the list is not followed by an empty stage. The
final value is one item, which the engine writes in its value type's format.

The load-time walk (`chain.follow`) already checked every link and recorded
the value before it, so compiling only sorts the links by kind. It is the one
place that asks which kind a link is. A plan holds component instances, which
keep state while they run, so a plan is built for one run.

The maps of a stage are mappers, each turning a batch of items into one. A
transform step runs in the read pool; a model step awaits its handle. Both
take items and give items, so a stage applies them in order without asking
which is which. A model's replica sees bare arrays: the mapper puts back the
placements. The gather of a stage learns the last model before it, the
producer, from the plan when it opens.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from components import Gather, InvalidInvocation, Items, ItemTransform, Producer, Split
from model_service.catalog.pipelines import ModelStep
from model_service.pipeline_runner.models import model_call
from model_service.pipeline_runner.threads import in_thread


if TYPE_CHECKING:
    from collections.abc import Mapping
    from concurrent.futures import Executor

    from components import RunContext, Value
    from model_service.catalog.models import Model
    from model_service.catalog.pipelines import Pipeline
    from model_service.catalog.pipelines.output import PipelineOutput
    from model_service.pipeline_runner.models import ModelHandle


class Mapper(ABC):
    """One map of a stage.

    Attributes:
        label: The name timings and logs use.
        batch_size: Items the step wants in flight at once to run at full speed.
    """

    label: str
    batch_size: int = 1

    @abstractmethod
    async def apply(self, items: Items, run: RunContext, pool: Executor) -> Items:
        """Map some items.

        Args:
            items: The items, with their placements.
            run: The run's artifacts.
            pool: The read pool, for what blocks.

        Returns:
            One item per item taken, with the same keys.
        """


class TransformMapper(Mapper):
    """A transform step, run in the read pool."""

    def __init__(self, transform: ItemTransform) -> None:
        """Hold the transform.

        Args:
            transform: The transform.
        """
        self._transform = transform
        self.label = transform.name

    async def apply(self, items: Items, run: RunContext, pool: Executor) -> Items:
        """Run the transform's `transform` in the pool.

        Args:
            items: The items.
            run: The run's artifacts.
            pool: The read pool.

        Returns:
            What the transform gives.
        """
        return await in_thread(pool, self._transform.transform, items, run)


class ModelMapper(Mapper):
    """A model step: each item is its own call to the model's handle.

    The items it gives keep their keys, placements and band. The replica never
    sees the band; the mapper puts it back.
    """

    def __init__(self, model: Model, handle: ModelHandle) -> None:
        """Bind the model to its handle.

        Args:
            model: The model.
            handle: Its handle.
        """
        self._call = model_call(model, handle)
        self._takes = model.input.shape
        self.label = f"model {model.id}"
        # Fewer items in flight than a model's batch leaves every batch
        # waiting out `wait_s` half empty.
        self.batch_size = model.batching.max_size

    async def apply(self, items: Items, run: RunContext, pool: Executor) -> Items:
        """Call the model on each item's value.

        Args:
            items: The items; their values are what the model takes.
            run: Unused.
            pool: Unused.

        Returns:
            The outputs, float32, with the items' placements.

        Raises:
            InvalidInvocation: If the values are not the shape the model
                takes, e.g. a slide's level of another size.
        """
        given = items.values.shape[1:]
        if given != self._takes:
            raise InvalidInvocation(
                f"{self.label} takes {list(self._takes)}, got {list(given)}"
            )
        values = await self._call(items.values)
        outputs = items.with_values(values)
        # A map at another resolution than its image (e.g. a whole-level score
        # grid) covers the same pixels with fewer cells.
        if items.values.ndim == values.ndim == 4 and values.shape[-1] != given[-1]:
            factor = values.shape[-1] / given[-1]
            placements = tuple(
                replace(p, scale=p.scale * factor) for p in outputs.placements
            )
            outputs = replace(outputs, placements=placements)
        return outputs


@dataclass(frozen=True)
class Fan:
    """Where a stage splits its item and gathers the pieces.

    Attributes:
        split: The split.
        after_split: Maps of each piece the split cut.
        gather: The gather that ends the stage.
        collects: The value it collects, with every size the chain knows.
        producer: The last model among the maps of each piece, which the
            gather is told even when no piece is made.
    """

    split: Split
    after_split: tuple[Mapper, ...]
    gather: Gather
    collects: Value
    producer: Producer | None

    @property
    def batch_size(self) -> int:
        """The largest batch any model after the split wants in flight."""
        return max((m.batch_size for m in self.after_split), default=1)


@dataclass(frozen=True)
class Stage:
    """One stage: maps on the starting item, then a fan out and in, or the end.

    Attributes:
        before_split: Maps of the one starting item.
        fan: The split, its pieces' maps and the gather; None for the last
            stage when it maps one item throughout.
    """

    before_split: tuple[Mapper, ...] = ()
    fan: Fan | None = None


@dataclass(frozen=True)
class Plan:
    """What the engine runs.

    Attributes:
        name: What logs call the run.
        stages: The stages in order; at least one. Each but the last ends in a
            gather; the last does too when a gather ends the chain.
        output: The pipeline's output: the final value, one item, is written
            in its format.
    """

    name: str
    stages: tuple[Stage, ...]
    output: PipelineOutput


def compile_plan(pipeline: Pipeline, handles: Mapping[str, ModelHandle]) -> Plan:
    """Cut a pipeline into stages, with a new instance of each component.

    Args:
        pipeline: The pipeline, loaded and checked.
        handles: Each model's handle by ID; one handle serves every step of
            that model.

    Returns:
        The plan, to run once.

    Raises:
        ValueError: If a model step has no handle.
    """
    missing = sorted(set(pipeline.models) - set(handles))
    if missing:
        raise ValueError(f"no handle for the models {missing}")
    stages: list[Stage] = []
    before: list[Mapper] = []
    after: list[Mapper] = []
    cut: Split | None = None
    for step, link in zip(pipeline.steps, pipeline.links, strict=True):
        mapper: Mapper
        match step:
            case ModelStep(model=model):
                mapper = ModelMapper(model, handles[model.id])
            case Split():
                cut = step.fresh()
                continue
            case Gather() if cut is not None:
                fan = Fan(cut, tuple(after), step.fresh(), link.incoming, link.producer)
                stages.append(Stage(tuple(before), fan))
                before, after, cut = [], [], None
                continue
            case ItemTransform():
                mapper = TransformMapper(step.fresh())
            case _:
                raise TypeError(f"{step.label} cannot sit in a chain here")
        (before if cut is None else after).append(mapper)
    if before:
        stages.append(Stage(tuple(before)))
    return Plan(pipeline.id, tuple(stages), pipeline.output)
