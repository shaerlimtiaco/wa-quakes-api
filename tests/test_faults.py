"""Tests for preparing USGS fault data, using a tiny hand-made GeoDataFrame."""

import geopandas as gpd
from shapely.geometry import LineString

from quakes_api.faults import prepare


def make_faults():
    return gpd.GeoDataFrame(
        {
            "fault_name": ["Seattle fault zone", "Tacoma fault", "San Andreas fault zone"],
            "section_na": [None, float("nan"), "Mojave section"],
            "fault_id": [570, 581, 1],
            "Location": ["Washington", "Washington", "California"],
            "linetype": ["Well constrained", "Inferred", "Well constrained"],
            "age": ["<15,000", "<15,000", "<150"],
            "slip_rate": ["0.2-1.0 mm/yr", "Insufficient data", ">5.0 mm/yr"],
            "slip_sense": ["Thrust", "Reverse", "Right lateral"],
            "class": ["A", "A", "A"],
            "fault_url": ["u1", "u2", "u3"],
        },
        geometry=[
            LineString([(-122.6, 47.58), (-122.2, 47.57)]),
            LineString([(-123.0, 47.35), (-122.5, 47.33)]),
            LineString([(-118.0, 34.5), (-117.0, 34.0)]),
        ],
        crs=4326,
    )


def test_keeps_only_washington_area_faults():
    names = [r["fault_name"] for r in prepare(make_faults())]
    assert names == ["Seattle fault zone", "Tacoma fault"]


def test_renames_columns_and_keeps_values():
    row = prepare(make_faults())[0]
    assert row["fault_id"] == "570"
    assert row["line_type"] == "Well constrained"
    assert row["fault_class"] == "A"
    assert row["wkt"].startswith("LINESTRING")


def test_missing_values_become_none():
    rows = prepare(make_faults())
    assert rows[0]["section_name"] is None  # was None
    assert rows[1]["section_name"] is None  # was NaN


def test_reprojects_to_lon_lat():
    projected = make_faults().to_crs(32610)  # UTM zone 10N, in meters
    names = [r["fault_name"] for r in prepare(projected)]
    assert names == ["Seattle fault zone", "Tacoma fault"]
