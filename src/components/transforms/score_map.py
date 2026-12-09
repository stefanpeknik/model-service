"""The `score_map` transform: a segmenter's one map per tile as a score map."""

from __future__ import annotations

from typing import ClassVar

import numpy as np

from components import Transform, Value


class ScoreMap(Transform):
    """Gives a segmenter's per-pixel scores the channel axis of a score map.

    `post: [{use: score_map}]` turns `(height, width)` per item into `(1,
    height, width)`: one channel, as `stitch` places it, e.g. EPISeg's
    epithelium score.
    """

    name = "score_map"
    takes: ClassVar[Value] = Value(type=None, dtype="float32", shape=("h", "w"))
    gives: ClassVar[Value] = Value(type="scores", dtype="float32", shape=(1, "h", "w"))

    def __call__(self, values: np.ndarray) -> np.ndarray:
        """Add the channel axis to each item's map.

        Args:
            values: Maps, `(items, height, width)`.

        Returns:
            The maps, `(items, 1, height, width)`.
        """
        return values[:, np.newaxis]
