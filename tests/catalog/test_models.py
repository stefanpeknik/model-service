"""Model files: what they resolve to, their digest and their mistakes."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from model_service.catalog import CatalogInvalid
from model_service.composition.catalog import load_catalog
from tests.support.pipeline_catalog import write


if TYPE_CHECKING:
    from pathlib import Path

    from model_service.catalog.models import Model


MODEL = """
    loader: {use: local, path: /weights/model.onnx}
    runtime: {use: onnx}
    input: {type: image, shape: [3, 64, 64], mpp: 0.5}
    output: {type: scores, shape: [1, 1, 1], range: [0, 1]}
    batching: {max_size: 8, wait_s: 0.01}
    resources: {cpus: 1, memory_gib: 2}
"""


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "catalog"


def served(root: Path, model_id: str = "m1") -> Model:
    return load_catalog(root).models[model_id]


def test_the_digest_follows_what_the_model_computes_not_how_it_is_scheduled(
    root: Path,
) -> None:
    write(root, "models/m1.yaml", MODEL)
    digest = served(root).digest

    def digest_with(text: str) -> str:
        write(root, "models/m1.yaml", text)
        return served(root).digest

    assert digest_with(MODEL.replace("{use: onnx}", "{use: onnx, threads: 1}")) == (
        digest
    )
    assert digest_with(MODEL.replace("cpus: 1", "cpus: 2, gpus: 1")) == digest
    assert digest_with(MODEL.replace("wait_s: 0.01", "wait_s: 0.5")) == digest
    assert digest_with(MODEL + "    serving: {max_replicas: 1}\n") == digest
    assert digest_with(MODEL.replace("model.onnx", "model-2.onnx")) != digest
    assert digest_with(MODEL.replace("max_size: 8", "max_size: 16")) != digest
    assert digest_with(MODEL.replace("{use: onnx}", "{use: onnx, fp16: false}")) != (
        digest
    )
    assert digest_with(MODEL.replace("mpp: 0.5", "mpp: 0.25")) != digest
    assert digest_with(MODEL.replace("[3, 64, 64]", "[3, 32, 32]")) != digest
    assert digest_with(MODEL.replace("shape: [1, 1, 1]", "shape: [1, 2, 2]")) != digest
    assert digest_with(MODEL.replace("range: [0, 1]", "range: [0, 2]")) != digest
    assert digest_with(MODEL.replace("memory_gib: 2", "memory_gib: 4")) == digest


def test_a_wrong_value_and_an_unknown_key_are_refused_with_what_fits(
    root: Path,
) -> None:
    write(
        root,
        "models/m1.yaml",
        MODEL.replace("type: scores", "type: score") + "    contract: spatial-scores\n",
    )

    with pytest.raises(CatalogInvalid) as raised:
        load_catalog(root)

    assert [str(e) for e in raised.value.errors] == [
        "catalog/models/m1.yaml:output.type: `score` is invalid: input "
        "should be 'scores' or 'embedding'. output: `{type: scores, shape: "
        "[1, 1, 1], …}` or `{type: embedding, summaries: […]}`. Hint: change "
        "`type`",
        "catalog/models/m1.yaml:contract: unknown key `contract`. Keys of "
        "this file: batching, input, loader, output, post, pre, resources, runtime, "
        "serving. Hint: remove it",
    ]


def test_a_hugging_face_revision_must_be_a_commit(root: Path) -> None:
    write(
        root,
        "models/m1.yaml",
        MODEL.replace(
            "{use: local, path: /weights/model.onnx}",
            "{use: huggingface, repo: paige-ai/Virchow2, revision: main}",
        ),
    )

    with pytest.raises(CatalogInvalid) as raised:
        load_catalog(root)

    (error,) = raised.value.errors
    assert str(error).startswith("catalog/models/m1.yaml:loader.revision: `main`")


@pytest.mark.parametrize(
    ("old", "new", "where"),
    [
        ("range: [0, 1]", "range: [0, .nan]", "output.range[1]"),
        ("range: [0, 1]", "range: [-.inf, 1]", "output.range[0]"),
        ("wait_s: 0.01", "wait_s: .inf", "batching.wait_s"),
        ("memory_gib: 2", "memory_gib: .nan", "resources.memory_gib"),
        ("cpus: 1", "cpus: .inf", "resources.cpus"),
        ("mpp: 0.5", "mpp: .nan", "input.mpp"),
        ("shape: [1, 1, 1]", "shape: [1, true, 1]", "output.shape[1]"),
        ("max_size: 8", "max_size: 8.0", "batching.max_size"),
    ],
)
def test_values_of_the_wrong_kind_are_refused(
    root: Path, old: str, new: str, where: str
) -> None:
    write(root, "models/m1.yaml", MODEL.replace(old, new))

    with pytest.raises(CatalogInvalid) as raised:
        load_catalog(root)

    (error,) = raised.value.errors
    assert f"m1.yaml:{where}:" in str(error)


def test_min_replicas_may_not_exceed_max_replicas(root: Path) -> None:
    write(
        root,
        "models/m1.yaml",
        MODEL + "    serving: {min_replicas: 3, max_replicas: 2}\n",
    )

    with pytest.raises(CatalogInvalid) as raised:
        load_catalog(root)

    (error,) = raised.value.errors
    assert "min_replicas" in str(error) and "max_replicas" in str(error)


def test_an_unknown_nested_key_is_named_by_its_full_path(root: Path) -> None:
    write(
        root,
        "models/m1.yaml",
        MODEL.replace("wait_s: 0.01", "wait_s: 0.01, wait: 1").replace(
            "range: [0, 1]", "range: [0, 1], shpe: [1]"
        ),
    )

    with pytest.raises(CatalogInvalid) as raised:
        load_catalog(root)

    assert sorted(str(e) for e in raised.value.errors) == [
        "catalog/models/m1.yaml:batching.wait: unknown key `batching.wait`. "
        "Keys of batching: max_size, wait_s. Hint: did you mean `wait_s`?",
        "catalog/models/m1.yaml:output.shpe: unknown key `output.shpe`. Keys of "
        "output: range, shape, type. Hint: did you mean `shape`?",
    ]


def test_the_runtime_takes_the_shape_pre_gives(root: Path) -> None:
    write(
        root,
        "models/m1.yaml",
        MODEL.replace("[3, 64, 64]", "[3, 256, 256]")
        + "    pre: [{use: resize, size: 224}, {use: center_crop, size: 224}]\n",
    )
    model = served(root)
    assert model.takes.shape == (3, 256, 256)
    assert model.weights_take.shape == (3, 224, 224)
