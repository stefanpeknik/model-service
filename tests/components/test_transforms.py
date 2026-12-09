"""What the shared transforms compute, against fixed values.

`normalize`, `resize` and `center_crop` are checked against torchvision's
results for one small tile, stored in `data/transform_references.npz` (made by
`data/make_transform_references.py`), so the check runs without torchvision.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from components.transforms.center_crop import CenterCrop
from components.transforms.class_scores import ClassScores
from components.transforms.normalize import Normalize
from components.transforms.one_summary import OneSummary
from components.transforms.resize import Resize
from components.transforms.score_map import ScoreMap
from components.transforms.sigmoid import Sigmoid
from components.transforms.softmax import Softmax
from tests.components.helpers import run_component


REFERENCES = np.load(Path(__file__).parent / "data" / "transform_references.npz")
TILE = REFERENCES["tile"][None]


def test_normalize_matches_torchvision_to_tensor_and_normalize() -> None:
    out = run_component(Normalize, TILE, options={"preset": "imagenet"})

    assert out.dtype == np.float32
    np.testing.assert_array_equal(out[0], REFERENCES["normalize_imagenet"])


@pytest.mark.parametrize("interpolation", ["bilinear", "bicubic", "nearest"])
@pytest.mark.parametrize("size", [5, 12])
def test_resize_matches_torchvision(interpolation: str, size: int) -> None:
    options = {"size": size, "interpolation": interpolation}

    out = run_component(Resize, TILE, options=options)

    expected = REFERENCES[f"resize_{interpolation}_{size}"]
    np.testing.assert_array_equal(out[0], expected)


@pytest.mark.parametrize("size", [4, 9, 12])
def test_center_crop_matches_torchvision(size: int) -> None:
    out = run_component(CenterCrop, TILE, options={"size": size})

    np.testing.assert_array_equal(out[0], REFERENCES[f"center_crop_{size}"])


def test_softmax_turns_each_rows_logits_into_probabilities() -> None:
    logits = np.array([[0.0, 0.0], [3.0, 0.0]], dtype=np.float32)

    out = run_component(Softmax, logits)

    expected = [[0.5, 0.5], [1 / (1 + np.exp(-3)), np.exp(-3) / (1 + np.exp(-3))]]
    np.testing.assert_allclose(out, expected, rtol=1e-6)


def test_softmax_spans_every_value_of_a_row() -> None:
    logits = np.zeros((1, 4, 1, 1), dtype=np.float32)

    out = run_component(Softmax, logits)

    np.testing.assert_allclose(out, np.full((1, 4, 1, 1), 0.25))


def test_class_scores_give_each_classifier_output_a_cell() -> None:
    scores = np.array([[0.25, 0.75], [0.5, 0.5]], dtype=np.float32)

    out = run_component(ClassScores, scores)

    np.testing.assert_array_equal(out, scores[:, :, np.newaxis, np.newaxis])


def test_one_summary_gives_each_vector_a_summaries_axis() -> None:
    vectors = np.arange(6, dtype=np.float32).reshape(2, 3)

    out = run_component(OneSummary, vectors)

    np.testing.assert_array_equal(out, vectors[:, np.newaxis])


def test_score_map_gives_each_map_one_channel() -> None:
    maps = np.arange(8, dtype=np.float32).reshape(2, 2, 2)

    out = run_component(ScoreMap, maps)

    np.testing.assert_array_equal(out, maps[:, np.newaxis])


def test_sigmoid_maps_each_logit_on_its_own() -> None:
    logits = np.array([[0.0, 2.0]], dtype=np.float32)

    out = run_component(Sigmoid, logits)

    np.testing.assert_allclose(out, [[0.5, 1 / (1 + np.exp(-2))]], rtol=1e-6)
