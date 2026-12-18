# Washington Earthquakes API

[![ci](https://github.com/shaerlimtiaco/wa-quakes-api/actions/workflows/ci.yml/badge.svg)](https://github.com/shaerlimtiaco/wa-quakes-api/actions/workflows/ci.yml)

A geospatial REST API and web map for Washington earthquakes, mapped faults, magnetic edges and state highways. Loaders bring three datasets into **PostGIS**, a **FastAPI** service answers spatial questions and returns **GeoJSON**, and a web map built with the **ArcGIS Maps SDK for JavaScript** displays the results. Everything runs in **Docker**.

```
USGS earthquakes ────────> quakes-load  ──┐
USGS Quaternary faults ──> quakes-faults ─┼─> PostGIS <── FastAPI <── web map / any client
1973 magnetic edges ─────> quakes-edges ──┤   (Neon)      (Render)    (GitHub Pages)
WSDOT highway LRS ───────> quakes-highways┘
```

**Live:** [web map](https://shaerlimtiaco.github.io/wa-quakes-api/) · [API documentation](https://wa-quakes-api.onrender.com/docs) · [earthquake stats](https://wa-quakes-api.onrender.com/earthquakes/stats)

The API runs on a free server that sleeps when idle, so the first visit can take up to a minute while it wakes up. The map says so while it waits.

The magnetic edges come from my companion project, [puget-aeromag](https://github.com/shaerlimtiaco/puget-aeromag), which processes a 1973 aeromagnetic survey of Puget Sound.

## What it found

Strong magnetic edges traced from the 1973 survey line up with the mapped Seattle fault zone:

| Edge | Length | Average distance to Seattle fault zone strands |
|---|---|---|
| 3 | 22.3 km | 0.85 km |
| 6 | 18.0 km | 0.44 km |

Other edges sit along the Tacoma fault and the Hood Canal fault zone, about 1.5 km or closer on average.

This is a **validation, not a discovery**. USGS scientists used aeromagnetic data to map the Seattle fault zone (Blakely and others, 2002, *GSA Bulletin*). Working independently from the raw 1973 survey, this project reproduces the published fault location to within about 1 km.

## Endpoints

| Endpoint | Returns |
|---|---|
| `GET /health` | API status and how many earthquakes are loaded |
| `GET /earthquakes/stats` | Total earthquakes, largest magnitude and average depth |
| `GET /earthquakes/near?lat=&lon=&km=&min_mag=&limit=` | Earthquakes within `km` of a point, nearest first |
| `GET /earthquakes/{id}` | One earthquake by its USGS id (404 if not found) |
| `GET /faults/near?lat=&lon=&km=&limit=` | Mapped fault sections within `km` of a point, nearest first |
| `GET /highways/locate?lat=&lon=&max_m=` | State routes near a point and the route measure (ARM) at that spot, closest first |
| `GET /highways/point?route=&arm=` | The map location of a route and measure, e.g. `route=I-5&arm=165` |
| `GET /highways` | Every mainline state route, simplified for drawing |
| `GET /magnetic-edges` | Each magnetic edge with its nearest fault, closest approach and average distance |
| `GET /docs` | Interactive API documentation |

Inputs are validated (latitude, longitude, radius and limit ranges), and bad requests get a `422` that explains the problem. If a dataset hasn't been loaded or the database is unreachable, the API answers `503` with a plain-language message instead of crashing.

## Run it

Requires Docker Desktop. On Windows (Command Prompt):

```
copy .env.example .env
docker compose up --build -d
docker compose run --rm api quakes-load
docker compose run --rm -v "%cd%\data:/data" api quakes-faults load /data/qfaults/SHP/Qfaults_US_Database.shp
docker compose run --rm -v "%cd%\data:/data" api quakes-edges load /data/magnetic_edges.geojson
docker compose run --rm api quakes-highways load
```

Set `POSTGRES_PASSWORD` in `.env` before starting. The fault and edge files go in `data/`, which is kept out of Git. Then open http://127.0.0.1:8000/docs.

To see the web map, serve the `web` folder and open http://localhost:5500:

```
cd web
python -m http.server 5500
```

Click anywhere on the map to see nearby earthquakes and faults.

## Deployment

| Piece | Where it runs | How it updates |
|---|---|---|
| PostGIS database | Neon (serverless Postgres, US West) | Loaders run against it; each reports `MATCH` or `MISMATCH` |
| FastAPI service | Render, built from the same Dockerfile used locally | Redeploys on every push to `main`; health check on `/health` |
| Web map | GitHub Pages | The `pages` workflow publishes `web/` when it changes |

The database connection string is stored only in Render's environment settings, never in the repository. The web map picks its API automatically: the local one on `localhost`, the Render one when published. If the API is asleep, it shows a "waking up" message and retries before reporting an error.

After deploying, the online system was checked against the local one: the earthquake stats (166 events, largest M3.41, average depth 10.7 km), fault and edge counts (2,779 and 18), and the Seattle fault distances (0.85 and 0.44 km) matched in all three places: the local database, Neon and the live API.

## Linear referencing

Highways are located with WSDOT's State Route LRS, the same route system used in Esri Roads and Highways workflows. Each route keeps WSDOT's measures (M values) at every vertex, so the API answers both directions:

- **Point → route and measure**: `ST_InterpolatePoint` reads the measure at the spot on the route closest to the point. Where two routes share a road, both come back.
- **Route and measure → point**: `ST_LocateAlong` finds the spot on the map. A measure outside the route, or in a gap between route parts, gets a `404` that gives the route's valid range.

The measures are **accumulated route miles (ARM)**, not posted mileposts (SRMP). My earlier [highway LRS project](https://github.com/shaerlimtiaco/wa-highway-lrs) found this from a constant offset between WSDOT's recorded mileposts and the located measures. Route IDs are stored as text (`005`, not `5`), and the API turns what people type (`5`, `I-5`, `SR 99`) into that form.

## How it's built

- **PostGIS** `geography` columns, so distances are true kilometers on the Earth's surface, with **GIST spatial indexes**. Nearest-first searches use the `<->` operator.
- **Loaders that check themselves**: the earthquake loader upserts (`ON CONFLICT DO UPDATE`), so reruns never duplicate events. The fault and edge loaders replace their tables in one transaction. Each loader compares what it loaded with what's in the table and reports `MATCH` or `MISMATCH`.
- **Migrations**: numbered SQL files run in order at startup, so a missing table is recreated automatically.
- **Repository pattern and dependency injection**: all SQL lives in `repo.py`, and tests swap in a fake repository.
- **Docker**: a slim Python image running as a non-root user. Compose adds a database health check, a private network and a persistent volume.
- **Secrets**: the database password lives only in `.env`, which is excluded from Git and the Docker image.

## How the results were checked

Every result above was confirmed more than one way:

- **Known-answer tests**: test data is placed at known distances (earthquakes 0, 10 and 30 km from Seattle; a magnetic edge exactly 1 km from a fault), so the right answer is known before the code runs.
- **Edge cases**: missing depths, empty tables, a fault strand that *crosses* an edge rather than following it, overlapping highway routes, gaps between route parts, and route IDs typed as numbers.
- **Round trips**: a route measure turned into a point and back returns the same measure.
- **Proof that tests can fail**: the crossing-strand test was run against a deliberately wrong method and failed (3.93 km instead of about 1 km). The highway tests failed when the measure was swapped for the fraction along the line (0.5 instead of 5.0), and when route IDs lost their leading zeros.
- **Independent checks**: API results were compared with direct database queries, locally and after deployment.
- **Artifact removal**: magnetic edges hugging the edge of the survey data were removed (5 of 23). The Seattle, Tacoma and Hood Canal matches were rechecked afterward and still held.

## Tests and CI

70 pytest tests:

- **Unit tests (47)**: USGS parsing, fault, edge and highway preparation (including paging through WSDOT's service), and every endpoint against a fake repository (GeoJSON shape, validation, 404s, 503s, CORS).
- **Integration tests (23)**: the real SQL against a real PostGIS database. They run only when `TEST_DATABASE_URL` points to a test-only database.

GitHub Actions runs Ruff (lint and format) and all 70 tests against a PostGIS service container on every push, and builds the Docker image. The map's wake-up and retry behavior was tested by simulating a slow server, a server that fails twice before answering, and a local API that isn't running.

## Develop

```
pip install -e ".[dev]"
ruff check src tests
ruff format src tests
pytest
```

## Data

- Earthquakes: USGS Earthquake Hazards Program (FDSN event service), Washington bounding box, last 30 days.
- Faults: USGS Quaternary Fault and Fold Database of the United States, clipped to Washington.
- State highways: [WSDOT State Route LRS](https://data.wsdot.wa.gov/arcgis/rest/services/Shared/LRSData/FeatureServer/0), mainline routes (3-character Route IDs).
- Magnetic edges: derived from a 1973 Puget Sound aeromagnetic survey in [puget-aeromag](https://github.com/shaerlimtiaco/puget-aeromag).
- Reference: Blakely, R.J., Wells, R.E., Weaver, C.S., and Johnson, S.Y., 2002, Location, structure, and seismicity of the Seattle fault zone, Washington: Evidence from aeromagnetic anomalies, geologic mapping, and seismic-reflection data: GSA Bulletin, v. 114, p. 169–177, https://doi.org/10.1130/0016-7606(2002)114<0169:LSASOT>2.0.CO;2
