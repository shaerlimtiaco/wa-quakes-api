"""The REST API. Run it with:  uvicorn quakes_api.app:app --reload"""

import os
from datetime import UTC
from functools import lru_cache
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

from quakes_api import __version__
from quakes_api.repo import Repo

app = FastAPI(
    title="Washington Earthquakes API",
    version=__version__,
    description="Recent Washington earthquakes from USGS, served from PostGIS.",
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
