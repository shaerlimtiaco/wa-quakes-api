"""API tests. They use a fake repository, so no database is needed."""

from datetime import UTC, datetime
from decimal import Decimal

import psycopg
import pytest
from fastapi.testclient import TestClient

from quakes_api.app import app, get_repo

QUAKE = {
    "id": "uw123",
    "magnitude": 1.6,
    "place": "2 km WNW of Burien, Washington",
    "occurred_at": datetime(2026, 12, 1, 8, 30, tzinfo=UTC),
    "depth_km": 21.4,
    "url": "https://earthquake.usgs.gov/earthquakes/eventpage/uw123",
    "lon": -122.37,
    "lat": 47.47,
}


FAULT = {
    "id": 1,
    "fault_id": "570",
    "fault_name": "Seattle fault zone",
    "section_name": None,
    "line_type": "Well constrained",
    "age": "<15,000",
    "slip_rate": "Between 0.2 and 1.0 mm/yr",
    "slip_sense": "Thrust",
    "fault_class": "A",
    "fault_url": "https://earthquake.usgs.gov/",
    "geometry": {"type": "MultiLineString", "coordinates": [[[-122.6, 47.58], [-122.2, 47.57]]]},
}


class FakeRepo:
    """Stands in for the database and remembers what it was asked."""

    def __init__(self):
        self.last_near = None

    def count(self):
        return 1

    def near(self, lat, lon, km, min_mag=None, limit=50):
        self.last_near = (lat, lon, km, min_mag, limit)
        return [{**QUAKE, "distance_km": 15.234}]

    def get(self, quake_id):
        return QUAKE if quake_id == "uw123" else None

    def faults_near(self, lat, lon, km, limit=200):
        return [{**FAULT, "distance_km": 4.567}]

    def locate_highway(self, lat, lon, max_m):
        self.last_locate = (lat, lon, max_m)
        return [
            {"route_id": "005", "arm": 165.43219, "distance_m": 12.345},
            {"route_id": "090", "arm": 2.10001, "distance_m": 140.0},
        ]

    def highway_point(self, route_id, arm):
        self.last_point = (route_id, arm)
        if route_id == "005" and 0 <= arm <= 276.56:
            return {"lon": -122.33, "lat": 47.61}
        return None

    def route_range(self, route_id):
        return {"start_arm": 0.0, "end_arm": 276.56} if route_id == "005" else None

    def highway_routes(self):
        return [{"route_id": "005", "geometry": {"type": "MultiLineString", "coordinates": []}}]

    def culverts(self):
        base = {
            "road_name": "SR 167",
            "stream_name": "Mill Cr",
            "county": "King",
            "percent_passable": "0",
            "lineal_gain_m": 1200.0,
            "recorded_route_id": "167",
            "srmp": 15.5,
            "lon": -122.25,
            "lat": 47.35,
        }
        return [
            {**base, "site_num": "1", "route_id": "167", "arm": 15.31234, "distance_m": 22.26},
            {**base, "site_num": "2", "route_id": None, "arm": None, "distance_m": None},
        ]

    def flood_at(self, lat, lon):
        if lat > 47.4:
            return {"risk": "100-year", "fld_zone": "AE", "zone_subty": "FLOODWAY", "city": "Kent"}
        return {"risk": None, "fld_zone": None, "zone_subty": None, "city": None}

    def flood_zones_near(self, lat, lon, km, limit=400):
        self.last_zones = (lat, lon, km)
        return [
            {
                "id": 7,
                "risk": "500-year",
                "fld_zone": "X",
                "zone_subty": "0.2 PCT ANNUAL CHANCE FLOOD HAZARD",
                "geometry": {"type": "Polygon", "coordinates": []},
            }
        ]

    def city_exposure(self):
        return [
            {
                "name": "Kent",
                "year_100": 502,
                "year_500": 36,
                "levee": 762,
                "total": 1300,
                "all_buildings": 33386,
                "city_sqmi": 34.4213,
                "sqmi_100": 3.03,
                "sqmi_500": 0.12,
                "sqmi_levee": 1.52,
                "geometry": {"type": "MultiPolygon", "coordinates": []},
            }
        ]

    def city_earthquakes(self, miles):
        self.last_miles = miles
        rows = [
            {"name": "Kent", "county": "King", "earthquakes": 5, "strongest_magnitude": 3.41,
             "most_recent_at": datetime(2026, 12, 12, 8, 0, tzinfo=UTC)},
            {"name": "Lakewood", "county": "Pierce", "earthquakes": 0, "strongest_magnitude": None,
             "most_recent_at": None},
        ]  # fmt: skip
        totals = {"distinct_earthquakes": 5, "city_earthquake_pairs": 37, "max_distance_mi": 9.871}
        return rows, totals

    def stats(self):
        return {"total": 166, "largest_magnitude": 3.1, "average_depth_km": Decimal("14.8")}

    def magnetic_edges(self):
        return [
            {
                "edge_id": 6,
                "length_km": 22.3,
                "mean_gradient_nt_per_km": 235.0,
                "method": "tilt",
                "geometry": {
                    "type": "LineString",
                    "coordinates": [[-122.8, 47.59], [-122.6, 47.59]],
                },
                "nearest_fault": "Seattle fault zone",
                "min_km": 0.1234,
                "avg_km": 0.876,
            }
        ]


@pytest.fixture
def client_and_repo():
    fake = FakeRepo()
    app.dependency_overrides[get_repo] = lambda: fake
    yield TestClient(app), fake
    app.dependency_overrides.clear()


def test_health(client_and_repo):
    client, _ = client_and_repo
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "earthquakes": 1}


def test_near_returns_geojson(client_and_repo):
    client, _ = client_and_repo
    r = client.get("/earthquakes/near", params={"lat": 47.608, "lon": -122.335, "km": 50})
    body = r.json()
    assert r.status_code == 200
    assert body["type"] == "FeatureCollection"
    assert body["count"] == 1
    feat = body["features"][0]
    assert feat["geometry"] == {"type": "Point", "coordinates": [-122.37, 47.47]}
    assert feat["properties"]["distance_km"] == 15.23
    assert feat["properties"]["occurred_at"] == "2026-12-01T08:30:00+00:00"


def test_near_passes_options_through(client_and_repo):
    client, fake = client_and_repo
    client.get(
        "/earthquakes/near", params={"lat": 47, "lon": -122, "km": 10, "min_mag": 2, "limit": 5}
    )
    assert fake.last_near == (47.0, -122.0, 10.0, 2.0, 5)


@pytest.mark.parametrize(
    "params",
    [
        {"lat": 200, "lon": -122},  # latitude out of range
        {"lat": 47, "lon": -122, "km": 0},  # radius must be > 0
        {"lat": 47, "lon": -122, "km": 9999},  # radius too large
        {"lon": -122},  # latitude missing
        {"lat": "seattle", "lon": -122},  # not a number
    ],
)
def test_near_rejects_bad_input(client_and_repo, params):
    client, _ = client_and_repo
    assert client.get("/earthquakes/near", params=params).status_code == 422


def test_one_earthquake(client_and_repo):
    client, _ = client_and_repo
    r = client.get("/earthquakes/uw123")
    assert r.status_code == 200
    assert r.json()["properties"]["place"].startswith("2 km WNW of Burien")


def test_unknown_earthquake_is_404(client_and_repo):
    client, _ = client_and_repo
    r = client.get("/earthquakes/nope")
    assert r.status_code == 404


def test_cors_allows_the_web_map(client_and_repo):
    client, _ = client_and_repo
    r = client.get("/health", headers={"Origin": "http://localhost:5500"})
    assert r.headers["access-control-allow-origin"] == "http://localhost:5500"


def test_cors_blocks_unknown_sites(client_and_repo):
    client, _ = client_and_repo
    r = client.get("/health", headers={"Origin": "https://some-other-site.example"})
    assert "access-control-allow-origin" not in r.headers


def test_faults_near_returns_geojson_lines(client_and_repo):
    client, _ = client_and_repo
    r = client.get("/faults/near", params={"lat": 47.608, "lon": -122.335, "km": 10})
    body = r.json()
    assert r.status_code == 200
    assert body["count"] == 1
    feat = body["features"][0]
    assert feat["geometry"]["type"] == "MultiLineString"
    assert feat["properties"]["fault_name"] == "Seattle fault zone"
    assert feat["properties"]["distance_km"] == 4.57
    assert "geometry" not in feat["properties"]


def test_faults_near_rejects_bad_radius(client_and_repo):
    client, _ = client_and_repo
    r = client.get("/faults/near", params={"lat": 47.6, "lon": -122.3, "km": 0})
    assert r.status_code == 422


def test_magnetic_edges(client_and_repo):
    client, _ = client_and_repo
    body = client.get("/magnetic-edges").json()
    assert body["count"] == 1
    props = body["features"][0]["properties"]
    assert props["nearest_fault"] == "Seattle fault zone"
    assert props["min_km"] == 0.12
    assert props["avg_km"] == 0.88
    assert body["features"][0]["geometry"]["type"] == "LineString"


class BrokenRepo(FakeRepo):
    """A repository whose database calls fail the ways a real one can."""

    def __init__(self, error):
        super().__init__()
        self.error = error

    def near(self, *args, **kwargs):
        raise self.error

    def magnetic_edges(self):
        raise self.error


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (psycopg.errors.UndefinedTable("relation does not exist"), "hasn't been loaded"),
        (psycopg.OperationalError("connection refused"), "isn't reachable"),
    ],
)
def test_database_problems_become_clear_503s(error, message):
    app.dependency_overrides[get_repo] = lambda: BrokenRepo(error)
    try:
        client = TestClient(app)
        r = client.get("/magnetic-edges", headers={"Origin": "http://localhost:5500"})
        assert r.status_code == 503
        assert message in r.json()["detail"]
        # The browser can read this error because the CORS header is still there.
        assert r.headers["access-control-allow-origin"] == "http://localhost:5500"
    finally:
        app.dependency_overrides.clear()


def test_stats(client_and_repo):
    client, _ = client_and_repo
    r = client.get("/earthquakes/stats")
    assert r.status_code == 200
    assert r.json() == {"total": 166, "largest_magnitude": 3.1, "average_depth_km": 14.8}


def test_stats_is_not_mistaken_for_an_earthquake_id(client_and_repo):
    # "/earthquakes/stats" must reach the stats endpoint, not "/earthquakes/{quake_id}"
    # looking for an earthquake whose id is "stats" (which would be a 404).
    client, _ = client_and_repo
    assert client.get("/earthquakes/stats").status_code == 200


def test_locate_highway(client_and_repo):
    client, fake = client_and_repo
    r = client.get("/highways/locate", params={"lat": 47.61, "lon": -122.33})
    assert r.status_code == 200
    body = r.json()
    assert fake.last_locate == (47.61, -122.33, 300)  # default search distance
    assert body["measure"] == "ARM (accumulated route miles)"
    assert body["matches"][0] == {
        "route_id": "005",
        "route": "Route 5",
        "arm": 165.432,
        "distance_m": 12.3,
    }
    assert body["count"] == 2


def test_locate_rejects_a_huge_search_distance(client_and_repo):
    client, _ = client_and_repo
    r = client.get("/highways/locate", params={"lat": 47.6, "lon": -122.3, "max_m": 50000})
    assert r.status_code == 422


@pytest.mark.parametrize("typed", ["5", "005", "I-5", "i5", "SR 5", "US-5"])
def test_route_numbers_are_normalized_to_text_ids(client_and_repo, typed):
    # Route IDs are text with leading zeros. "5" as a number would never match "005".
    client, fake = client_and_repo
    r = client.get("/highways/point", params={"route": typed, "arm": 165.4})
    assert r.status_code == 200
    assert fake.last_point == ("005", 165.4)
    assert r.json()["geometry"]["coordinates"] == [-122.33, 47.61]


def test_point_rejects_a_route_that_isnt_a_number(client_and_repo):
    client, _ = client_and_repo
    r = client.get("/highways/point", params={"route": "Main St", "arm": 1})
    assert r.status_code == 422


def test_point_outside_the_route_says_the_valid_range(client_and_repo):
    client, _ = client_and_repo
    r = client.get("/highways/point", params={"route": "5", "arm": 300})
    assert r.status_code == 404
    assert "0.00 to 276.56" in r.json()["detail"]


def test_point_on_an_unknown_route(client_and_repo):
    client, _ = client_and_repo
    r = client.get("/highways/point", params={"route": "999", "arm": 1})
    assert r.status_code == 404
    assert "No state route 999" in r.json()["detail"]


def test_highways_layer(client_and_repo):
    client, _ = client_and_repo
    r = client.get("/highways")
    assert r.status_code == 200
    assert r.json()["features"][0]["properties"] == {"route_id": "005", "route": "Route 5"}


def test_culverts(client_and_repo):
    client, _ = client_and_repo
    body = client.get("/culverts").json()
    assert body["count"] == 2
    assert body["located"] == 1
    located, not_located = (f["properties"] for f in body["features"])
    assert located["arm"] == 15.312
    assert located["distance_m"] == 22.3
    assert located["srmp_minus_arm"] == 0.19  # 15.5 - 15.312: posted milepost vs ARM
    assert not_located["located"] is False
    assert not_located["arm"] is None
    assert body["features"][0]["geometry"] == {"type": "Point", "coordinates": [-122.25, 47.35]}


def test_flood_at_in_a_zone(client_and_repo):
    client, _ = client_and_repo
    body = client.get("/flood/at", params={"lat": 47.38, "lon": -122.23}).json()
    assert body["in_flood_zone"] is False
    body = client.get("/flood/at", params={"lat": 47.41, "lon": -122.23}).json()
    assert body["in_flood_zone"] is True
    assert body["risk"] == "100-year"
    assert body["city"] == "Kent"


def test_flood_zones_radius_is_limited(client_and_repo):
    client, fake = client_and_repo
    r = client.get("/flood/zones", params={"lat": 47.4, "lon": -122.2})
    assert r.status_code == 200
    assert fake.last_zones == (47.4, -122.2, 1.5)  # default radius
    assert r.json()["features"][0]["properties"]["risk"] == "500-year"
    too_big = client.get("/flood/zones", params={"lat": 47.4, "lon": -122.2, "km": 10})
    assert too_big.status_code == 422


def test_flood_cities_percentages(client_and_repo):
    client, _ = client_and_repo
    (kent,) = (f["properties"] for f in client.get("/flood/cities").json()["features"])
    assert kent["buildings_exposed"] == 1300
    assert kent["pct_buildings_exposed"] == 3.9  # 1,300 of 33,386, as published
    assert kent["pct_land_100_year"] == 8.8
    assert kent["pct_land_levee"] == 4.4


def test_city_earthquakes(client_and_repo):
    client, fake = client_and_repo
    body = client.get("/cities/earthquakes").json()
    assert fake.last_miles == 10  # the dbt project's definition of "near"
    assert body["distinct_earthquakes"] == 5
    assert body["city_earthquake_pairs"] == 37
    assert body["farthest_pair_mi"] == 9.87
    kent, lakewood = body["cities"]
    assert kent["most_recent_at"] == "2026-12-12T08:00:00+00:00"
    assert lakewood == {"city": "Lakewood", "county": "Pierce", "earthquakes": 0,
                        "strongest_magnitude": None, "most_recent_at": None}  # fmt: skip


def test_city_earthquakes_distance_is_limited(client_and_repo):
    client, _ = client_and_repo
    assert client.get("/cities/earthquakes", params={"miles": 500}).status_code == 422
