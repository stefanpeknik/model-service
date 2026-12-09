"""The `timm` runtime: a PyTorch model built by timm from a Hub-style folder."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any, Literal

import numpy as np
from pydantic import Field

from components import Options, Runtime


if TYPE_CHECKING:
    from pathlib import Path

    from components import BatchFunction, RuntimeContext


# Constructor options name classes; files name them by these keys.
MLP_LAYERS = {"swiglu_packed": ("timm.layers.mlp", "SwiGLUPacked")}
ACT_LAYERS = {"silu": ("torch.nn", "SiLU")}


class TimmOptions(Options):
    """Options of the `timm` runtime.

    Attributes:
        num_classes: Passed to the constructor, if given.
        mlp_layer: The MLP block class, by name, if given.
        act_layer: The activation class, by name, if given.
        autocast: Mixed precision for the forward pass.
    """

    num_classes: int | None = Field(
        None,
        ge=0,
        description=(
            "Classifier outputs, passed to timm's constructor; 0 removes the head, "
            "so the model returns its features. Left out, the folder's config decides."
        ),
        strict=True,
    )
    mlp_layer: Literal["swiglu_packed"] | None = Field(
        None,
        description=(
            "The MLP block, passed to timm's constructor: `swiglu_packed` "
            "(timm's SwiGLUPacked, as Virchow2 needs). Left out, timm's default."
        ),
    )
    act_layer: Literal["silu"] | None = Field(
        None,
        description=(
            "The activation, passed to timm's constructor: `silu` (torch's SiLU). "
            "Left out, timm's default."
        ),
    )
    autocast: Literal["fp16", "none"] = Field(
        "none",
        description=(
            "`fp16` runs the forward pass under autocast: float16 on a GPU, "
            "bfloat16 on CPU, which has no float16 autocast. `none` runs float32."
        ),
    )


class Timm(Runtime):
    """Runs a timm model on PyTorch, on the GPU when there is one.

    `runtime: {use: timm, num_classes: 0, mlp_layer: swiglu_packed, act_layer:
    silu, autocast: fp16}` with `resize`, `center_crop` and `normalize` as
    `pre:` transforms reproduces Virchow2. The weights are a folder laid out like a
    Hugging Face repository (`config.json` and the weights file), as the
    `huggingface` loader fetches it; timm reads the architecture and its
    arguments from `config.json`.

    The runtime takes the float batch the `pre:` transforms produce, as the model
    file declares them; it applies no transform of its own. The output is the
    model's, as float32.
    """

    name = "timm"
    Options = TimmOptions
    options: TimmOptions

    def load(self, path: Path, context: RuntimeContext) -> BatchFunction:
        """Build the model from the folder and load its weights.

        Args:
            path: The Hub-style folder.
            context: Unused; timm needs no cache.

        Returns:
            A function from a batch of tiles to the model's output.
        """
        import timm
        import torch

        self._device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        model = timm.create_model(
            f"local-dir:{path}", pretrained=True, **self._constructor_options()
        )
        model = model.to(self._device).eval()
        device = self._device
        # PyTorch's CPU autocast has no float16.
        dtype = torch.float16 if device.type == "cuda" else torch.bfloat16
        autocast = self.options.autocast == "fp16"

        def run(batch: np.ndarray) -> np.ndarray:
            """Run the model on a batch.

            Args:
                batch: The model's input, as the `pre:` transforms left it.

            Returns:
                The model's output, float32.
            """
            tensors = torch.from_numpy(np.ascontiguousarray(batch)).to(device)
            with (
                torch.inference_mode(),
                torch.autocast(device.type, dtype=dtype, enabled=autocast),
            ):
                output = model(tensors)
            return output.float().cpu().numpy()

        return run

    def active_providers(self) -> list[str]:
        """The device the model runs on, so a missing GPU shows.

        Returns:
            `["cuda"]` or `["cpu"]`.
        """
        return [self._device.type]

    def _constructor_options(self) -> dict[str, Any]:
        """The options for timm's constructor, names resolved to classes."""
        options: dict[str, Any] = {}
        if self.options.num_classes is not None:
            options["num_classes"] = self.options.num_classes
        for key, names, choice in (
            ("mlp_layer", MLP_LAYERS, self.options.mlp_layer),
            ("act_layer", ACT_LAYERS, self.options.act_layer),
        ):
            if choice is not None:
                module, attribute = names[choice]
                options[key] = getattr(importlib.import_module(module), attribute)
        return options
