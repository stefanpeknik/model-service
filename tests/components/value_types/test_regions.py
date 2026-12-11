"""`regions` v1: what the reader takes and refuses."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from shapely import box

from components.value_types import regions
from components.value_types.regions import Region


if TYPE_CHECKING:
    from pathlib import Path


def stored(tmp_path: Path, features: list[dict[str, Any]]) -> Path:
    path = tmp_path / "regions.geojson"
    path.write_text(json.dumps({"type": "FeatureCollection", "features": features}))
    return path


def square(region_id: object, kind: str = "Polygon") -> dict[str, Any]:
    ring = [[0, 0], [4, 0], [4, 4], [0, 4], [0, 0]]
    coordinates = [ring] if kind == "Polygon" else ring[0]
    return {
        "type": "Feature",
        "id": region_id,
        "geometry": {"type": kind, "coordinates": coordinates},
    }


def test_written_regions_read_back(tmp_path: Path) -> None:
    path = tmp_path / "regions.geojson"
    regions.write(path, (Region("a", box(0, 0, 4, 4)),))

    (region,) = regions.read(path)

    assert region.id == "a"
    assert region.geometry.area == 16


@pytest.mark.parametrize(
    "features",
    [
        [square("a"), square("a")],
        [square(7)],
        [square("")],
        [square("a", "Point")],
        [{**square("a"), "geometry": {"type": "Polygon", "coordinates": 5}}],
    ],
    ids=["repeated id", "number id", "empty id", "point", "bad coordinates"],
)
def test_a_malformed_collection_is_refused(
    tmp_path: Path, features: list[dict[str, Any]]
) -> None:
    with pytest.raises(ValueError):
        regions.read(stored(tmp_path, features))


def test_a_polygon_retracing_an_edge_reads_as_its_polygon_part(tmp_path: Path) -> None:
    ring = [[0, 0], [10, 0], [10, 10], [20, 20], [10, 10], [0, 10], [0, 0]]
    feature = {**square("a"), "geometry": {"type": "Polygon", "coordinates": [ring]}}

    (region,) = regions.read(stored(tmp_path, [feature]))

    assert (region.geometry.geom_type, region.geometry.area) == ("Polygon", 100)
