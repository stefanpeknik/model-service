"""Publisher: carries a stored output into EMPAIA via prepare, then commit."""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

from pydantic import Field

from components._kinds.component import Component
from components._kinds.options import Options
from components._kinds.slot import Slot


if TYPE_CHECKING:
    from pathlib import Path

    from components._kinds.empaia import EmpaiaJobGateway
    from components._kinds.problems import Problem
    from components._kinds.values import Value


type Commit = Callable[[], Awaitable[None]]
"""A prepared publication: everything is checked, only the write remains."""


class PublisherOptions(Options):
    """Options every publisher has.

    Attributes:
        type: The EAD output type, from the pipeline's `providers.empaia`.
    """

    type: str = Field(
        description="The EAD output type to publish as, e.g. `continuous_pixelmap`."
    )


@dataclass(frozen=True)
class EmpaiaOutput:
    """One output of an EMPAIA app, as a publisher sees it.

    Attributes:
        name: The EAD io key, the pipeline output's name.
        slide: The io key of the app's `wsi` input, which the output
            references; every app has one.
    """

    name: str
    slide: str


class Publisher(Component):
    """Publishes a stored output of one data format as an EMPAIA output type.

    The pipeline's `providers.empaia` names the EAD type of each output; the
    publisher that reads the value type the output writes and emits that type
    is picked.

    Attributes:
        reads_type: The name of the value type of the output it publishes; the
            output's file is in that type's data format.
        emits: The EAD types it can publish as.
    """

    kind: ClassVar[str] = "publisher"
    folder: ClassVar[str] = "providers/empaia/publishers"
    Options: ClassVar[type[Options]] = PublisherOptions
    reads_type: ClassVar[str]
    emits: ClassVar[frozenset[str]]
    options: PublisherOptions

    @classmethod
    def example(cls) -> dict[str, Any]:
        """The publisher as `providers.empaia` names it, under `outputs:`.

        Returns:
            The `outputs:` block of one output.
        """
        return {"outputs": {"<output>": cls.example_options}}

    def facts(self) -> list[tuple[str, str]]:
        """The value type it reads and the EAD types it can emit.

        Returns:
            Label and Markdown value.
        """
        emits = ", ".join(f"`{kind}`" for kind in sorted(self.emits))
        return [
            ("Reads", f"value type `{self.reads_type}`"),
            ("EAD output types", emits),
        ]

    @abstractmethod
    def io_fragment(self, item: EmpaiaOutput) -> dict[str, Any]:
        """The EAD `io` entry of the output.

        Args:
            item: The output.

        Returns:
            The entry, e.g. `{"type": "continuous_pixelmap", ...}`.
        """

    def check(self, value: Value) -> Problem | None:
        """Check, at load, that what the output writes fits the EAD type.

        Args:
            value: The value the output writes, every size the catalog knows.

        Returns:
            What doesn't fit, or None.
        """
        return None

    @abstractmethod
    async def prepare(
        self,
        gateway: EmpaiaJobGateway,
        item: EmpaiaOutput,
        artifact: Path,
        media_type: str,
    ) -> Commit:
        """Read and check everything, and write nothing.

        Args:
            gateway: The job's gateway; read now, written on commit.
            item: The output.
            artifact: The stored output.
            media_type: Its stored media type.

        Returns:
            The commit that writes it.

        Raises:
            EmpaiaGatewayError: With a safe message, if it cannot be published.
        """


EMPAIA_OUTPUTS: Slot[Publisher] = Slot("EMPAIA provider settings", "outputs", Publisher)
Publisher.slots = (EMPAIA_OUTPUTS,)
