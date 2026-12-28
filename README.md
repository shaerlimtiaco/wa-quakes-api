# Washington Earthquakes API

[![ci](https://github.com/shaerlimtiaco/wa-quakes-api/actions/workflows/ci.yml/badge.svg)](https://github.com/shaerlimtiaco/wa-quakes-api/actions/workflows/ci.yml)

![Puget Sound Hazards Explorer web map](docs/map.png)

**Start here:** click any point on the [live map](https://shaerlimtiaco.github.io/wa-quakes-api/) and it reports nearby earthquakes and faults, the nearest state highway and its route measure, salmon-blocking culverts and FEMA flood risk. Behind it are a PostGIS database, a Python (FastAPI) service and an ArcGIS Maps SDK for JavaScript map, checked by 111 automated tests. The sections below explain what it found, how it's built and how the results were checked.

A geospatial REST API and web map for Washington earthquakes, mapped faults, magnetic edges, state highways, fish passage barriers and FEMA flood exposure. Loaders bring three datasets into **PostGIS**, a **FastAPI** service answers spatial questions and returns **GeoJSON**, and a web map built with the **ArcGIS Maps SDK for JavaScript** displays the results. Everything runs in **Docker**.

```
USGS earthquakes ────────> quakes-load  ──┐
USGS Quaternary faults ──> quakes-faults ─┼─> PostGIS <── FastAPI <── web map / any client
1973 magnetic edges ─────> quakes-edges ──┤   (Neon)      (Render)    (GitHub Pages)
WSDOT highway LRS ───────> quakes-highways┤
WSDOT fish passage ──────> quakes-culverts┤
FEMA flood + buildings ──> quakes-flood ──┘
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
| `GET /culverts` | King and Pierce fish passage barriers, each located on its recorded state route (ARM, distance, and offset from WSDOT's posted milepost) |
| `GET /flood/at?lat=&lon=` | Whether a spot is in a FEMA flood zone (100-year, 500-year or levee-protected) and which city it's in |
| `GET /flood/zones?lat=&lon=&km=` | Flood zone polygons within `km` (up to 3) of a point, clipped to that circle |
| `GET /flood/cities` | Each of 14 cities' flood exposure: buildings and land area by flood risk |
| `GET /cities/earthquakes?miles=` | Earthquakes within `miles` (default 10) of each of 14 city centers, with the number of distinct earthquakes |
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
docker compose run --rm api quakes-culverts load
quakes-flood load DATA_FOLDER
```

`quakes-flood` reads large local files (FEMA flood maps for King and Pierce counties, city boundaries and Microsoft building footprints), so it runs from a Python environment with this package installed rather than inside the container.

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

- **Point → route and measure**: `ST_InterpolatePoint` reads the measure at the spot on the route closest to the point, working in UTM meters (EPSG:32610) rather than longitude/latitude degrees. Where two routes share a road, both come back.
- **Route and measure → point**: `ST_LocateAlong` finds the spot on the map. A measure outside the route, or in a gap between route parts, gets a `404` that gives the route's valid range.

The measures are **accumulated route miles (ARM)**, not posted mileposts (SRMP). My earlier [highway LRS project](https://github.com/shaerlimtiaco/wa-highway-lrs) found this from a constant offset between WSDOT's recorded mileposts and the located measures. Route IDs are stored as text (`005`, not `5`), and the API turns what people type (`5`, `I-5`, `SR 99`) into that form.

### Fish passage barriers

Culverts that block salmon are loaded from WSDOT's Fish Passage inventory (King and Pierce counties) and located on the highway LRS. Each barrier is located **only on the route WSDOT recorded for it** (`SR 410` → `410`, `I-90; EB` → `090`), within 1,000 feet, the same rule as ArcGIS Pro's *Locate Features Along Routes* in my [wa-highway-lrs](https://github.com/shaerlimtiaco/wa-highway-lrs) project. A barrier recorded on SR 99 is never snapped to I-5 just because I-5 is closer. Barriers that can't be located are still returned, marked `located: false`, so none silently disappear.

`quakes-culverts compare` checks the PostGIS route measures against ArcGIS Pro's results from that project, matched by WSDOT site number. The first comparison put all 349 matched barriers within 0.05 mile of ArcGIS Pro (median 0.004 mile), but the largest differences (0.03 to 0.04 mile) were all at barriers 390 to 709 feet from the route, with identical distances in both tools. That pattern pointed to the method, not the data: measuring in longitude/latitude degrees, where a degree of longitude is about two-thirds as long as a degree of latitude, skews which spot on a diagonal route is "closest." The measures are now read in meters, and a test with a diagonal route guards it (degrees give 4.48 where the true answer is 5.0).

After the fix, **all 349 barriers agree with ArcGIS Pro to within 0.01 mile**, with a median difference of 0.003 mile. ArcGIS Pro's measures were saved rounded to 0.01 mile, so a typical difference of 0.0025 is what rounding alone produces: the two tools now agree as closely as the reference can show.

## Flood exposure

This reproduces my [postgis-pipeline](https://github.com/shaerlimtiaco/postgis-pipeline) and [south-king-flood-risk](https://github.com/shaerlimtiaco/south-king-flood-risk) analyses inside this database: FEMA flood zones for King and Pierce counties, 14 city boundaries, and Microsoft building footprints, all in Washington State Plane South (EPSG:2927, feet) like the originals.

- Each building is stored as one point guaranteed to be inside its footprint (the same point the original analysis used), which keeps 800,000+ buildings small enough for a free cloud database.
- A building's flood risk is the highest risk of any zone it's in: 100-year, then 500-year, then levee-protected.
- Reading the statewide building file is slow, so the building points are saved beside it and reused, and that reading happens before any database transaction opens (Neon ends a transaction left idle for 5 minutes, which is how the first full load failed).
- `quakes-flood analyze` recomputes every city's exposure, and `quakes-flood compare` checks it against the published results, city by city.

**How the recomputed results compare.** The building count in every city matches the published one exactly (for example Kent 33,386 and Renton 28,869), and Kent's land in flood zones matches to the tenth of a percent (8.8, 0.4 and 4.4 percent). The count of *exposed* buildings is close but not identical: within 15 buildings in every city (Kent 1,311 against 1,300, Seattle 863 against 848). Two tests narrowed down why:

1. **Not the repaired polygons.** 63 FEMA polygons were invalid and were repaired with `ST_MakeValid`. But seven cities differ even though none of their exposed buildings fall in a repaired polygon, so the repairs can't be the whole explanation.
2. **Consistent with buildings that sit on a flood zone's edge.** In every city, the difference is no larger than the number of exposed buildings whose point lies within 1 meter of a zone boundary (Seattle: 15 against 82; Kent: 11 against 51). For those buildings, a tiny shift in where the point lands, from a different software version or coordinate transformation than the original run, decides inside or outside.

So the two analyses agree on everything except buildings that straddle a flood line, which is a real limit of counting each building by a single point. The 817,520 buildings loaded here are 4 fewer than the original 817,524; all of them fall outside the 14 cities.

## Earthquakes near cities

This answers the question from my [wa-hazards-dbt](https://github.com/shaerlimtiaco/wa-hazards-dbt) project, live: how many earthquakes happened within 10 miles of each Seattle–Tacoma city center? It uses the same 14 city points, the same 10-mile definition, and the same two rules:

- **Count distinct earthquakes.** One earthquake can be near several cities, so per-city counts overlap. In the dbt project, 37 city–earthquake pairs were only 5 different earthquakes, and adding up the cities would have overstated activity more than seven times. The endpoint returns both numbers.
- **Count only earthquakes.** The USGS feed also lists quarry blasts, explosions and events later marked deleted. Wiring this step in showed that this API had been counting all of them as earthquakes; the dbt project filtered them out. Every earthquake endpoint now uses a `real_earthquakes` view that excludes them, and the loader reports how many of each kind it saw.

## How it's built

- **PostGIS** `geography` columns, so distances are true kilometers on the Earth's surface, with **GIST spatial indexes**. Nearest-first searches use the `<->` operator.
- **Loaders that check themselves**: the earthquake loader upserts (`ON CONFLICT DO UPDATE`), so reruns never duplicate events. It also removes events older than the 30-day window, since the feed can no longer refresh them. The fault and edge loaders replace their tables in one transaction. Each loader compares what it loaded with what's in the table and reports `MATCH` or `MISMATCH`.
- **Migrations**: numbered SQL files run in order at startup, so a missing table is recreated automatically.
- **Repository pattern and dependency injection**: all SQL lives in `repo.py`, and tests swap in a fake repository.
- **Docker**: a slim Python image running as a non-root user. Compose adds a database health check, a private network and a persistent volume.
- **Secrets**: the database password lives only in `.env`, which is excluded from Git and the Docker image.

## How the results were checked

Every result above was confirmed more than one way:

- **Known-answer tests**: test data is placed at known distances (earthquakes 0, 10 and 30 km from Seattle; a magnetic edge exactly 1 km from a fault), so the right answer is known before the code runs.
- **Edge cases**: missing depths, empty tables, a fault strand that *crosses* an edge rather than following it, overlapping highway routes, gaps between route parts, route IDs typed as numbers, and culverts that must not snap to the wrong route.
- **Round trips**: a route measure turned into a point and back returns the same measure.
- **Proof that tests can fail**: the crossing-strand test was run against a deliberately wrong method and failed (3.93 km instead of about 1 km). The highway tests failed when the measure was swapped for the fraction along the line (0.5 instead of 5.0), when route IDs lost their leading zeros, when culverts were allowed to snap to the nearest route instead of their recorded one, when measures were read in degrees instead of meters, when the lowest flood risk won instead of the highest, when a quarry blast was counted as an earthquake, when city counts were added up instead of counting distinct earthquakes, and when flood zone rings faced the wrong way for the map (which filled a floodway's hole in over farmland until a second click showed the shape changing).
- **Independent checks**: API results were compared with direct database queries, locally and after deployment.
- **Artifact removal**: magnetic edges hugging the edge of the survey data were removed (5 of 23). The Seattle, Tacoma and Hood Canal matches were rechecked afterward and still held.

## Tests and CI

111 pytest tests:

- **Unit tests (78)**: USGS parsing, fault, edge, highway and culvert preparation, FEMA zone classification, the ArcGIS Pro and published-results comparisons, (including paging through WSDOT's service), and every endpoint against a fake repository (GeoJSON shape, validation, 404s, 503s, CORS).
- **Integration tests (33)**: the real SQL against a real PostGIS database. They run only when `TEST_DATABASE_URL` points to a test-only database.

GitHub Actions runs Ruff (lint and format) and all 111 tests against a PostGIS service container on every push, and builds the Docker image. The map's wake-up and retry behavior was tested by simulating a slow server, a server that fails twice before answering, and a local API that isn't running.

## Develop

```
pip install -e ".[dev]"
ruff check src tests
ruff format src tests
pytest
```

## Limitations

- **Cold starts:** the API runs on a free server that sleeps when idle, so the first request after a quiet period can take up to a minute.
- **Earthquakes cover the last 30 days only.** Older events are removed because the USGS feed no longer updates them, so this isn't a long-term seismic record.
- **Other layers are snapshots.** Faults, highways, culverts, flood zones and buildings were loaded once (see Data for sources and effective dates) and don't refresh on their own.
- **Flood exposure counts buildings by FEMA flood zone.** It doesn't model flood depth, building elevation or damage, and Microsoft's building footprints can miss or merge structures.
- **Coverage is limited:** culverts cover King and Pierce counties, and flood exposure and city earthquake counts cover 14 cities.
- **The magnetic-edge result is a validation, not a discovery.** It reproduces the published Seattle fault zone location to within about 1 km.

## Data

- Earthquakes: USGS Earthquake Hazards Program (FDSN event service), Washington bounding box, last 30 days.
- Faults: USGS Quaternary Fault and Fold Database of the United States, clipped to Washington.
- State highways: [WSDOT State Route LRS](https://data.wsdot.wa.gov/arcgis/rest/services/Shared/LRSData/FeatureServer/0), mainline routes (3-character Route IDs).
- Fish passage barriers: [WSDOT Fish Passage inventory](https://data.wsdot.wa.gov/arcgis/rest/services/Shared/FishPassageData/FeatureServer/4), King and Pierce counties, barrier status Yes.
- Flood zones: [FEMA National Flood Hazard Layer](https://msc.fema.gov/), King County (effective September 2026) and Pierce County (February 2025).
- Buildings: [Microsoft US Building Footprints](https://github.com/microsoft/USBuildingFootprints). Cities: U.S. Census Bureau place boundaries.
- Magnetic edges: derived from a 1973 Puget Sound aeromagnetic survey in [puget-aeromag](https://github.com/shaerlimtiaco/puget-aeromag).
- Reference: Blakely, R.J., Wells, R.E., Weaver, C.S., and Johnson, S.Y., 2002, Location, structure, and seismicity of the Seattle fault zone, Washington: Evidence from aeromagnetic anomalies, geologic mapping, and seismic-reflection data: GSA Bulletin, v. 114, p. 169–177, https://doi.org/10.1130/0016-7606(2002)114<0169:LSASOT>2.0.CO;2

## Data coverage map (Fetchez)

`quakes-coverage` answers "what elevation data exists here?" for Puget Sound. It uses [Fetchez](https://github.com/continuous-dems/fetchez), an open-source data discovery tool from CIRES/NOAA that I contribute to, to search nine public sources (WA DNR lidar, USGS 3DEP, NOAA Digital Coast, NOAA multibeam, NOAA hydrographic surveys, NOAA charts, Copernicus DEM, NASADEM, ETOPO) **without downloading any data**. Each search result carries the footprint of the file it describes.

```
pip install -e ".[coverage]"
quakes-coverage build
```

It writes `data/coverage/coverage.geojson` (one footprint per file, clipped to the region) and `coverage_summary.csv` (per source: files found, area covered in km², percent of the region). Area is measured on the WGS 84 ellipsoid, and overlapping tiles are merged first so they aren't counted twice. If one source is down, the rest still run.
