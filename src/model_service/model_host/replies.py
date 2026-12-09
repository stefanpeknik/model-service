"""The raw-inference route: one input straight to a model, one output back.

One contract for every model:

- request: one LZ4 frame of the input's bytes in the declared `input.dtype`
  and `input.shape`, C order (an image is channels first, `(3, height,
  width)`), with that shape in `x-input-shape`, e.g. `3,512,512`. A missing
  or unreadable header is a 400; a header that differs from the declared
  shape, or a body that is not a whole frame of exactly that many bytes, is
  a 422, both `invalid_request` in the control plane's error envelope.
  Decompression stops past the declared size;
- reply: `application/octet-stream`, one LZ4 frame of the output's float32
  bytes, C order, with its shape in `x-output-shape`, e.g. `1,1,1`.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar

import lz4.frame
import numpy as np


if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping

    from model_service.catalog.models import Model

    type Infer = Callable[[np.ndarray], Awaitable[np.ndarray]]

INPUT_SHAPE = "x-input-shape"
OUTPUT_SHAPE = "x-output-shape"


class RawRequestError(ValueError):
    """A raw request the route refuses.

    Attributes:
        status: The HTTP status to answer with.
    """

    def __init__(self, status: int, message: str) -> None:
        """Hold the status and a message safe to show the caller.

        Args:
            status: 400 for a malformed request, 422 for one the model
                does not take.
            message: What is wrong, naming nothing the caller sent.
        """
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class RawReply:
    """An HTTP reply of the raw-inference route.

    Attributes:
        content: The LZ4 frame of the output's float32 bytes.
        headers: `x-output-shape`.
        media_type: Always `application/octet-stream`.
    """

    content: bytes
    headers: dict[str, str]
    media_type: ClassVar[str] = "application/octet-stream"


async def raw_reply(
    model: Model, body: bytes, headers: Mapping[str, str], infer: Infer
) -> RawReply:
    """Answer one raw-inference request.

    Args:
        model: The model.
        body: The LZ4-compressed input.
        headers: The request headers, lowercase names.
        infer: Infers one value (e.g. a CHW tile), `post:` included; its
            output is float32.

    Returns:
        The reply.

    Raises:
        RawRequestError: For a missing or wrong `x-input-shape`, or a body
            that is not a whole LZ4 frame of the declared input.
    """
    _check_shape(model, headers.get(INPUT_SHAPE))
    data = await asyncio.to_thread(_decompress, model, body)
    value = np.frombuffer(data, dtype=model.input.dtype).reshape(model.input.shape)
    output = await infer(value)
    return RawReply(
        lz4.frame.compress(np.ascontiguousarray(output).tobytes()),
        {OUTPUT_SHAPE: ",".join(map(str, output.shape))},
    )


def _check_shape(model: Model, header: str | None) -> None:
    """Refuse a request whose `x-input-shape` is not the declared input shape.

    Args:
        model: The model.
        header: The header's value, if sent.

    Raises:
        RawRequestError: 400 if the header is missing or not comma-separated
            integers, 422 if it differs from the declared shape.
    """
    if header is None:
        raise RawRequestError(400, f"{INPUT_SHAPE} is required")
    try:
        shape = tuple(int(size) for size in header.split(","))
    except ValueError as error:
        raise RawRequestError(
            400, f"{INPUT_SHAPE} must be comma-separated integers"
        ) from error
    if shape != model.input.shape:
        raise RawRequestError(
            422, f"{INPUT_SHAPE} must equal the model's declared input shape"
        )


def _decompress(model: Model, body: bytes) -> bytes:
    """Decompress a body, stopping past the size of the input.

    Args:
        model: The model.
        body: The LZ4-compressed input.

    Returns:
        The input's bytes, exactly as many as the declared input holds.

    Raises:
        RawRequestError: 422 if the body is not a whole LZ4 frame of exactly
            the declared input's size.
    """
    declared = model.input
    size = np.dtype(declared.dtype).itemsize * int(np.prod(declared.shape))
    refused = RawRequestError(
        422, "the body must be one LZ4 frame of the declared input"
    )
    decompressor = lz4.frame.LZ4FrameDecompressor()
    try:
        data = decompressor.decompress(body, max_length=size + 1)
    except RuntimeError as error:
        raise refused from error
    if len(data) != size or not decompressor.eof:
        raise refused
    return data
