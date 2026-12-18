# Washington Earthquakes API

[![ci](https://github.com/shaerlimtiaco/wa-quakes-api/actions/workflows/ci.yml/badge.svg)](https://github.com/shaerlimtiaco/wa-quakes-api/actions/workflows/ci.yml)

A geospatial REST API for recent Washington earthquakes. A loader pulls events from the USGS earthquake service into **PostGIS**, and a **FastAPI** service answers spatial questions like *"which earthquakes happened within 50 km of downtown Seattle?"*, returning **GeoJSON** that web maps can display directly. Everything runs in **Docker**.

```
USGS earthquake service ──> quakes-load ──> PostGIS (Docker) <── FastAPI (Docker) <── browser / web map
```

## Endpoints

| Endpoint | Returns |
|---|---|
| `GET /health` | API status and how many earthquakes are loaded |
| `GET /earthquakes/near?lat=&lon=&km=&min_mag=&limit=` | Earthquakes within `km` of a point, nearest first, as a GeoJSON FeatureCollection |
| `GET /earthquakes/{id}` | One earthquake by its USGS id, as a GeoJSON Feature (404 if not found) |
| `GET /docs` | Interactive API documentation |

Example: `/earthquakes/near?lat=47.608&lon=-122.335&km=50` returned 31 earthquakes in the last 30 days within 50 km of downtown Seattle, the closest a M1.6 near Burien.

Inputs are validated: latitude -90 to 90, longitude -180 to 180, radius above 0 and up to 500 km, limit 1 to 500. Invalid requests get a `422` with an explanation.

## Run it

Requires Docker Desktop.

```
copy .env.example .env        # then set POSTGRES_PASSWORD in .env
docker compose up --build -d  # builds the API image, starts PostGIS and the API
docker compose run --rm api quakes-load   # loads the last 30 days from USGS
```

Then open http://127.0.0.1:8000/docs.

## How it's built

- **PostGIS table** with a `geography(Point, 4326)` column, so distances are true meters on the Earth's surface, and a **GIST spatial index** so radius searches skip faraway rows.
- **Idempotent loader**: an upsert (`ON CONFLICT DO UPDATE`) means reruns update events instead of duplicating them. Each run reconciles the rows it loaded against the table and reports `MATCH` or `MISMATCH`.
- **Repository pattern and dependency injection**: all SQL lives in `repo.py`; the API receives its repository from `get_repo`, so tests can swap in a fake.
- **Docker**: a slim Python image running as a non-root user, and Docker Compose with a database health check, a private network (the database is not exposed outside it) and a persistent volume.
- **Secrets**: the database password lives only in `.env`, which is excluded from Git and from the Docker image.

## Tests and CI

22 pytest tests:

- **Unit tests (15)**: USGS parsing, plus the API endpoints against a fake repository (GeoJSON shape, input validation, 404s).
- **Integration tests (7)**: the real SQL against a real PostGIS database, using earthquakes placed at known distances from Seattle (0, 10 and 30 km, and Spokane) to check radius filtering, nearest-first order, true-kilometer distances, magnitude filtering and upserts. They run only when `TEST_DATABASE_URL` points to a test-only database.

GitHub Actions runs Ruff (lint and format) and all 22 tests against a PostGIS service container on every push, and builds the Docker image.

## Develop

```
pip install -e ".[dev]"
ruff check src tests
ruff format src tests
pytest
```

## Data

Earthquake events from the USGS Earthquake Hazards Program (FDSN event service), Washington bounding box.
