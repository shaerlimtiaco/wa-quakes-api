"""Tests for parsing the magnetic edges GeoJSON."""

import json

from quakes_api.edges import parse_edges


def test_parses_line_features():
    gj = {
        "features": [
            {
                "properties": {"edge_id": 3, "length_km": 7.8, "mean_gradient_nT_per_km": 265.0},
                "geometry": {"type": "LineString", "coordinates": [[-122.8, 47.9], [-122.7, 47.9]]},
            }
        ]
    }
    (row,) = parse_edges(gj)
    assert row["edge_id"] == 3
    assert row["mean_gradient"] == 265.0
    assert json.loads(row["geometry"])["type"] == "LineString"


def test_skips_points_and_one_point_lines():
    gj = {
        "features": [
            {"properties": {"edge_id": 1}, "geometry": {"type": "Point", "coordinates": [0, 0]}},
            {
                "properties": {"edge_id": 2},
                "geometry": {"type": "LineString", "coordinates": [[0, 0]]},
            },
        ]
    }
    assert parse_edges(gj) == []
