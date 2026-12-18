"""quakes-edges: load magnetic edges (GeoJSON lines) exported by the puget-aeromag project.

Example:
    quakes-edges load data/magnetic_edges.geojson
"""

import argparse
import json
import sys
from pathlib import Path

import psycopg

from quakes_api.load import database_url, ensure_schema

INSERT = """
INSERT INTO magnetic_edges (edge_id, length_km, mean_gradient_nt_per_km, method, geom)
VALUES (%(edge_id)s, %(length_km)s, %(mean_gradient)s, %(method)s,
        ST_SetSRID(ST_GeomFromGeoJSON(%(geometry)s), 4326)::geography)
"""


def parse_edges(geojson):
    """GeoJSON FeatureCollection of LineStrings -> list of row dicts."""
    rows = []
    for feat in geojson.get("features", []):
        geom = feat.get("geometry") or {}
        if geom.get("type") != "LineString" or len(geom.get("coordinates", [])) < 2:
            continue
        p = feat.get("properties") or {}
        rows.append(
            {
                "edge_id": int(p["edge_id"]),
                "length_km": p.get("length_km"),
                "mean_gradient": p.get("mean_gradient_nT_per_km"),
                "method": p.get("method"),
                "geometry": json.dumps(geom),
            }
        )
    return rows


def load(path):
    """Replace the magnetic_edges table with the edges in a GeoJSON file."""
    p = Path(path)
    if not p.exists():
        sys.exit(f"Error: file not found: {p}")
    rows = parse_edges(json.loads(p.read_text()))
    with psycopg.connect(database_url()) as conn:
        ensure_schema(conn)
        conn.execute("TRUNCATE magnetic_edges")
        with conn.cursor() as cur:
            cur.executemany(INSERT, rows)
        total = conn.execute("SELECT count(*) FROM magnetic_edges").fetchone()[0]
    status = "MATCH" if total == len(rows) else "MISMATCH"
    print(f"Magnetic edges in file: {len(rows)}  |  in table: {total}  ({status})")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="quakes-edges", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("load", help="load magnetic edges (replaces the table)")
    p.add_argument("path", help="the magnetic_edges.geojson file")
    args = parser.parse_args(argv)
    load(args.path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
