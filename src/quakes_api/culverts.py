"""quakes-culverts: load WSDOT fish passage barriers and check them against ArcGIS Pro.

Loads King and Pierce County barriers (culverts that block salmon) from WSDOT.
The API locates each one on its recorded state route with the highway LRS.

`compare` checks those locations against the ones ArcGIS Pro calculated in the
wa-highway-lrs project (outputs/culvert_events.csv).

Examples:
    quakes-culverts load
    quakes-culverts compare culvert_events.csv
"""

import argparse
import csv
import re
import statistics
import sys
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from quakes_api.highways import fetch_pages
from quakes_api.load import database_url, ensure_schema
from quakes_api.repo import CULVERTS_SQL

FISH_URL = (
    "https://data.wsdot.wa.gov/arcgis/rest/services/Shared/FishPassageData/FeatureServer/4/query"
)
WHERE = "Cnty_Name IN ('King', 'Pierce') AND Barrier_Status_Desc = 'Yes'"
FIELDS = [
    "Site_Num",
    "Road_Name",
    "MilePost_Meas",
    "Cnty_Name",
    "Stream_Name",
    "Percent_Passable_Desc",
    "LinealGain_Meas",
]
FEET_PER_METER = 3.28084

INSERT = """
INSERT INTO culverts (site_num, road_name, recorded_route_id, srmp, county, stream_name,
                      percent_passable, lineal_gain_m, geom)
VALUES (%(site_num)s, %(road_name)s, %(recorded_route_id)s, %(srmp)s, %(county)s,
        %(stream_name)s, %(percent_passable)s, %(lineal_gain_m)s,
        ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography)
"""


def to_route_id(road_name):
    """'SR 410 ' -> '410', 'I-90; EB' -> '090', 'US 2; ROW' -> '002'. Text, never numbers."""
    match = re.search(r"(\d+)", road_name or "")
    return match.group(1).zfill(3) if match else None


def parse_culverts(esri_json):
    """Esri JSON points -> row dicts. Points without a location are skipped and counted."""
    rows, skipped = [], 0
    for feat in esri_json.get("features", []):
        a = feat.get("attributes") or {}
        g = feat.get("geometry") or {}
        if g.get("x") is None or g.get("y") is None or not a.get("Site_Num"):
            skipped += 1
            continue
        road = (a.get("Road_Name") or "").strip() or None
        rows.append(
            {
                "site_num": str(a["Site_Num"]).strip(),
                "road_name": road,
                "recorded_route_id": to_route_id(road),
                "srmp": a.get("MilePost_Meas"),
                "county": a.get("Cnty_Name"),
                "stream_name": a.get("Stream_Name"),
                "percent_passable": a.get("Percent_Passable_Desc"),
                "lineal_gain_m": a.get("LinealGain_Meas"),
                "lon": g["x"],
                "lat": g["y"],
            }
        )
    return rows, skipped


def fetch_culverts(session=None):
    params = {
        "where": WHERE,
        "outFields": ",".join(FIELDS),
        "returnGeometry": "true",
        "outSR": 4326,
    }
    return fetch_pages(FISH_URL, params, session)


def load():
    """Replace the culverts table with WSDOT's current King and Pierce barriers."""
    data = fetch_culverts()
    rows, skipped = parse_culverts(data)
    with psycopg.connect(database_url()) as conn:
        ensure_schema(conn)
        conn.execute("TRUNCATE culverts")
        with conn.cursor() as cur:
            cur.executemany(INSERT, rows)
        total = conn.execute("SELECT count(*) FROM culverts").fetchone()[0]
        located = conn.execute(f"SELECT count(*) FROM ({CULVERTS_SQL}) c WHERE arm IS NOT NULL")
        located = located.fetchone()[0]
    status = "MATCH" if total == len(rows) else "MISMATCH"
    print("Source: WSDOT Fish Passage barriers, King and Pierce counties")
    print(f"Barriers prepared: {len(rows)}  |  in table: {total}  ({status})")
    if skipped:
        print(f"Skipped (no location or site number): {skipped}")
    print(f"Located on their recorded state route: {located} of {total}")


def compare_to_reference(ours, reference):
    """Compare our route measures with ArcGIS Pro's, matched by site number.

    ours: {site_num: {"route_id", "arm", "distance_m"}} for located culverts.
    reference: ArcGIS Pro rows with site_num, route_id, route_measure, distance_from_route (ft).
    """
    diffs, route_mismatch, missing = [], [], []
    for ref in reference:
        site = str(ref["site_num"]).strip()
        mine = ours.get(site)
        if mine is None:
            missing.append(site)
            continue
        if mine["route_id"] != str(ref["route_id"]).strip().zfill(3):
            route_mismatch.append(site)
            continue
        diffs.append(
            {
                "site_num": site,
                "route_id": mine["route_id"],
                "arcgis_arm": float(ref["route_measure"]),
                "postgis_arm": mine["arm"],
                "arm_diff": abs(mine["arm"] - float(ref["route_measure"])),
                "arcgis_ft": float(ref["distance_from_route"]),
                "postgis_ft": mine["distance_m"] * FEET_PER_METER,
            }
        )
    sizes = [d["arm_diff"] for d in diffs]
    return {
        "compared": len(diffs),
        "missing": missing,
        "route_mismatch": route_mismatch,
        "within_001": sum(s <= 0.011 for s in sizes),  # ArcGIS values are rounded to 0.01 mi
        "within_005": sum(s <= 0.05 for s in sizes),
        "median_diff": statistics.median(sizes) if sizes else None,
        "largest": sorted(diffs, key=lambda d: d["arm_diff"], reverse=True)[:5],
    }


def compare(path):
    p = Path(path)
    if not p.exists():
        sys.exit(f"Error: file not found: {p}")
    with p.open(newline="", encoding="utf-8") as f:
        reference = list(csv.DictReader(f))
    with psycopg.connect(database_url(), row_factory=dict_row) as conn:
        rows = conn.execute(CULVERTS_SQL).fetchall()
    ours = {r["site_num"]: r for r in rows if r["arm"] is not None}
    result = compare_to_reference(ours, reference)
    n = result["compared"]
    print(f"ArcGIS Pro reference rows: {len(reference)}")
    print(f"Compared (same site, same route): {n}")
    print(f"Not in today's WSDOT data or not located here: {len(result['missing'])}")
    print(f"Located on a different route: {len(result['route_mismatch'])}")
    if n:
        print(f"Within 0.01 mile of ArcGIS Pro: {result['within_001']} of {n}")
        print(f"Within 0.05 mile of ArcGIS Pro: {result['within_005']} of {n}")
        print(f"Median difference: {result['median_diff']:.4f} miles")
        print("Largest differences:")
        for d in result["largest"]:
            print(
                f"  site {d['site_num']} on {d['route_id']}: ArcGIS {d['arcgis_arm']:.2f}, "
                f"PostGIS {d['postgis_arm']:.2f} (distance {d['arcgis_ft']:.0f} ft vs "
                f"{d['postgis_ft']:.0f} ft)"
            )


def main(argv=None):
    parser = argparse.ArgumentParser(prog="quakes-culverts", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("load", help="load King and Pierce barriers from WSDOT (replaces the table)")
    c = sub.add_parser("compare", help="compare route measures with ArcGIS Pro's results")
    c.add_argument("path", help="culvert_events.csv from the wa-highway-lrs project")
    args = parser.parse_args(argv)
    if args.command == "load":
        load()
    else:
        compare(args.path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
