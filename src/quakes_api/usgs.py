"""Fetch and parse USGS earthquake GeoJSON."""

import gzip
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import requests

FDSN_URL = "https://earthquake.usgs.gov/fdsnws/event/1/query"
# Washington State bounding box (lon/lat, WGS84)
WA_BBOX = {
    "minlatitude": 45.5,
    "maxlatitude": 49.05,
    "minlongitude": -124.9,
    "maxlongitude": -116.9,
}


def window_start(days, now=None):
    """The start of the download window: midnight UTC, `days` days ago.

    USGS is asked for events from this moment on, and the loader removes events
    older than it, so the table always holds exactly the window.
    """
    now = now or datetime.now(UTC)
    day = (now - timedelta(days=days)).date()
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def fetch_washington(days=30, timeout=60):
    """Download the last `days` days of Washington earthquakes as GeoJSON."""
    start = window_start(days).strftime("%Y-%m-%d")
    params = {"format": "geojson", "starttime": start, "orderby": "time", **WA_BBOX}
    r = requests.get(FDSN_URL, params=params, timeout=timeout)
    r.raise_for_status()
    return r.json()


def read_file(path):
    """Read a saved USGS GeoJSON file (.geojson or .geojson.gz)."""
    p = Path(path)
    opener = gzip.open if p.suffix == ".gz" else open
    with opener(p, "rt", encoding="utf-8") as f:
        return json.load(f)


def parse_features(geojson):
    """Turn USGS GeoJSON into a list of row dicts ready for the database.

    Skips features with no id, no time or no coordinates, and keeps only the
    last copy of any id that appears twice.
    """
    rows = {}
    for feat in geojson.get("features", []):
        props = feat.get("properties") or {}
        coords = (feat.get("geometry") or {}).get("coordinates") or []
        if not feat.get("id") or props.get("time") is None or len(coords) < 2:
            continue
        rows[feat["id"]] = {
            "id": feat["id"],
            "magnitude": props.get("mag"),
            "place": props.get("place"),
            "occurred_at": datetime.fromtimestamp(props["time"] / 1000, tz=UTC),
            "depth_km": coords[2] if len(coords) > 2 else None,
            "url": props.get("url"),
            "event_type": props.get("type"),  # "earthquake", "quarry blast", "explosion", ...
            "review_status": props.get("status"),  # "automatic", "reviewed" or "deleted"
            "lon": coords[0],
            "lat": coords[1],
        }
    return list(rows.values())
