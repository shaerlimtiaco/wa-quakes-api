"""quakes-highways: load Washington state highway routes from WSDOT's LRS.

Downloads WSDOT's State Route LRS with its route measures (M values), keeps the
mainline routes (3-character Route IDs such as 005, 099, 410), and loads them into
PostGIS. The measures are accumulated route miles (ARM), not posted mileposts.

Examples:
    quakes-highways load                    (download from WSDOT)
    quakes-highways load --file routes.json (load a saved download)
"""

import argparse
import json
import sys
from pathlib import Path

import psycopg
import requests

from quakes_api.load import database_url, ensure_schema
from quakes_api.repo import ROUTE_RANGE_SQL

LRS_URL = "https://data.wsdot.wa.gov/arcgis/rest/services/Shared/LRSData/FeatureServer/0/query"
PAGE_SIZE = 100

INSERT = """
INSERT INTO highway_routes (route_id, part, geom)
VALUES (%(route_id)s, %(part)s, ST_GeomFromText(%(wkt)s, 4326))
"""


def fetch_pages(url, params, session=None):
    """Download every feature from an ArcGIS REST query, page by page.

    WSDOT's services return at most a few hundred features per request and set
    "exceededTransferLimit" when there are more, so keep asking until they stop.
    """
    session = session or requests.Session()
    features, offset = [], 0
    while True:
        page_params = {
            **params,
            "resultOffset": offset,
            "resultRecordCount": PAGE_SIZE,
            "f": "json",
        }
        r = session.get(url, params=page_params, timeout=120)
        r.raise_for_status()
        page = r.json()
        if "error" in page:
            raise RuntimeError(f"WSDOT service error: {page['error']}")
        batch = page.get("features", [])
        features.extend(batch)
        if not batch or not page.get("exceededTransferLimit"):
            break
        offset += len(batch)
    return {"features": features}


def fetch_wsdot(session=None):
    """Download every LRS route feature with its M values, in WGS84."""
    params = {
        "where": "1=1",
        "outFields": "RouteID",
        "returnGeometry": "true",
        "returnM": "true",
        "outSR": 4326,
    }
    return fetch_pages(LRS_URL, params, session)


def is_mainline(route_id):
    """Mainline routes have exactly 3 characters. Ramps and couplets are longer."""
    return isinstance(route_id, str) and len(route_id.strip()) == 3


def parse_routes(esri_json):
    """Esri JSON polylines with M values -> one row per route part.

    Parts without M values, or with fewer than 2 vertices, are skipped and counted.
    """
    rows, skipped, parts = [], 0, {}
    for feat in esri_json.get("features", []):
        route_id = (feat.get("attributes") or {}).get("RouteID")
        if not is_mainline(route_id):
            continue
        paths = (feat.get("geometry") or {}).get("paths") or []
        for path in paths:
            if len(path) < 2 or any(len(v) < 3 or v[2] is None for v in path):
                skipped += 1
                continue
            rid = route_id.strip()
            coords = ", ".join(f"{x} {y} {m}" for x, y, m, *_ in path)
            parts[rid] = parts.get(rid, -1) + 1
            rows.append({"route_id": rid, "part": parts[rid], "wkt": f"LINESTRING M ({coords})"})
    return rows, skipped


def load(path=None):
    """Replace the highway_routes table with WSDOT's mainline routes."""
    if path:
        p = Path(path)
        if not p.exists():
            sys.exit(f"Error: file not found: {p}")
        data = json.loads(p.read_text())
        source = str(p)
    else:
        data = fetch_wsdot()
        source = "WSDOT State Route LRS"
    rows, skipped = parse_routes(data)
    routes = len({r["route_id"] for r in rows})
    with psycopg.connect(database_url()) as conn:
        ensure_schema(conn)
        conn.execute("TRUNCATE highway_routes RESTART IDENTITY")
        with conn.cursor() as cur:
            cur.executemany(INSERT, rows)
        total = conn.execute("SELECT count(*) FROM highway_routes").fetchone()[0]
        i5 = conn.execute(ROUTE_RANGE_SQL, {"route_id": "005"}).fetchone()
    status = "MATCH" if total == len(rows) else "MISMATCH"
    print(f"Source: {source}")
    print(f"Features downloaded: {len(data.get('features', []))}  |  mainline routes: {routes}")
    print(f"Route parts prepared: {len(rows)}  |  in table: {total}  ({status})")
    if skipped:
        print(f"Parts skipped (no route measures or too short): {skipped}")
    if i5[0] is not None:
        print(f"I-5 (route 005) measures: {i5[0]:.2f} to {i5[1]:.2f} miles")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="quakes-highways", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("load", help="load mainline highway routes (replaces the table)")
    p.add_argument("--file", help="load a saved WSDOT download instead of downloading")
    args = parser.parse_args(argv)
    load(args.file)
    return 0


if __name__ == "__main__":
    sys.exit(main())
