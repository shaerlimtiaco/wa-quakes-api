"""Tests for quakes-coverage. No network: Fetchez's search is replaced with fake results."""

import csv
import json

import geopandas as gpd
import pytest
from shapely.geometry import box

from quakes_api import coverage

REGION = (-123.0, -122.0, 47.0, 48.0)


def write_inventory(path, features):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"type": "FeatureCollection", "features": features}))
    return path


def square(w, e, s, n, **props):
    return {
        "type": "Feature",
        "properties": {
            "filename": props.get("filename", "f.tif"),
            "url": "https://x/f.tif",
            "geometry_kind": "footprint",
        },
        "geometry": box(w, s, e, n).__geo_interface__,
    }


def test_area_is_measured_on_the_earth_not_in_degrees():
    # A 1 x 1 degree box at 47-48 N is about 111 km tall and about 75 km wide.
    area = coverage.geodesic_area_km2(box(-123, 47, -122, 48))
    assert 8000 < area < 8600


def test_read_footprints_skips_entries_without_geometry(tmp_path):
    inv = write_inventory(
        tmp_path / "wadnr.geojson",
        [
            square(-123, -122.5, 47, 47.5),
            {"type": "Feature", "properties": {"filename": "nogeom"}, "geometry": None},
        ],
    )
    found, gdf = coverage.read_footprints(inv, "wadnr")
    assert found == 2
    assert len(gdf) == 1
    assert gdf.iloc[0]["label"] == "WA DNR lidar"
    assert gdf.crs.to_epsg() == 4326


def test_missing_inventory_means_nothing_found(tmp_path):
    found, gdf = coverage.read_footprints(tmp_path / "none.geojson", "tnm")
    assert found == 0 and gdf.empty


def test_clip_trims_footprints_and_drops_ones_outside(tmp_path):
    inv = write_inventory(
        tmp_path / "etopo.geojson",
        [
            square(-124, -122, 46, 48),  # half outside: gets trimmed
            square(-130, -129, 40, 41),  # fully outside: dropped
        ],
    )
    _found, gdf = coverage.read_footprints(inv, "etopo")
    clipped = coverage.clip_to_region(gdf, REGION)
    assert len(clipped) == 1
    assert clipped.total_bounds.tolist() == [-123.0, 47.0, -122.0, 48.0]


def test_overlapping_tiles_are_not_double_counted():
    gdf = gpd.GeoDataFrame(
        {"source": ["dav", "dav"], "geometry_kind": ["footprint", "footprint"]},
        geometry=[box(-123, 47, -122.5, 48), box(-123, 47, -122.5, 48)],  # same tile twice
        crs="EPSG:4326",
    )
    (row,) = coverage.summarize(gdf, {"dav": 2}, REGION)
    assert row["files_with_footprint"] == 2
    assert row["pct_of_region"] == pytest.approx(50.0, abs=0.5)


def test_build_writes_geojson_and_summary(tmp_path, monkeypatch):
    fake = {
        "wadnr": [square(-123, -122.5, 47, 48)],
        "nasadem": [square(-123, -122, 47, 48)],
    }

    def fake_discover(module, region, workdir):
        return write_inventory(tmp_path / "inv" / f"{module}.geojson", fake[module])

    monkeypatch.setattr(coverage, "discover", fake_discover)
    footprints, rows, failed = coverage.build(REGION, tmp_path / "out", ["wadnr", "nasadem"])

    assert failed == []
    out = gpd.read_file(tmp_path / "out" / "coverage.geojson")
    assert sorted(out["source"]) == ["nasadem", "wadnr"]
    with open(tmp_path / "out" / "coverage_summary.csv", newline="") as fh:
        summary = {r["source"]: r for r in csv.DictReader(fh)}
    assert float(summary["nasadem"]["pct_of_region"]) == pytest.approx(100.0, abs=0.5)
    assert float(summary["wadnr"]["pct_of_region"]) == pytest.approx(50.0, abs=0.5)


def test_one_failing_source_does_not_stop_the_rest(tmp_path, monkeypatch):
    def fake_discover(module, region, workdir):
        if module == "tnm":
            raise RuntimeError("service down")
        return write_inventory(tmp_path / "inv" / f"{module}.geojson", [square(-123, -122, 47, 48)])

    monkeypatch.setattr(coverage, "discover", fake_discover)
    _fp, rows, failed = coverage.build(REGION, tmp_path / "out", ["tnm", "etopo"])
    assert failed == ["tnm"]
    assert [r["source"] for r in rows] == ["etopo"]


def test_every_source_is_a_real_fetchez_module():
    """A misspelled module name fails at search time, so check the names up front."""
    recipe = pytest.importorskip("fetchez.recipe")

    for name in coverage.SOURCES:
        recipe.resolve_component(name, recipe.ModuleRegistry, recipe.FetchModule)


def test_bounding_boxes_are_labeled(tmp_path):
    feat = square(-123, -122, 47, 48)
    feat["properties"]["geometry_kind"] = ""
    # the way Fetchez's inventory hook writes it: module notes nested under "metadata"
    feat["properties"]["metadata_json"] = json.dumps({"metadata": {"geometry_is_bbox": True}})
    inv = write_inventory(tmp_path / "wadnr.geojson", [feat])
    _found, gdf = coverage.read_footprints(inv, "wadnr")
    (row,) = coverage.summarize(gdf, {"wadnr": 1}, REGION)
    assert row["shape"] == "bounding_box"


def test_web_layer_is_one_outline_per_source_without_global_grids(tmp_path, monkeypatch):
    fake = {
        # two tiles that touch
        "wadnr": [square(-123, -122.8, 47, 47.2), square(-122.8, -122.6, 47, 47.2)],
        "nasadem": [square(-123, -122, 47, 48)],
    }

    def fake_discover(module, region, workdir):
        return write_inventory(tmp_path / "inv" / f"{module}.geojson", fake[module])

    monkeypatch.setattr(coverage, "discover", fake_discover)
    coverage.build(REGION, tmp_path / "cov", ["wadnr", "nasadem"])
    layer = coverage.web_layer(tmp_path / "cov", tmp_path / "web" / "coverage.geojson")

    assert list(layer["source"]) == ["wadnr"]  # global grid left off the map
    assert layer.iloc[0]["files"] == 2
    assert layer.iloc[0].geometry.geom_type == "Polygon"  # two tiles merged into one shape
    assert (tmp_path / "web" / "coverage.geojson").exists()
