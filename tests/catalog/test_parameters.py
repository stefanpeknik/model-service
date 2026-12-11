"""Pipeline parameters: declared with a default, bound to options and checked."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from components import InvalidInvocation
from model_service.catalog import CatalogInvalid
from model_service.catalog.pipelines import InvalidParameters, resolve_run
from model_service.composition.catalog import load_catalog
from tests.support.pipeline_catalog import REGISTRY, model_file, write


if TYPE_CHECKING:
    from model_service.catalog.pipelines import Pipeline


FILE = "catalog/pipelines/a1.yaml"

STRIDE = """
    parameters:
      stride: {default: 0.5}
    steps:
      - {use: tiles, tile_size: 64, mpp: 0.5, stride_fraction: {parameter: stride}}
      - {model: m1}
      - {use: stitch}
    output: heatmap
"""

MEAN = """
    parameters:
      p: {default: 1}
    steps:
      - {use: tiles, tile_size: 64, mpp: 0.5}
      - {use: mean_intensity, channels: {parameter: p}, scale: {parameter: p}}
      - {use: stitch}
    output: t
"""

TWO_TILINGS = """
    parameters:
      first: {default: 0.5}
      second: {default: 1.0}
    steps:
      - {use: tiles, tile_size: 64, mpp: 0.5, stride_fraction: {parameter: first}}
      - {model: m1}
      - {use: stitch}
      - {use: score_threshold}
      - {use: tiles, tile_size: 8, mpp: 32, stride_fraction: {parameter: second}}
      - {model: scores-model}
      - {use: stitch}
    output: heatmap
"""
SHARED = TWO_TILINGS.replace("{parameter: second}", "{parameter: first}").replace(
    "      second: {default: 1.0}\n", ""
)


def stride(resolved: Pipeline, step: int) -> Any:
    return resolved.steps[step].components()[0].options.stride_fraction  # type: ignore[attr-defined]


@pytest.fixture
def root(tmp_path: Path) -> Path:
    catalog = tmp_path / "catalog"
    write(catalog, "models/m1.yaml", model_file())
    return catalog


def pipeline(root: Path, text: str) -> Pipeline:
    write(root, "pipelines/a1.yaml", text)
    return load_catalog(root, registry=REGISTRY).pipelines["a1"]


def errors(root: Path, text: str) -> list[str]:
    write(root, "pipelines/a1.yaml", text)
    with pytest.raises(CatalogInvalid) as raised:
        load_catalog(root, registry=REGISTRY)
    return [str(error) for error in raised.value.errors]


def test_a_bound_option_takes_its_parameters_default(root: Path) -> None:
    resolved = pipeline(root, STRIDE.replace("0.5}", "0.25}"))

    assert stride(resolved, 0) == 0.25
    assert resolved.parameter_values() == {"stride": 0.25}


def test_a_parameter_takes_its_schema_from_the_option_it_is_bound_to(
    root: Path,
) -> None:
    (stride,) = pipeline(root, STRIDE).parameters.values()

    assert stride.default == 0.5
    assert stride.schema["type"] == "number"
    assert (stride.schema["minimum"], stride.schema["maximum"]) == (0.0625, 1)
    assert stride.schema["description"].startswith("How far apart tiles are")


def test_a_caller_sets_parameters_by_name_and_nothing_else(root: Path) -> None:
    original = pipeline(root, STRIDE)

    tuned = original.with_parameters({"stride": 1.0})

    assert stride(tuned, 0) == 1.0
    assert tuned.parameter_values() == {"stride": 1.0}
    assert stride(original, 0) == 0.5
    with pytest.raises(
        ValueError, match=r"unknown parameters of a1: tile_size; parameters: stride"
    ):
        original.with_parameters({"tile_size": 128})


def test_a_value_the_options_cross_field_check_refuses_names_the_parameter(
    root: Path,
) -> None:
    write(
        root,
        "models/m1.yaml",
        model_file(input="type: image, dtype: float32, shape: [3, 64, 64], mpp: 0.5"),
    )
    resolved = pipeline(root, SOURCE_OF_NORMALISATION)

    with pytest.raises(
        InvalidParameters,
        match=r"invalid parameters of a1: source; .*give `preset`, or both `mean` and `std`",
    ):
        resolved.with_parameters({"source": None})


def test_a_run_never_records_a_value_that_did_not_run(root: Path) -> None:
    write(
        root,
        "models/m1.yaml",
        model_file(input="type: image, dtype: float32, shape: [3, 64, 64], mpp: 0.5"),
    )
    write(root, "pipelines/a1.yaml", SOURCE_OF_NORMALISATION)
    catalog = load_catalog(root, registry=REGISTRY)

    with pytest.raises(InvalidInvocation, match="invalid parameters of a1: source"):
        resolve_run(catalog, "a1", {"source": None})
    assert resolve_run(catalog, "a1").document["parameters"] == {"source": "imagenet"}


def test_a_value_that_fails_a_bound_option_names_the_parameter(root: Path) -> None:
    with pytest.raises(ValueError, match="invalid parameters of a1: stride"):
        pipeline(root, STRIDE).with_parameters({"stride": 2})


@pytest.mark.parametrize("value", ["0.5", True], ids=["string", "bool"])
def test_a_value_is_taken_as_sent_without_conversion(root: Path, value: object) -> None:
    with pytest.raises(ValueError, match="invalid parameters of a1: stride; "):
        pipeline(root, STRIDE).with_parameters({"stride": value})


SOURCE_OF_NORMALISATION = """
    parameters:
      source: {default: imagenet}
    steps:
      - {use: tiles, tile_size: 64, mpp: 0.5}
      - {use: normalize, preset: {parameter: source}}
      - {model: m1}
      - {use: stitch}
    output: heatmap
"""

TILE_SIZE = """
    parameters:
      tile: {default: 64}
      need: {default: false}
    steps:
      - {use: roi, required: {parameter: need}}
      - use: tiles
        tile_size: {parameter: tile}
        mpp: 0.5
      - {model: m1}
      - {use: stitch}
    output: heatmap
"""

MODE = """
    parameters:
      choice: {default: a}
    steps:
      - {use: pass_slide, mode: {parameter: choice}}
      - {use: tiles, tile_size: 64, mpp: 0.5}
      - {model: m1}
      - {use: stitch}
    output: heatmap
"""


def test_a_value_the_model_does_not_take_is_refused_by_the_load_checks(
    root: Path,
) -> None:
    with pytest.raises(
        InvalidParameters,
        match=r"invalid parameters of a1: tile; .*steps\[2\]: model `m1` takes "
        r"image uint8\[3,64,64\] at 0\.5 mpp \(model m1\), but `tiles` at "
        r"steps\[1\] gives image uint8\[3,128,128\]",
    ):
        pipeline(root, TILE_SIZE).with_parameters({"tile": 128})


def test_an_odd_tile_size_with_the_default_stride_is_refused_at_load(
    root: Path,
) -> None:
    (error,) = errors(
        root,
        """
    steps:
      - {use: tiles, tile_size: 101, mpp: 0.5}
      - {model: m1}
      - {use: stitch}
    output: heatmap
""",
    )

    assert error.startswith(f"{FILE}:steps[0].stride_fraction: ")
    assert "tile_size 101 times stride_fraction 0.5 must be a whole number" in error
    assert error.endswith("Hint: change `stride_fraction`")


def test_a_value_that_makes_an_input_required_is_taken_and_the_run_needs_it(
    root: Path,
) -> None:
    resolved = pipeline(root, TILE_SIZE)

    tuned = resolved.with_parameters({"need": True})

    assert resolved.inputs == {"slide": True, "region_of_interest": False}
    assert tuned.inputs == {"slide": True, "region_of_interest": True}


def test_an_enumeration_option_binds_and_its_default_is_checked(root: Path) -> None:
    loaded = pipeline(root, MODE)
    assert loaded.steps[0].components()[0].options.mode == "a"  # type: ignore[attr-defined]
    assert errors(root, MODE.replace("{default: a}", "{default: maybe}"))[0].startswith(
        f"{FILE}:steps[0].mode: `maybe` is invalid"
    )


def test_the_default_is_kept_beside_the_effective_value(root: Path) -> None:
    tuned = pipeline(root, STRIDE).with_parameters({"stride": 1.0})

    assert tuned.parameters["stride"].default == 0.5
    assert tuned.parameters["stride"].value == 1.0


def test_the_parameters_schema_describes_the_parameters_a_run_may_send(
    root: Path,
) -> None:
    schema = pipeline(root, STRIDE).parameters_schema()

    assert schema["additionalProperties"] is False
    assert schema["properties"]["stride"]["default"] == 0.5
    assert schema["properties"]["stride"]["maximum"] == 1


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(
            STRIDE.replace("{parameter: stride}", "0.5"),
            [
                f"{FILE}:parameters.stride: parameter `stride` is bound to no "
                "option. Bind it with `<option>: {parameter: stride}` in a "
                "step. Hint: bind it or remove it"
            ],
            id="a parameter bound nowhere",
        ),
        pytest.param(
            STRIDE.replace("{parameter: stride}", "{parameter: strid}"),
            [
                f"{FILE}:steps[0].stride_fraction.parameter: no parameter `strid`. "
                "Parameters: stride. Hint: did you mean `stride`?",
                f"{FILE}:parameters.stride: parameter `stride` is bound to no "
                "option. Bind it with `<option>: {parameter: stride}` in a "
                "step. Hint: bind it or remove it",
            ],
            id="a binding to an undeclared parameter",
        ),
        pytest.param(
            STRIDE.replace("{default: 0.5}", "{default: 2}"),
            [f"{FILE}:steps[0].stride_fraction: `2` is invalid"],
            id="a default that fails the bound option",
        ),
        pytest.param(
            STRIDE.replace("{default: 0.5}", "{}"),
            [f"{FILE}:parameters.stride.default: missing key"],
            id="a parameter without a default",
        ),
        pytest.param(
            MEAN,
            [
                f"{FILE}:steps[1].scale: parameter `p` is bound to option "
                "`channels` at steps[1] and to option `scale`, whose schemas "
                "differ. Options bound to one parameter must have equal JSON "
                "schemas. Hint: bind them to separate parameters"
            ],
            id="bound options with different schemas",
        ),
        pytest.param(
            STRIDE.replace("{parameter: stride}", "{parameter: stride, default: 1}"),
            [
                f"{FILE}:steps[0].stride_fraction.default: unknown key `default`. "
                "Keys of a binding: parameter. Hint: remove it"
            ],
            id="a binding with more than a parameter name",
        ),
    ],
)
def test_a_parameter_mistake_is_reported_where_it_is(
    root: Path, text: str, expected: list[str]
) -> None:
    found = errors(root, text)

    assert [e[: len(x)] for e, x in zip(found, expected, strict=True)] == expected


def test_an_option_the_component_does_not_have_cannot_be_bound(root: Path) -> None:
    found = errors(root, STRIDE.replace("stride_fraction", "stride_frac"))

    assert found[0].startswith(f"{FILE}:steps[0].stride_frac: unknown option")


@pytest.fixture
def two_tilings_root(root: Path) -> Path:
    write(
        root,
        "models/scores-model.yaml",
        model_file(8, 32),
    )
    return root


def test_two_tiling_steps_bound_to_separate_parameters_are_set_separately(
    two_tilings_root: Path,
) -> None:
    resolved = pipeline(two_tilings_root, TWO_TILINGS)

    tuned = resolved.with_parameters({"second": 0.25})

    assert (stride(tuned, 0), stride(tuned, 4)) == (0.5, 0.25)
    assert tuned.parameter_values() == {"first": 0.5, "second": 0.25}
    assert [
        (n, [b.path for b in p.bindings]) for n, p in resolved.parameters.items()
    ] == [
        ("first", [("steps", 0)]),
        ("second", [("steps", 4)]),
    ]


def test_two_tiling_steps_bound_to_one_parameter_are_set_together(
    two_tilings_root: Path,
) -> None:
    resolved = pipeline(two_tilings_root, SHARED)

    tuned = resolved.with_parameters({"first": 0.25})

    assert (stride(tuned, 0), stride(tuned, 4)) == (0.25, 0.25)
    (first,) = resolved.parameters.values()
    assert [b.path for b in first.bindings] == [("steps", 0), ("steps", 4)]
