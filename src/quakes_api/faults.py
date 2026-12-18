"""quakes-faults: inspect and load the USGS Quaternary fault data.

Examples:
    quakes-faults inspect data/qfaults/SHP/Qfaults_US_Database.shp
    quakes-faults load data/qfaults/SHP/Qfaults_US_Database.shp
"""

import argparse
import sys
from pathlib import Path

import geopandas as gpd
import psycopg
import pyogrio

from quakes_api.load import database_url, ensure_schema

# Washington State bounding box (lon/lat), the same one the earthquake loader uses.
WA_BBOX = (-124.9, 45.5, -116.9, 49.05)

# USGS column name -> our column name
COLUMNS = {
    "fault_id": "fault_id",
    "fault_name": "fault_name",
    "section_na": "section_name",
    "Location": "location",
    "linetype": "line_type",
    "age": "age",
    "slip_rate": "slip_rate",
    "slip_sense": "slip_sense",
    "class": "fault_class",
    "fault_url": "fault_url",
}

INSERT = """
INSERT INTO faults (fault_id, fault_name, section_name, location, line_type, age,
                    slip_rate, slip_sense, fault_class, fault_url, geom)
VALUES (%(fault_id)s, %(fault_name)s, %(section_name)s, %(location)s, %(line_type)s,
        %(age)s, %(slip_rate)s, %(slip_sense)s, %(fault_class)s, %(fault_url)s,
        ST_Multi(ST_GeomFromText(%(wkt)s, 4326))::geography)
"""


def read_file(path):
    p = Path(path)
    if not p.exists():
        sys.exit(f"Error: file not found: {p}")
    return p


def inspect(path):
    """Print the layers in a GIS file and, for each, its CRS, row count and columns."""
    p = read_file(path)
    layers = pyogrio.list_layers(p)
    print(f"File: {p.name}")
    print(f"Layers found: {len(layers)}")
    for layer_name, geom_type in layers:
        info = pyogrio.read_info(p, layer=layer_name)
        print(f"\n=== Layer: {layer_name} ({geom_type}) ===")
        print(f"CRS: {info['crs']}")
        print(f"Rows (whole US): {info['features']}")
        print("Columns:", ", ".join(info["fields"]))
        gdf = gpd.read_file(p, layer=layer_name).to_crs(4326)
        wa = gdf.cx[WA_BBOX[0] : WA_BBOX[2], WA_BBOX[1] : WA_BBOX[3]]
        print(f"Rows inside the Washington box: {len(wa)}")
        if len(wa):
            print("First 3 Washington rows:")
            print(wa.drop(columns="geometry").head(3).to_string())


def prepare(gdf):
    """Keep Washington-area faults and our columns; return a list of row dicts.

    - reprojects to WGS84 lon/lat (EPSG:4326) if needed
    - keeps lines that touch the Washington box
    - turns missing values (NaN) into None, which the database stores as NULL
    - drops rows with no geometry
    """
    gdf = gdf.to_crs(4326)
    gdf = gdf[gdf.geometry.notna() & ~gdf.geometry.is_empty]
    gdf = gdf.cx[WA_BBOX[0] : WA_BBOX[2], WA_BBOX[1] : WA_BBOX[3]]
    rows = []
    for rec, geom in zip(gdf.to_dict("records"), gdf.geometry, strict=True):
        row = {}
        for usgs, ours in COLUMNS.items():
            value = rec.get(usgs)
            row[ours] = None if value is None or value != value else str(value)  # NaN != NaN
        row["wkt"] = geom.wkt
        rows.append(row)
    return rows


def load(path):
    """Replace the faults table with the Washington faults from a USGS file."""
    rows = prepare(gpd.read_file(read_file(path)))
    with psycopg.connect(database_url()) as conn:
        ensure_schema(conn)
        # One transaction: delete and reload together, so the table is never half-loaded.
        conn.execute("TRUNCATE faults RESTART IDENTITY")
        with conn.cursor() as cur:
            cur.executemany(INSERT, rows)
        total = conn.execute("SELECT count(*) FROM faults").fetchone()[0]
        names = conn.execute("SELECT count(DISTINCT fault_name) FROM faults").fetchone()[0]
    status = "MATCH" if total == len(rows) else "MISMATCH"
    print(f"Fault sections prepared: {len(rows)}  |  in table: {total}  ({status})")
    print(f"Distinct fault names: {names}")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="quakes-faults", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_text in [
        ("inspect", "show the layers and columns in a fault data file"),
        ("load", "load Washington faults into PostGIS (replaces the faults table)"),
    ]:
        p = sub.add_parser(name, help=help_text)
        p.add_argument("path", help="the fault shapefile (.shp) or geodatabase (.gdb)")
    args = parser.parse_args(argv)
    if args.command == "inspect":
        inspect(args.path)
    else:
        load(args.path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
