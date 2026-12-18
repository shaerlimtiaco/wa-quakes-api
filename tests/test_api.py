"""API tests. They use a fake repository, so no database is needed."""

from datetime import UTC, datetime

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
