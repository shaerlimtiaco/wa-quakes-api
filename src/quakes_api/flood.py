"""quakes-flood: load FEMA flood zones, cities and buildings, and recompute exposure.

Reproduces the flood exposure analysis from the postgis-pipeline and
south-king-flood-risk projects inside this database, then checks the results
against the numbers those projects published.

Examples:
    quakes-flood load DATA_FOLDER        (cities, flood zones, buildings, then analyze)
    quakes-flood zones DATA_FOLDER       (only flood zones, then analyze)
    quakes-flood buildings DATA_FOLDER   (only buildings, then analyze)
    quakes-flood analyze                 (recompute exposure from what's loaded)
    quakes-flood compare --buildings flood_buildings_by_city.csv --land flood_by_city.csv

DATA_FOLDER holds puget_sound_cities.geojson, Washington.geojson and one folder per
county with FEMA's S_FLD_HAZ_AR.shp.
"""

import argparse
import csv
import sys
import time
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from quakes_api.load import database_url, ensure_schema
from quakes_api.repo import EXPOSURE_SQL

SQFT_PER_SQMI = 27878400
HUNDRED_YEAR_ZONES = {"A", "AE", "AH", "AO", "VE"}

CITY_INSERT = "INSERT INTO cities (name, geom) VALUES (%s, ST_Multi(ST_GeomFromWKB(%s, 2927)))"
ZONE_INSERT = """
INSERT INTO flood_zones (fld_zone, zone_subty, priority, risk, geom)
VALUES (%s, %s, %s, %s, ST_Multi(ST_GeomFromWKB(%s, 2927)))
"""


def text(value):
    """A value from a data file as text. Missing values become "".

    pandas reads an empty text cell as NaN, a float, not None, so `value or ""`
    isn't enough: NaN counts as true and has no string methods.
    """
    return value if isinstance(value, str) else ""


def classify(fld_zone, zone_subty):
    """FEMA zone -> (priority, risk), or (None, None) for no mapped flood risk.

    Same rules as the original analysis: 100-year zones first, then the 0.2 percent
    annual chance (500-year) area, then areas with reduced risk due to a levee.
    """
    subtype = text(zone_subty).upper()
    if text(fld_zone).strip().upper() in HUNDRED_YEAR_ZONES:
        return 1, "100-year"
    if subtype.startswith("0.2 PCT"):
        return 2, "500-year"
    if "LEVEE" in subtype:
        return 3, "Levee-protected"
    return None, None


def load_cities(conn, path):
    import geopandas as gpd
    import shapely

    cities = gpd.read_file(path).to_crs(2927)
    conn.execute("TRUNCATE cities")
    rows = [(r.NAME, shapely.to_wkb(r.geometry)) for r in cities.itertuples()]
    with conn.cursor() as cur:
        cur.executemany(CITY_INSERT, rows)
    return len(rows)


def load_zones(conn, paths):
    import geopandas as gpd
    import shapely

    conn.execute("TRUNCATE flood_zones RESTART IDENTITY")
    read, kept = 0, 0
    for path in paths:
        zones = gpd.read_file(path, columns=["FLD_ZONE", "ZONE_SUBTY"]).to_crs(2927)
        read += len(zones)
        rows = []
        for z in zones.itertuples():
            priority, risk = classify(z.FLD_ZONE, z.ZONE_SUBTY)
            if priority is None or z.geometry is None:
                continue
            rows.append(
                (
                    text(z.FLD_ZONE) or None,
                    text(z.ZONE_SUBTY) or None,
                    priority,
                    risk,
                    shapely.to_wkb(z.geometry),
                )
            )
        with conn.cursor() as cur:
            cur.executemany(ZONE_INSERT, rows)
        kept += len(rows)
    fixed = conn.execute(
        "UPDATE flood_zones SET geom = ST_Multi(ST_CollectionExtract(ST_MakeValid(geom), 3)),"
        " was_repaired = true WHERE NOT ST_IsValid(geom)"
    ).rowcount
    return read, kept, fixed


def building_points(buildings_path, cities_path):
    """One point inside each building's footprint, in EPSG:2927, as (x, y) pairs.

    Reading the statewide building file takes a long time, so the points are saved
    next to it (building_points_2927.csv) and reused on the next run.
    """
    import geopandas as gpd

    cache = Path(buildings_path).with_name("building_points_2927.csv")
    if cache.exists():
        print(f"  Using saved building points: {cache.name}")
        with cache.open(newline="") as f:
            return [(float(x), float(y)) for x, y in csv.reader(f)]

    # The same box as the original analysis: the cities' bounds in longitude/latitude.
    bbox = tuple(gpd.read_file(cities_path).to_crs(4326).total_bounds)
    start = time.time()
    buildings = gpd.read_file(buildings_path, bbox=bbox)
    print(f"  Read {len(buildings)} buildings ({time.time() - start:.0f} s)")
    start = time.time()
    points = buildings.to_crs(2927).representative_point()
    pairs = [(pt.x, pt.y) for pt in points]
    with cache.open("w", newline="") as f:
        csv.writer(f).writerows((repr(x), repr(y)) for x, y in pairs)
    print(f"  Computed and saved points ({time.time() - start:.0f} s)")
    return pairs


def load_buildings(buildings_path, cities_path):
    """Replace the buildings table. The slow file reading happens before the database
    transaction opens: Neon ends a transaction that sits idle for 5 minutes."""
    pairs = building_points(buildings_path, cities_path)
    start = time.time()
    with psycopg.connect(database_url()) as conn:
        ensure_schema(conn)
        conn.execute("TRUNCATE buildings RESTART IDENTITY")
        with conn.cursor() as cur, cur.copy("COPY buildings (geom) FROM STDIN") as copy:
            for x, y in pairs:
                copy.write_row((f"SRID=2927;POINT({x!r} {y!r})",))
        stored = conn.execute("SELECT count(*) FROM buildings").fetchone()[0]
    status = "MATCH" if len(pairs) == stored else "MISMATCH"
    print(f"Buildings: {len(pairs)} in the cities' box  |  {stored} in table  ({status})")
    print(f"  (sent and saved in {time.time() - start:.0f} s)")


def run_analysis():
    print("Recomputing exposure (this can take a few minutes)...")
    start = time.time()
    with psycopg.connect(database_url()) as conn:
        rows = analyze(conn)
    print(f"Exposure computed for {rows} cities ({time.time() - start:.0f} s)")


def analyze(conn):
    conn.execute("TRUNCATE city_flood_exposure")
    conn.execute(EXPOSURE_SQL)
    return conn.execute("SELECT count(*) FROM city_flood_exposure").fetchone()[0]


def find_files(folder):
    data = Path(folder)
    paths = {
        "cities": data / "puget_sound_cities.geojson",
        "buildings": data / "Washington.geojson",
        "zones": sorted(data.glob("*/S_FLD_HAZ_AR.shp")),
    }
    for key in ("cities", "buildings"):
        if not paths[key].exists():
            sys.exit(f"Error: file not found: {paths[key]}")
    if not paths["zones"]:
        sys.exit(f"Error: no */S_FLD_HAZ_AR.shp folders in {data}")
    return paths


def load(folder):
    """Everything, in steps that each save their own work."""
    paths = find_files(folder)
    with psycopg.connect(database_url()) as conn:
        ensure_schema(conn)
        n = load_cities(conn, paths["cities"])
        stored = conn.execute("SELECT count(*) FROM cities").fetchone()[0]
        print(
            f"Cities: {n} in file  |  {stored} in table  ({'MATCH' if n == stored else 'MISMATCH'})"
        )
        conn.commit()

        read, kept, fixed = load_zones(conn, paths["zones"])
        stored = conn.execute("SELECT count(*) FROM flood_zones").fetchone()[0]
        status = "MATCH" if kept == stored else "MISMATCH"
        print(f"Flood zone polygons read: {read} from {len(paths['zones'])} counties")
        print(f"With mapped flood risk (kept): {kept}  |  in table: {stored}  ({status})")
        if fixed:
            print(f"Invalid polygons repaired with ST_MakeValid: {fixed}")
    load_buildings_step(folder, paths)


def load_zones_step(folder):
    """Reload only the flood zones (minutes, not an hour), then reanalyze."""
    paths = find_files(folder)
    with psycopg.connect(database_url()) as conn:
        ensure_schema(conn)
        read, kept, fixed = load_zones(conn, paths["zones"])
        stored = conn.execute("SELECT count(*) FROM flood_zones").fetchone()[0]
    status = "MATCH" if kept == stored else "MISMATCH"
    print(f"Flood zone polygons read: {read} from {len(paths['zones'])} counties")
    print(f"With mapped flood risk (kept): {kept}  |  in table: {stored}  ({status})")
    print(f"Invalid polygons repaired with ST_MakeValid: {fixed}")
    run_analysis()


def load_buildings_step(folder, paths=None):
    paths = paths or find_files(folder)
    print("Buildings (the first run reads a very large file; later runs reuse the points)...")
    load_buildings(paths["buildings"], paths["cities"])
    run_analysis()


def compare_exposure(ours, buildings_ref, land_ref):
    """Compare recomputed exposure with the published numbers.

    ours: {name: row from city_flood_exposure}
    buildings_ref: rows with name, year_100, year_500, levee, total (postgis-pipeline)
    land_ref: rows with NAME, pct_100yr, pct_500yr, pct_levee (south-king-flood-risk)
    """
    building_rows, land_rows = [], []
    for ref in buildings_ref:
        mine = ours.get(ref["name"])
        fields = ("year_100", "year_500", "levee", "total")
        got = {f: (mine[f] if mine else None) for f in fields}
        want = {f: int(ref[f]) for f in fields}
        building_rows.append({"name": ref["name"], "want": want, "got": got, "match": got == want})
    for ref in land_ref:
        mine = ours.get(ref["NAME"])
        if mine is None:
            land_rows.append({"name": ref["NAME"], "match": False, "pairs": []})
            continue
        pairs = []
        for field, area in (
            ("pct_100yr", "sqmi_100"),
            ("pct_500yr", "sqmi_500"),
            ("pct_levee", "sqmi_levee"),
        ):
            got = round(mine[area] / mine["city_sqmi"] * 100, 1)
            pairs.append((field, float(ref[field]), got))
        land_rows.append(
            {"name": ref["NAME"], "pairs": pairs, "match": all(w == g for _, w, g in pairs)}
        )
    return {
        "buildings": building_rows,
        "buildings_matched": sum(r["match"] for r in building_rows),
        "land": land_rows,
        "land_matched": sum(r["match"] for r in land_rows),
    }


def read_csv(path):
    p = Path(path)
    if not p.exists():
        sys.exit(f"Error: file not found: {p}")
    with p.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def compare(buildings_path, land_path):
    buildings_ref = read_csv(buildings_path)
    land_ref = read_csv(land_path) if land_path else []
    with psycopg.connect(database_url(), row_factory=dict_row) as conn:
        ours = {r["name"]: r for r in conn.execute("SELECT * FROM city_flood_exposure")}
    if not ours:
        sys.exit("No exposure results in this database yet. Run `quakes-flood load` first.")
    result = compare_exposure(ours, buildings_ref, land_ref)
    print(
        f"Buildings in flood zones, by city: {result['buildings_matched']} of "
        f"{len(result['buildings'])} cities match exactly"
    )
    for r in result["buildings"]:
        mark = "ok " if r["match"] else "DIFF"
        w, g = r["want"], r["got"]
        print(
            f"  {mark} {r['name']:<12} published {w['year_100']}/{w['year_500']}/{w['levee']}"
            f" = {w['total']}   here {g['year_100']}/{g['year_500']}/{g['levee']} = {g['total']}"
        )
    if land_ref:
        print(
            f"Land in flood zones (percent of city): {result['land_matched']} of "
            f"{len(result['land'])} cities match"
        )
        for r in result["land"]:
            mark = "ok " if r["match"] else "DIFF"
            text = "  ".join(f"{f[4:]} {w} vs {g}" for f, w, g in r["pairs"])
            print(f"  {mark} {r['name']:<12} {text}")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="quakes-flood", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("load", help="load cities, flood zones and buildings, then analyze")
    p.add_argument("folder", help="folder with the city, building and FEMA files")
    z = sub.add_parser("zones", help="load only the flood zones, then analyze")
    z.add_argument("folder", help="folder with the city, building and FEMA files")
    b = sub.add_parser("buildings", help="load only the buildings, then analyze")
    b.add_argument("folder", help="folder with the city, building and FEMA files")
    sub.add_parser("analyze", help="recompute the exposure table")
    c = sub.add_parser("compare", help="compare exposure with the published results")
    c.add_argument("--buildings", required=True, help="flood_buildings_by_city.csv")
    c.add_argument("--land", help="flood_by_city.csv (optional)")
    args = parser.parse_args(argv)
    if args.command == "load":
        load(args.folder)
    elif args.command == "zones":
        load_zones_step(args.folder)
    elif args.command == "buildings":
        load_buildings_step(args.folder)
    elif args.command == "analyze":
        run_analysis()
    else:
        compare(args.buildings, args.land)
    return 0


if __name__ == "__main__":
    sys.exit(main())
