"""Integration tests: the real SQL against a real PostGIS database.

They only run when TEST_DATABASE_URL is set (GitHub Actions sets it and starts
a PostGIS container). Point it at a database used only for tests: every test
empties the earthquakes table.
"""

import os
from datetime import UTC, datetime

import psycopg
import pytest

from quakes_api.edges import INSERT as EDGE_INSERT
from quakes_api.edges import parse_edges
from quakes_api.faults import INSERT as FAULT_INSERT
from quakes_api.load import ensure_schema, upsert_rows
from quakes_api.repo import Repo

TEST_URL = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_URL, reason="TEST_DATABASE_URL not set")

SEATTLE = (47.608, -122.335)  # lat, lon


def row(fid, lat, lon, mag=1.0):
    return {
        "id": fid,
        "magnitude": mag,
        "place": "test",
        "depth_km": 10.0,
        "url": "u",
        "occurred_at": datetime(2026, 12, 1, tzinfo=UTC),
        "lat": lat,
        "lon": lon,
    }


# Known places: about 0, 10, 30 and 150 km from downtown Seattle.
ROWS = [
    row("here", 47.608, -122.335, mag=2.5),
    row("ten_km_south", 47.518, -122.335, mag=0.5),  # 0.09 degrees of latitude = 10 km
    row("thirty_km_north", 47.878, -122.335, mag=1.8),
    row("spokane", 47.659, -117.426, mag=3.0),
]


@pytest.fixture
def repo():
    with psycopg.connect(TEST_URL) as conn:
        ensure_schema(conn)
        conn.execute("TRUNCATE earthquakes")
        assert upsert_rows(conn, ROWS) == len(ROWS)
    return Repo(TEST_URL)


def test_count(repo):
    assert repo.count() == 4


def test_near_finds_only_quakes_inside_the_radius(repo):
    ids = [r["id"] for r in repo.near(*SEATTLE, km=20)]
    assert ids == ["here", "ten_km_south"]  # nearest first; 30 km and Spokane left out


def test_distances_are_real_kilometers(repo):
    rows = {r["id"]: r for r in repo.near(*SEATTLE, km=50)}
    assert rows["here"]["distance_km"] == pytest.approx(0, abs=0.01)
    assert rows["ten_km_south"]["distance_km"] == pytest.approx(10.0, abs=0.1)
    assert rows["thirty_km_north"]["distance_km"] == pytest.approx(30.0, abs=0.2)


def test_min_magnitude_filter(repo):
    ids = [r["id"] for r in repo.near(*SEATTLE, km=50, min_mag=1.5)]
    assert ids == ["here", "thirty_km_north"]


def test_limit(repo):
    assert len(repo.near(*SEATTLE, km=500, limit=2)) == 2


def test_get_one(repo):
    assert repo.get("spokane")["magnitude"] == 3.0
    assert repo.get("missing") is None


def test_upsert_updates_instead_of_duplicating(repo):
    with psycopg.connect(TEST_URL) as conn:
        upsert_rows(conn, [row("here", 47.608, -122.335, mag=4.0)])
    assert repo.count() == 4
    assert repo.get("here")["magnitude"] == 4.0


def test_faults_near_measures_distance_to_the_line(repo):
    # An east-west fault about 5 km north of downtown Seattle (0.045 degrees of latitude).
    fault = {
        "fault_id": "t1",
        "fault_name": "Test fault",
        "section_name": None,
        "location": "Washington",
        "line_type": "Inferred",
        "age": "<15,000",
        "slip_rate": None,
        "slip_sense": None,
        "fault_class": "A",
        "fault_url": None,
        "wkt": "LINESTRING(-122.6 47.653, -122.0 47.653)",
    }
    with psycopg.connect(TEST_URL) as conn:
        conn.execute("TRUNCATE faults RESTART IDENTITY")
        conn.execute(FAULT_INSERT, fault)
    near = repo.faults_near(*SEATTLE, km=10)
    assert [f["fault_name"] for f in near] == ["Test fault"]
    assert near[0]["distance_km"] == pytest.approx(5.0, abs=0.1)
    assert near[0]["geometry"]["type"] == "MultiLineString"
    assert repo.faults_near(*SEATTLE, km=3) == []


def test_magnetic_edge_compared_with_nearest_fault(repo):
    # A fault along latitude 47.653, and a magnetic edge running parallel to it
    # 1 km farther north (0.009 degrees of latitude), from lon -122.5 to -122.3.
    fault = {
        "fault_id": "t1",
        "fault_name": "Test fault",
        "section_name": None,
        "location": "Washington",
        "line_type": "Inferred",
        "age": None,
        "slip_rate": None,
        "slip_sense": None,
        "fault_class": "A",
        "fault_url": None,
        "wkt": "LINESTRING(-122.6 47.653, -122.0 47.653)",
    }
    edge_geojson = {
        "features": [
            {
                "properties": {"edge_id": 1, "length_km": 15.0, "mean_gradient_nT_per_km": 200.0},
                "geometry": {
                    "type": "LineString",
                    "coordinates": [[-122.5, 47.662], [-122.3, 47.662]],
                },
            }
        ]
    }
    with psycopg.connect(TEST_URL) as conn:
        conn.execute("TRUNCATE faults RESTART IDENTITY")
        conn.execute("TRUNCATE magnetic_edges")
        conn.execute(FAULT_INSERT, fault)
        for row in parse_edges(edge_geojson):
            conn.execute(EDGE_INSERT, row)
    (edge,) = repo.magnetic_edges()
    assert edge["nearest_fault"] == "Test fault"
    assert edge["min_km"] == pytest.approx(1.0, abs=0.05)
    assert edge["avg_km"] == pytest.approx(1.0, abs=0.05)


def test_edge_average_ignores_a_fault_that_only_crosses_it(repo):
    # The trap we found on real Seattle data: an edge runs 1 km beside one fault
    # strand while a second strand crosses it. The crossing strand is "closest"
    # (0 km), but the average must still reflect the strand the edge follows.
    # Measuring every point to the crossing strand alone would give about 3.7 km.
    def fault(fault_id, wkt):
        return {
            "fault_id": fault_id,
            "fault_name": "Test fault zone",
            "section_name": None,
            "location": "Washington",
            "line_type": "Inferred",
            "age": None,
            "slip_rate": None,
            "slip_sense": None,
            "fault_class": "A",
            "fault_url": None,
            "wkt": wkt,
        }

    beside = fault("beside", "LINESTRING(-122.6 47.653, -122.0 47.653)")
    crossing = fault("crossing", "LINESTRING(-122.4 47.60, -122.4 47.70)")
    points = [[round(-122.5 + i * 0.01, 2), 47.662] for i in range(21)]
    edge_geojson = {
        "features": [
            {
                "properties": {"edge_id": 1, "length_km": 15.0, "mean_gradient_nT_per_km": 200.0},
                "geometry": {"type": "LineString", "coordinates": points},
            }
        ]
    }
    with psycopg.connect(TEST_URL) as conn:
        conn.execute("TRUNCATE faults RESTART IDENTITY")
        conn.execute("TRUNCATE magnetic_edges")
        conn.execute(FAULT_INSERT, beside)
        conn.execute(FAULT_INSERT, crossing)
        for row in parse_edges(edge_geojson):
            conn.execute(EDGE_INSERT, row)
    (edge,) = repo.magnetic_edges()
    assert edge["min_km"] == pytest.approx(0.0, abs=0.01)  # it touches the crossing strand
    assert 0.85 < edge["avg_km"] < 1.01  # but on average it follows the strand 1 km away


def test_startup_creates_missing_tables(repo, monkeypatch):
    # Drop a table, start the API, and check the startup step recreated it.
    from fastapi.testclient import TestClient

    from quakes_api import app as app_module

    with psycopg.connect(TEST_URL) as conn:
        conn.execute("DROP TABLE IF EXISTS magnetic_edges")
    monkeypatch.setenv("DATABASE_URL", TEST_URL)
    app_module.get_repo.cache_clear()
    try:
        with TestClient(app_module.app) as client:  # "with" runs the startup step
            r = client.get("/magnetic-edges")
        assert r.status_code == 200
        assert r.json()["count"] == 0  # empty, not a crash
    finally:
        app_module.get_repo.cache_clear()


def test_stats_known_answers(repo):
    # The four test quakes have magnitudes 2.5, 0.5, 1.8, 3.0 and every depth is 10.0 km.
    s = repo.stats()
    assert s["total"] == 4
    assert s["largest_magnitude"] == 3.0
    assert float(s["average_depth_km"]) == 10.0


def test_stats_skips_missing_depths(repo):
    # Add a quake with NO depth. It counts toward the total, but the average
    # must ignore it (an average of 10, 10, 10, 10 is still 10, not 8).
    no_depth = row("no_depth", 47.0, -122.0, mag=1.0)
    no_depth["depth_km"] = None
    with psycopg.connect(TEST_URL) as conn:
        upsert_rows(conn, [no_depth])
    s = repo.stats()
    assert s["total"] == 5
    assert float(s["average_depth_km"]) == 10.0


def test_stats_on_an_empty_table(repo):
    with psycopg.connect(TEST_URL) as conn:
        conn.execute("TRUNCATE earthquakes")
    s = repo.stats()
    assert s["total"] == 0
    assert s["largest_magnitude"] is None
    assert s["average_depth_km"] is None
