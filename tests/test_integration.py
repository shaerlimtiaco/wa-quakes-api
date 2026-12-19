"""Integration tests: the real SQL against a real PostGIS database.

They only run when TEST_DATABASE_URL is set (GitHub Actions sets it and starts
a PostGIS container). Point it at a database used only for tests: every test
empties the earthquakes table.
"""

import math
import os
from datetime import UTC, datetime

import psycopg
import pytest

from quakes_api.culverts import INSERT as CULVERT_INSERT
from quakes_api.culverts import parse_culverts
from quakes_api.edges import INSERT as EDGE_INSERT
from quakes_api.edges import parse_edges
from quakes_api.faults import INSERT as FAULT_INSERT
from quakes_api.flood import analyze
from quakes_api.highways import INSERT as ROUTE_INSERT
from quakes_api.highways import parse_routes
from quakes_api.load import ensure_schema, remove_older_than, upsert_rows
from quakes_api.repo import Repo

TEST_URL = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_URL, reason="TEST_DATABASE_URL not set")

SEATTLE = (47.608, -122.335)  # lat, lon


def row(fid, lat, lon, mag=1.0, event_type="earthquake", review_status="reviewed"):
    return {
        "id": fid,
        "magnitude": mag,
        "place": "test",
        "depth_km": 10.0,
        "url": "u",
        "event_type": event_type,
        "review_status": review_status,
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


# ---------------------------------------------------------------------------
# Highways. A made-up route 005 runs due east along latitude 47.5, from
# longitude -122.40 (measure 0) to -122.30 (measure 10), so every 0.01 degree
# of longitude is 1 mile of measure. Its exact middle is measure 5.0.


def load_routes(features):
    rows, _ = parse_routes({"features": features})
    with psycopg.connect(TEST_URL) as conn:
        ensure_schema(conn)
        conn.execute("TRUNCATE highway_routes RESTART IDENTITY")
        with conn.cursor() as cur:
            cur.executemany(ROUTE_INSERT, rows)


def route(route_id, *paths):
    return {"attributes": {"RouteID": route_id}, "geometry": {"paths": list(paths)}}


EAST = [[-122.40, 47.5, 0.0], [-122.35, 47.5, 5.0], [-122.30, 47.5, 10.0]]


def test_locate_on_the_route(repo):
    load_routes([route("005", EAST)])
    (match,) = repo.locate_highway(47.5, -122.35, max_m=300)
    assert match["route_id"] == "005"
    assert match["arm"] == pytest.approx(5.0, abs=0.001)
    assert match["distance_m"] == pytest.approx(0.0, abs=0.5)


def test_locate_beside_the_route(repo):
    # 0.0009 degrees north is about 100 m. The measure is the spot on the route
    # straight across from the point, still 5.0.
    load_routes([route("005", EAST)])
    (match,) = repo.locate_highway(47.5009, -122.35, max_m=300)
    assert match["arm"] == pytest.approx(5.0, abs=0.001)
    assert match["distance_m"] == pytest.approx(100.0, abs=1.0)


def test_locate_too_far_away_finds_nothing(repo):
    load_routes([route("005", EAST)])
    assert repo.locate_highway(47.6, -122.35, max_m=300) == []  # about 11 km north


def test_overlapping_routes_both_come_back(repo):
    # Where two routes share the same road (like I-5 and US 12 in places), both are real answers.
    shared = [[-122.40, 47.5, 20.0], [-122.30, 47.5, 30.0]]
    load_routes([route("005", EAST), route("012", shared)])
    matches = repo.locate_highway(47.5, -122.35, max_m=300)
    assert {m["route_id"]: round(m["arm"], 3) for m in matches} == {"005": 5.0, "012": 25.0}


def test_point_at_a_measure(repo):
    load_routes([route("005", EAST)])
    found = repo.highway_point("005", 2.5)
    assert found["lon"] == pytest.approx(-122.375, abs=1e-6)
    assert found["lat"] == pytest.approx(47.5, abs=1e-6)


def test_round_trip_point_then_locate(repo):
    # Going from a measure to a point and back must return the same measure.
    load_routes([route("005", EAST)])
    found = repo.highway_point("005", 7.25)
    (match,) = repo.locate_highway(found["lat"], found["lon"], max_m=50)
    assert match["arm"] == pytest.approx(7.25, abs=0.001)


def test_route_ids_are_text(repo):
    # "5" is not "005". The API turns what people type into the stored text ID.
    load_routes([route("005", EAST)])
    assert repo.highway_point("5", 2.5) is None
    assert repo.highway_point("005", 2.5) is not None


def test_a_gap_between_route_parts(repo):
    # Two parts with a gap between measures 4 and 6 (routes can be split, like
    # where a highway shares another route's road for a stretch).
    load_routes(
        [
            route(
                "020",
                [[-122.40, 47.5, 0.0], [-122.36, 47.5, 4.0]],
                [[-122.34, 47.5, 6.0], [-122.30, 47.5, 10.0]],
            )
        ]
    )
    assert repo.highway_point("020", 5.0) is None  # in the gap
    assert repo.highway_point("020", 8.0)["lon"] == pytest.approx(-122.32, abs=1e-6)
    assert repo.route_range("020") == {"start_arm": 0.0, "end_arm": 10.0}


def test_highways_layer_is_simplified_lines(repo):
    load_routes([route("005", EAST), route("012", [[-122.4, 47.4, 0.0], [-122.3, 47.4, 9.0]])])
    layer = repo.highway_routes()
    assert [r["route_id"] for r in layer] == ["005", "012"]
    assert layer[0]["geometry"]["type"] in ("MultiLineString", "LineString")


# ---------------------------------------------------------------------------
# Culverts: located on their RECORDED route only, within 1,000 feet (304.8 m).


def load_culverts(*points):
    features = [
        {
            "attributes": {"Site_Num": site, "Road_Name": road, "MilePost_Meas": 5.2},
            "geometry": {"x": lon, "y": lat},
        }
        for site, road, lat, lon in points
    ]
    rows, _ = parse_culverts({"features": features})
    with psycopg.connect(TEST_URL) as conn:
        ensure_schema(conn)
        conn.execute("TRUNCATE culverts")
        with conn.cursor() as cur:
            cur.executemany(CULVERT_INSERT, rows)


def test_culverts_located_on_their_recorded_route(repo):
    # Route 005 runs along latitude 47.5 (measure 0 to 10). Route 099 runs 2.2 km north.
    load_routes([route("005", EAST), route("099", [[-122.40, 47.52, 0.0], [-122.30, 47.52, 10.0]])])
    load_culverts(
        ("on_i5", "I-5", 47.5009, -122.35),  # 100 m from I-5
        ("says_sr99", "SR 99", 47.5009, -122.35),  # same spot, but recorded on SR 99
        ("too_far", "I-5", 47.5036, -122.35),  # 400 m from I-5: beyond 1,000 ft
        ("no_road", None, 47.5, -122.35),
    )
    found = {c["site_num"]: c for c in repo.culverts()}
    assert found["on_i5"]["route_id"] == "005"
    assert found["on_i5"]["arm"] == pytest.approx(5.0, abs=0.001)
    assert found["on_i5"]["distance_m"] == pytest.approx(100.0, abs=1.0)
    # Never snapped to the nearest route when the record names a different one.
    assert found["says_sr99"]["arm"] is None
    assert found["too_far"]["arm"] is None
    assert found["no_road"]["arm"] is None
    assert len(found) == 4  # unlocated barriers still come back, so none silently disappear


def test_measure_on_a_diagonal_route_is_read_in_meters(repo):
    # A route running northeast for 1,414 m (measure 0 to 10), and a point 200 m off
    # its midpoint at a right angle. The true measure is 5.0. Reading the measure in
    # longitude/latitude degrees gives about 4.48, because a degree of longitude is
    # only about two-thirds as long as a degree of latitude at this latitude.
    # East-west test routes can't catch this: their right angles survive in degrees.
    diagonal = [
        [-122.33621348241662, 47.49151267689914, 0.0],
        [-122.32282302509859, 47.50043241617288, 10.0],
    ]
    load_routes([route("005", diagonal)])
    (match,) = repo.locate_highway(47.4972561292135, -122.33138016681501, max_m=300)
    assert match["arm"] == pytest.approx(5.0, abs=0.005)
    assert match["distance_m"] == pytest.approx(200.0, abs=1.0)
    load_culverts(("diag", "I-5", 47.4972561292135, -122.33138016681501))
    (culvert,) = repo.culverts()
    assert culvert["arm"] == pytest.approx(5.0, abs=0.005)


# ---------------------------------------------------------------------------
# Flood exposure, in State Plane feet (EPSG:2927). A square city 10,000 ft on a side.
# The 100-year zone covers its west half (x up to 1,005,000). The 500-year zone covers
# x 1,004,000 to 1,008,000, overlapping the 100-year zone for 1,000 ft.

SQUARE = "MULTIPOLYGON(((1000000 1000000, 1010000 1000000, 1010000 1010000, 1000000 1010000, 1000000 1000000)))"  # noqa: E501


def box(x1, x2):
    return f"MULTIPOLYGON((({x1} 995000, {x2} 995000, {x2} 1015000, {x1} 1015000, {x1} 995000)))"


@pytest.fixture
def flood_repo(repo):
    with psycopg.connect(TEST_URL) as conn:
        conn.execute(
            "TRUNCATE cities, flood_zones, buildings, city_flood_exposure RESTART IDENTITY"
        )
        conn.execute("INSERT INTO cities VALUES ('Square', ST_GeomFromText(%s, 2927))", [SQUARE])
        zones = [
            ("AE", None, 1, "100-year", box(990000, 1005000)),
            ("X", "0.2 PCT ANNUAL CHANCE FLOOD HAZARD", 2, "500-year", box(1004000, 1008000)),
        ]
        for z in zones:
            conn.execute(
                "INSERT INTO flood_zones (fld_zone, zone_subty, priority, risk, geom)"
                " VALUES (%s, %s, %s, %s, ST_GeomFromText(%s, 2927))",
                z,
            )
        for x in (1001000, 1004500, 1006000, 1009000, 1020000):
            conn.execute(
                "INSERT INTO buildings (geom) VALUES (ST_SetSRID(ST_MakePoint(%s, 1005000), 2927))",
                [x],
            )
        analyze(conn)
    return repo


def lonlat(conn, x, y):
    return conn.execute(
        "SELECT ST_X(p), ST_Y(p) FROM (SELECT ST_Transform(ST_SetSRID(ST_MakePoint(%s, %s), 2927),"
        " 4326) AS p) t",
        [x, y],
    ).fetchone()


def test_exposure_known_answers(flood_repo):
    (city,) = flood_repo.city_exposure()
    # 100-year only, both (100-year wins), 500-year only, no zone, outside the city.
    assert (city["year_100"], city["year_500"], city["levee"]) == (2, 1, 0)
    assert city["total"] == 3
    assert city["all_buildings"] == 4  # the building outside the city isn't counted
    assert city["city_sqmi"] == pytest.approx(100_000_000 / 27_878_400)
    assert city["sqmi_100"] / city["city_sqmi"] == pytest.approx(0.5)  # west half
    assert city["sqmi_500"] / city["city_sqmi"] == pytest.approx(0.4)  # 4,000 ft strip


def test_flood_at_a_point(flood_repo):
    with psycopg.connect(TEST_URL) as conn:
        in_both = lonlat(conn, 1004500, 1005000)
        dry = lonlat(conn, 1009000, 1005000)
    found = flood_repo.flood_at(in_both[1], in_both[0])
    assert found["risk"] == "100-year"  # the highest risk wins where zones overlap
    assert found["city"] == "Square"
    assert flood_repo.flood_at(dry[1], dry[0])["risk"] is None


def test_flood_zones_near_are_clipped_to_the_circle(flood_repo):
    with psycopg.connect(TEST_URL) as conn:
        lon, lat = lonlat(conn, 1001000, 1005000)
    zones = flood_repo.flood_zones_near(
        lat, lon, km=0.5
    )  # 1,640 ft: the 500-year zone is 3,000 ft away
    assert [z["risk"] for z in zones] == ["100-year"]
    assert zones[0]["geometry"]["type"] in ("Polygon", "MultiPolygon")


def test_buildings_load_reads_the_box_and_reuses_saved_points(repo, tmp_path, monkeypatch):
    # Two buildings inside the cities' box and one outside it. The first load reads the
    # file and saves the points; the second reuses them (the slow file is not needed).
    import json

    from quakes_api.flood import load_buildings

    def square(lon, lat, d=0.0005):
        return [[[lon, lat], [lon + d, lat], [lon + d, lat + d], [lon, lat + d], [lon, lat]]]

    city = {
        "type": "Feature",
        "properties": {"NAME": "Test"},
        "geometry": {"type": "Polygon", "coordinates": square(-122.40, 47.40, 0.1)},
    }
    (tmp_path / "cities.geojson").write_text(
        json.dumps({"type": "FeatureCollection", "features": [city]})
    )
    buildings = [
        {
            "type": "Feature",
            "properties": {},
            "geometry": {"type": "Polygon", "coordinates": square(lon, lat)},
        }
        for lon, lat in [(-122.35, 47.45), (-122.32, 47.42), (-121.0, 46.0)]
    ]
    path = tmp_path / "Washington.geojson"
    path.write_text(json.dumps({"type": "FeatureCollection", "features": buildings}))
    monkeypatch.setenv("DATABASE_URL", TEST_URL)

    load_buildings(path, tmp_path / "cities.geojson")
    with psycopg.connect(TEST_URL) as conn:
        assert conn.execute("SELECT count(*) FROM buildings").fetchone()[0] == 2
    assert (tmp_path / "building_points_2927.csv").exists()

    path.unlink()  # the saved points are enough now
    load_buildings(path, tmp_path / "cities.geojson")
    with psycopg.connect(TEST_URL) as conn:
        assert conn.execute("SELECT count(*) FROM buildings").fetchone()[0] == 2


def ring_area(ring):
    # Shoelace formula in longitude/latitude: negative means clockwise.
    return sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(ring, ring[1:], strict=False)) / 2


def test_flood_zone_rings_face_the_way_the_map_expects(flood_repo):
    # A zone with a hole, written the other way round (outer counterclockwise, hole
    # clockwise). The map draws outer rings clockwise and holes counterclockwise; the
    # other way round, it fills the hole in.
    with psycopg.connect(TEST_URL) as conn:
        conn.execute("TRUNCATE flood_zones RESTART IDENTITY")
        conn.execute(
            "INSERT INTO flood_zones (fld_zone, zone_subty, priority, risk, geom) VALUES"
            " ('AE', NULL, 1, '100-year', ST_GeomFromText('MULTIPOLYGON(("
            "(1000000 1000000, 1004000 1000000, 1004000 1004000, 1000000 1004000, 1000000 1000000),"
            "(1001000 1001000, 1001000 1003000, 1003000 1003000, 1003000 1001000,"
            " 1001000 1001000)))', 2927))"
        )
        lon, lat = lonlat(conn, 1002000, 1002000)
    (zone,) = flood_repo.flood_zones_near(lat, lon, km=3)
    polygons = zone["geometry"]["coordinates"]
    if zone["geometry"]["type"] == "Polygon":
        polygons = [polygons]
    outer, hole = polygons[0]
    assert ring_area(outer) < 0  # clockwise
    assert ring_area(hole) > 0  # counterclockwise
    assert flood_repo.flood_at(lat, lon)["risk"] is None  # the hole itself is dry


# ---------------------------------------------------------------------------
# Only real earthquakes count, and earthquakes near cities.


def test_blasts_explosions_and_deleted_events_are_not_counted(repo):
    # The four test earthquakes, plus a quarry blast and a deleted event right in
    # downtown Seattle. Only the earthquakes may show up anywhere.
    with psycopg.connect(TEST_URL) as conn:
        upsert_rows(
            conn,
            [
                row("blast", 47.608, -122.335, mag=1.9, event_type="quarry blast"),
                row("gone", 47.608, -122.335, mag=4.0, review_status="deleted"),
            ],
        )
    assert repo.count() == 4
    assert repo.stats()["largest_magnitude"] == 3.0  # not the deleted 4.0
    assert {q["id"] for q in repo.near(47.608, -122.335, km=1)} == {"here"}
    assert repo.get("blast")["event_type"] == "quarry blast"  # still findable by its id


def haversine_mi(lat1, lon1, lat2, lon2):
    # An independent distance formula, so the test doesn't just repeat the SQL.
    r = 6371.0088 / 1.609344
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


CITY_CENTERS = {
    "Seattle": (47.6062, -122.3321), "Tacoma": (47.2529, -122.4443),
    "Federal Way": (47.3223, -122.3126), "Kent": (47.3809, -122.2348),
    "Auburn": (47.3073, -122.2285), "Renton": (47.4829, -122.2171),
    "Tukwila": (47.4740, -122.2610), "SeaTac": (47.4436, -122.3016),
    "Burien": (47.4704, -122.3468), "Des Moines": (47.4018, -122.3243),
    "Fife": (47.2393, -122.3571), "Milton": (47.2482, -122.3132),
    "Puyallup": (47.1854, -122.2929), "Lakewood": (47.1718, -122.5185),
}  # fmt: skip


def test_earthquakes_near_cities_known_answers(repo):
    # One earthquake at Kent's center, a quarry blast there too, and one in Spokane.
    with psycopg.connect(TEST_URL) as conn:
        conn.execute("TRUNCATE earthquakes")
        upsert_rows(
            conn,
            [
                row("kent", 47.3809, -122.2348, mag=2.2),
                row("kent_blast", 47.3809, -122.2348, mag=1.5, event_type="quarry blast"),
                row("spokane", 47.658, -117.426, mag=3.0),
            ],
        )
    rows, totals = repo.city_earthquakes(miles=10)
    expected = {
        name for name, (lat, lon) in CITY_CENTERS.items()
        if haversine_mi(lat, lon, 47.3809, -122.2348) <= 10
    }  # fmt: skip
    got = {r["name"]: r["earthquakes"] for r in rows}
    assert len(got) == 14  # every city, including those with none
    assert {name for name, n in got.items() if n} == expected
    assert all(n in (0, 1) for n in got.values())  # the blast never counts
    assert totals["distinct_earthquakes"] == 1  # one earthquake...
    assert totals["city_earthquake_pairs"] == len(expected)  # ...near several cities
    assert totals["max_distance_mi"] <= 10


def test_events_older_than_the_window_are_removed(repo):
    # The four test earthquakes happened on Dec 1. One more from Nov 18 is outside a
    # window that starts Nov 19 and must go; events on the window's first day stay.
    with psycopg.connect(TEST_URL) as conn:
        old = row("old", 47.6, -122.3)
        old["occurred_at"] = datetime(2026, 11, 18, 23, 59, tzinfo=UTC)
        edge = row("edge", 47.6, -122.3)
        edge["occurred_at"] = datetime(2026, 11, 19, 0, 0, tzinfo=UTC)
        upsert_rows(conn, [old, edge])
        removed = remove_older_than(conn, datetime(2026, 11, 19, tzinfo=UTC))
    assert removed == 1
    assert repo.get("old") is None
    assert repo.get("edge") is not None
    assert repo.count() == 5  # the four test earthquakes plus "edge"
