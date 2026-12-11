"""Input converter: turns one EMPAIA input type into a typed run input."""

from __future__ import annotations

from abc import abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

from components._kinds.component import Component
from components._kinds.slot import Slot


if TYPE_CHECKING:
    from pathlib import Path

    from components._kinds.empaia import EmpaiaJobGateway


@dataclass(frozen=True)
class EmpaiaInput:
    """One input of an EMPAIA app, as a converter sees it.

    Attributes:
        name: The EAD io key, the pipeline's input name.
        slide: The io key of the app's `wsi` input, which other entries
            reference; every app has one.
    """

    name: str
    slide: str


class InputConverter(Component):
    """Converts one EMPAIA input type (`wsi`, `rectangle`, ...) into a run input.

    The pipeline's `providers.empaia` declares each input's type, and that type
    picks the converter, so nothing is guessed from the data. A converter
    contributes the input's EAD io entry and materialises it for a run as a
    file in the attempt's workspace.

    Attributes:
        ead_type: The EAD input type it converts.
    """

    kind: ClassVar[str] = "converter"
    folder: ClassVar[str] = "providers/empaia/converters"
    ead_type: ClassVar[str]

    @classmethod
    def example(cls) -> dict[str, Any]:
        """The converter as `providers.empaia` names it, by its input's `type:`.

        Returns:
            The `inputs:` block of one input.
        """
        return {"inputs": {"<name>": {"type": cls.ead_type, **cls.example_options}}}

    def facts(self) -> list[tuple[str, str]]:
        """The EAD input type.

        Returns:
            Label and Markdown value.
        """
        return [("EAD input type", f"`{self.ead_type}`")]

    @abstractmethod
    def io_fragment(self, item: EmpaiaInput) -> dict[str, Any]:
        """The EAD `io` entry of the input.

        Args:
            item: The input.

        Returns:
            The entry, e.g. `{"type": "wsi"}`.
        """

    @abstractmethod
    async def materialize(
        self, gateway: EmpaiaJobGateway, item: EmpaiaInput, directory: Path
    ) -> Path:
        """Fetch the job's input through the gateway's input reads into a file.

        Args:
            gateway: The job's gateway.
            item: The input.
            directory: An empty directory of its own for the file.

        Returns:
            The file in `directory`.

        Raises:
            EmpaiaGatewayError: With a safe message, if the input cannot be read.
        """


EMPAIA_INPUTS: Slot[InputConverter] = Slot(
    "EMPAIA provider settings", "inputs", InputConverter
)
InputConverter.slots = (EMPAIA_INPUTS,)
