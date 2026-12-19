"""The REST API. Run it with:  uvicorn quakes_api.app:app --reload"""

import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import UTC
from functools import lru_cache
from typing import Annotated

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from quakes_api import __version__
from quakes_api.load import ensure_schema
from quakes_api.repo import Repo

log = logging.getLogger("quakes_api")


@asynccontextmanager
async def lifespan(app):
    """Runs once when the API starts: make sure every table exists.

    Then a layer that hasn't been loaded yet returns an empty list instead of
    crashing. If the database isn't reachable, the API still starts; requests
    then get a clear 503 error (see the handlers below).
    """
    try:
        with psycopg.connect(get_repo().url) as conn:
            ensure_schema(conn)
        log.info("Database tables checked")
    except Exception as err:  # startup must never crash the API
        log.warning("Could not prepare the database at startup: %s", err)
    yield


app = FastAPI(
    title="Washington Earthquakes API",
    version=__version__,
    description="Recent Washington earthquakes from USGS, served from PostGIS.",
    lifespan=lifespan,
)


# Turn database problems into clear JSON errors. Because these are *handled*
# errors, the CORS middleware still adds its header, so the browser shows the
# message instead of a vague "Failed to fetch".
@app.exception_handler(psycopg.errors.UndefinedTable)
async def table_missing(request: Request, exc: Exception):
    log.warning("Missing table: %s", exc)
    return JSONResponse(
        status_code=503,
        content={"detail": "This data hasn't been loaded yet. Run the matching loader."},
    )


@app.exception_handler(psycopg.OperationalError)
async def database_unreachable(request: Request, exc: Exception):
    log.warning("Database unreachable: %s", exc)
    return JSONResponse(
        status_code=503,
        content={"detail": "The database isn't reachable right now. Try again shortly."},
    )


# CORS: browsers only let a web page call this API if the page's address is on this list.
# Local development (the web map served on port 5500) and the GitHub Pages site.
DEFAULT_ORIGINS = [
    "http://localhost:5500",
    "http://127.0.0.1:5500",
    "https://shaerlimtiaco.github.io",
]
ALLOWED_ORIGINS = os.getenv("CORS_ORIGINS", ",".join(DEFAULT_ORIGINS)).split(",")
app.add_middleware(
    CORSMiddleware, allow_origins=ALLOWED_ORIGINS, allow_methods=["GET"], allow_headers=["*"]
)


@lru_cache
def get_repo():
    """The database repository. Tests replace this with a fake."""
    return Repo()


def to_feature(row):
    """One database row -> one GeoJSON Feature (the format web maps read)."""
    props = {k: v for k, v in row.items() if k not in ("lon", "lat")}
    props["occurred_at"] = props["occurred_at"].astimezone(UTC).isoformat()  # always UTC
    if props.get("distance_km") is not None:
        props["distance_km"] = round(props["distance_km"], 2)
    return {
        "type": "Feature",
        "id": row["id"],
        "geometry": {"type": "Point", "coordinates": [row["lon"], row["lat"]]},
        "properties": props,
    }


# The modern FastAPI style: declare "this parameter comes from get_repo" once, reuse it.
RepoDep = Annotated[Repo, Depends(get_repo)]


@app.get("/health")
def health(repo: RepoDep):
    """Is the API up, and can it reach the database?"""
    return {"status": "ok", "earthquakes": repo.count()}


@app.get("/earthquakes/stats")
def earthquake_stats(repo: RepoDep):
    """How many earthquakes are loaded, the largest magnitude, and the average depth."""
    s = repo.stats()
    avg = s["average_depth_km"]
    return {
        "total": s["total"],
        "largest_magnitude": s["largest_magnitude"],
        "average_depth_km": float(avg) if avg is not None else None,
    }


@app.get("/earthquakes/near")
def earthquakes_near(
    repo: RepoDep,
    lat: Annotated[float, Query(ge=-90, le=90, description="Latitude of the search point")],
    lon: Annotated[float, Query(ge=-180, le=180, description="Longitude of the search point")],
    km: Annotated[float, Query(gt=0, le=500, description="Search radius in kilometers")] = 25,
    min_mag: Annotated[
        float | None, Query(ge=-2, le=10, description="Smallest magnitude to include")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=500, description="Most results to return")] = 50,
):
    """Earthquakes within `km` of a point, nearest first, as GeoJSON."""
    rows = repo.near(lat, lon, km, min_mag, limit)
    return {
        "type": "FeatureCollection",
        "query": {"lat": lat, "lon": lon, "km": km, "min_mag": min_mag, "limit": limit},
        "count": len(rows),
        "features": [to_feature(r) for r in rows],
    }


@app.get("/earthquakes/{quake_id}")
def earthquake(repo: RepoDep, quake_id: str):
    """One earthquake by its USGS id, as a GeoJSON Feature."""
    row = repo.get(quake_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"No earthquake with id {quake_id}")
    return to_feature(row)


@app.get("/faults/near")
def faults_near(
    repo: RepoDep,
    lat: Annotated[float, Query(ge=-90, le=90, description="Latitude of the search point")],
    lon: Annotated[float, Query(ge=-180, le=180, description="Longitude of the search point")],
    km: Annotated[float, Query(gt=0, le=500, description="Search radius in kilometers")] = 25,
    limit: Annotated[int, Query(ge=1, le=1000, description="Most fault sections to return")] = 200,
):
    """USGS Quaternary fault sections within `km` of a point, nearest first, as GeoJSON lines."""
    rows = repo.faults_near(lat, lon, km, limit)
    features = []
    for row in rows:
        props = {k: v for k, v in row.items() if k != "geometry"}
        props["distance_km"] = round(props["distance_km"], 2)
        features.append(
            {"type": "Feature", "id": row["id"], "geometry": row["geometry"], "properties": props}
        )
    return {
        "type": "FeatureCollection",
        "query": {"lat": lat, "lon": lon, "km": km, "limit": limit},
        "count": len(features),
        "features": features,
    }


@app.get("/magnetic-edges")
def magnetic_edges(repo: RepoDep):
    """Strong magnetic edges from the 1973 aeromagnetic survey, each compared with the
    nearest mapped fault (closest approach and average distance along the edge)."""
    features = []
    for row in repo.magnetic_edges():
        props = {k: v for k, v in row.items() if k != "geometry"}
        for key in ("min_km", "avg_km"):
            if props.get(key) is not None:
                props[key] = round(props[key], 2)
        features.append(
            {
                "type": "Feature",
                "id": row["edge_id"],
                "geometry": row["geometry"],
                "properties": props,
            }
        )
    return {"type": "FeatureCollection", "count": len(features), "features": features}


# ---------------------------------------------------------------------------
# State highways: linear referencing on WSDOT's route system.
# Measures are accumulated route miles (ARM), WSDOT's LRS measure. They can differ
# from the posted milepost (SRMP) by a constant offset along a route.

ROUTE_PATTERN = re.compile(r"^(?:I-?|SR-?|US-?)?\s*(\d{1,3})$", re.IGNORECASE)


def normalize_route(text):
    """'5', '005', 'I-5', 'SR 99', 'US 2' -> '005', '099', '002'. Route IDs are text."""
    match = ROUTE_PATTERN.match(text.strip())
    if not match:
        raise HTTPException(422, f"Route '{text}' isn't a route number like 5, I-5, SR 99 or 410.")
    return match.group(1).zfill(3)


def route_label(route_id):
    """'005' -> 'Route 5'. The interstate/US/state prefix isn't stored, so stay neutral."""
    return f"Route {int(route_id)}"


@app.get("/highways/locate")
def locate_highway(
    repo: RepoDep,
    lat: Annotated[float, Query(ge=-90, le=90, description="Latitude of the point")],
    lon: Annotated[float, Query(ge=-180, le=180, description="Longitude of the point")],
    max_m: Annotated[
        float, Query(gt=0, le=5000, description="Farthest a route can be, in meters")
    ] = 300,
):
    """Which state highway routes are near a point, and the route measure (ARM) there.

    Returns every route within `max_m`, closest first. Where routes overlap,
    more than one route comes back.
    """
    rows = repo.locate_highway(lat, lon, max_m)
    matches = [
        {
            "route_id": r["route_id"],
            "route": route_label(r["route_id"]),
            "arm": round(r["arm"], 3),
            "distance_m": round(r["distance_m"], 1),
        }
        for r in rows
    ]
    return {
        "query": {"lat": lat, "lon": lon, "max_m": max_m},
        "measure": "ARM (accumulated route miles)",
        "count": len(matches),
        "matches": matches,
    }


@app.get("/highways/point")
def highway_point(
    repo: RepoDep,
    route: Annotated[str, Query(description="Route number, e.g. 5, I-5, SR 99, 410")],
    arm: Annotated[float, Query(ge=0, description="Accumulated route mile (ARM)")],
):
    """The map location of a route measure: route + ARM -> a GeoJSON point."""
    route_id = normalize_route(route)
    found = repo.highway_point(route_id, arm)
    if found is None:
        span = repo.route_range(route_id)
        if span is None:
            raise HTTPException(404, f"No state route {route_id} is loaded.")
        raise HTTPException(
            404,
            f"ARM {arm} isn't on route {route_id}. Its measures run from "
            f"{span['start_arm']:.2f} to {span['end_arm']:.2f}.",
        )
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [found["lon"], found["lat"]]},
        "properties": {"route_id": route_id, "route": route_label(route_id), "arm": arm},
    }


@app.get("/highways")
def highways(repo: RepoDep):
    """Every mainline state route, simplified for drawing on a map."""
    features = [
        {
            "type": "Feature",
            "id": r["route_id"],
            "geometry": r["geometry"],
            "properties": {"route_id": r["route_id"], "route": route_label(r["route_id"])},
        }
        for r in repo.highway_routes()
    ]
    return {"type": "FeatureCollection", "count": len(features), "features": features}


@app.get("/culverts")
def culverts(repo: RepoDep):
    """WSDOT fish passage barriers in King and Pierce counties, each located on its
    recorded state route: the route measure (ARM), distance from the route, and how
    far that ARM is from WSDOT's recorded milepost (SRMP)."""
    features = []
    for r in repo.culverts():
        arm = r["arm"]
        props = {
            "site_num": r["site_num"],
            "road_name": r["road_name"],
            "stream_name": r["stream_name"],
            "county": r["county"],
            "percent_passable": r["percent_passable"],
            "lineal_gain_m": r["lineal_gain_m"],
            "recorded_route_id": r["recorded_route_id"],
            "srmp": r["srmp"],
            "located": arm is not None,
            "route_id": r["route_id"] if arm is not None else None,
            "arm": round(arm, 3) if arm is not None else None,
            "distance_m": round(r["distance_m"], 1) if arm is not None else None,
            "srmp_minus_arm": (
                round(r["srmp"] - arm, 2) if arm is not None and r["srmp"] is not None else None
            ),
        }
        features.append(
            {
                "type": "Feature",
                "id": r["site_num"],
                "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
                "properties": props,
            }
        )
    located = sum(f["properties"]["located"] for f in features)
    return {
        "type": "FeatureCollection",
        "count": len(features),
        "located": located,
        "features": features,
    }


# ---------------------------------------------------------------------------
# FEMA flood exposure for 14 Seattle-Tacoma cities.


@app.get("/flood/at")
def flood_at(
    repo: RepoDep,
    lat: Annotated[float, Query(ge=-90, le=90, description="Latitude of the point")],
    lon: Annotated[float, Query(ge=-180, le=180, description="Longitude of the point")],
):
    """Is this spot in a FEMA flood zone? Gives the highest risk there and the city."""
    row = repo.flood_at(lat, lon)
    return {
        "query": {"lat": lat, "lon": lon},
        "in_flood_zone": row["risk"] is not None,
        "risk": row["risk"],
        "fld_zone": row["fld_zone"],
        "zone_subtype": row["zone_subty"],
        "city": row["city"],
    }


@app.get("/flood/zones")
def flood_zones(
    repo: RepoDep,
    lat: Annotated[float, Query(ge=-90, le=90, description="Latitude of the center")],
    lon: Annotated[float, Query(ge=-180, le=180, description="Longitude of the center")],
    km: Annotated[float, Query(gt=0, le=3, description="Radius in kilometers (up to 3)")] = 1.5,
):
    """Flood zone polygons within `km` of a point, clipped to that circle, for drawing."""
    features = [
        {
            "type": "Feature",
            "id": r["id"],
            "geometry": r["geometry"],
            "properties": {
                "risk": r["risk"],
                "fld_zone": r["fld_zone"],
                "zone_subtype": r["zone_subty"],
            },
        }
        for r in repo.flood_zones_near(lat, lon, km)
    ]
    return {
        "type": "FeatureCollection",
        "query": {"lat": lat, "lon": lon, "km": km},
        "count": len(features),
        "features": features,
    }


def pct(part, whole):
    return round(part / whole * 100, 1) if whole else None


@app.get("/flood/cities")
def flood_cities(repo: RepoDep):
    """Each city's flood exposure: buildings by flood risk and land area by flood risk."""
    features = []
    for r in repo.city_exposure():
        props = {
            "name": r["name"],
            "buildings_100_year": r["year_100"],
            "buildings_500_year": r["year_500"],
            "buildings_levee": r["levee"],
            "buildings_exposed": r["total"],
            "buildings_all": r["all_buildings"],
            "pct_buildings_exposed": pct(r["total"], r["all_buildings"]),
            "city_sqmi": round(r["city_sqmi"], 2),
            "pct_land_100_year": pct(r["sqmi_100"], r["city_sqmi"]),
            "pct_land_500_year": pct(r["sqmi_500"], r["city_sqmi"]),
            "pct_land_levee": pct(r["sqmi_levee"], r["city_sqmi"]),
        }
        features.append(
            {"type": "Feature", "id": r["name"], "geometry": r["geometry"], "properties": props}
        )
    return {"type": "FeatureCollection", "count": len(features), "features": features}


# ---------------------------------------------------------------------------
# Earthquakes near cities: the wa-hazards-dbt project's question, answered live.


@app.get("/cities/earthquakes")
def city_earthquakes(
    repo: RepoDep,
    miles: Annotated[
        float, Query(gt=0, le=50, description="Distance from each city center, in miles")
    ] = 10,
):
    """Earthquakes within `miles` of each of 14 Seattle-Tacoma city centers.

    Per-city counts overlap (one earthquake can be near several cities), so don't add
    them up: `distinct_earthquakes` is the real number of different earthquakes.
    """
    rows, totals = repo.city_earthquakes(miles)
    cities = [
        {
            "city": r["name"],
            "county": r["county"],
            "earthquakes": r["earthquakes"],
            "strongest_magnitude": r["strongest_magnitude"],
            "most_recent_at": r["most_recent_at"].astimezone(UTC).isoformat()
            if r["most_recent_at"]
            else None,
        }
        for r in rows
    ]
    max_mi = totals["max_distance_mi"]
    return {
        "miles": miles,
        "distinct_earthquakes": totals["distinct_earthquakes"],
        "city_earthquake_pairs": totals["city_earthquake_pairs"],
        "farthest_pair_mi": round(max_mi, 2) if max_mi is not None else None,
        "cities": cities,
    }
