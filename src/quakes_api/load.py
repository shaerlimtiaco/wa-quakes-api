"""quakes-load: create the table and load USGS earthquakes into PostGIS.

Examples:
    quakes-load                      # last 30 days from USGS
    quakes-load --days 90
    quakes-load --file archive/usgs_20261201.geojson.gz
"""

import argparse
import os
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv

from quakes_api.usgs import fetch_washington, parse_features, read_file, window_start

# The SQL files ship inside the package, so they are found wherever the package is installed.
# They run in name order (001, 002, ...), so each new table gets the next number.
SQL_DIR = Path(__file__).resolve().parent / "sql"

UPSERT = """
INSERT INTO earthquakes (id, magnitude, place, occurred_at, depth_km, url, event_type,
                         review_status, geom)
VALUES (%(id)s, %(magnitude)s, %(place)s, %(occurred_at)s, %(depth_km)s, %(url)s,
        %(event_type)s, %(review_status)s,
        ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326)::geography)
ON CONFLICT (id) DO UPDATE SET
    magnitude = EXCLUDED.magnitude, place = EXCLUDED.place,
    occurred_at = EXCLUDED.occurred_at, depth_km = EXCLUDED.depth_km,
    url = EXCLUDED.url, event_type = EXCLUDED.event_type,
    review_status = EXCLUDED.review_status, geom = EXCLUDED.geom, loaded_at = now()
"""


def database_url():
    load_dotenv()
    url = os.getenv("DATABASE_URL")
    if not url:
        sys.exit("Error: DATABASE_URL is not set. Copy .env.example to .env and fill it in.")
    return url


def ensure_schema(conn):
    """Create every table and index that doesn't exist yet (runs each sql/*.sql file in order)."""
    for sql_file in sorted(SQL_DIR.glob("*.sql")):
        conn.execute(sql_file.read_text())


def upsert_rows(conn, rows):
    """Insert new earthquakes and update ones already in the table.

    Returns how many of these rows are now in the table (should equal len(rows)).
    """
    with conn.cursor() as cur:
        cur.executemany(UPSERT, rows)
    ids = [r["id"] for r in rows]
    return conn.execute("SELECT count(*) FROM earthquakes WHERE id = ANY(%s)", (ids,)).fetchone()[0]


def remove_older_than(conn, cutoff):
    """Delete events that happened before `cutoff`, and say how many went.

    The USGS feed only covers the window, so an older event can never be refreshed:
    it would sit in the table while the map says "last 30 days".
    """
    return conn.execute("DELETE FROM earthquakes WHERE occurred_at < %s", (cutoff,)).rowcount


def main(argv=None):
    parser = argparse.ArgumentParser(prog="quakes-load", description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=30, help="days of data to fetch (default 30)")
    parser.add_argument("--file", help="load a saved .geojson or .geojson.gz file instead")
    args = parser.parse_args(argv)

    geojson = read_file(args.file) if args.file else fetch_washington(days=args.days)
    rows = parse_features(geojson)
    source = args.file or f"USGS, last {args.days} days"
    print(f"Source: {source}")
    print(f"Features in source: {len(geojson.get('features', []))}  |  valid rows: {len(rows)}")

    with psycopg.connect(database_url()) as conn:
        ensure_schema(conn)
        loaded = upsert_rows(conn, rows)
        # A saved file is a snapshot of its own window, so only a live download prunes.
        removed = None if args.file else remove_older_than(conn, window_start(args.days))
        total = conn.execute("SELECT count(*) FROM earthquakes").fetchone()[0]

        kinds = conn.execute(
            "SELECT coalesce(event_type, 'unknown'), count(*) FROM earthquakes"
            " GROUP BY 1 ORDER BY 2 DESC"
        ).fetchall()
        real = conn.execute("SELECT count(*) FROM real_earthquakes").fetchone()[0]

    status = "MATCH" if loaded == len(rows) else "MISMATCH"
    print(f"Rows from this load now in table: {loaded}  ({status})")
    if removed is not None:
        print(f"Removed events older than the {args.days}-day window: {removed}")
    print(f"Table total: {total}  ({', '.join(f'{k}: {n}' for k, n in kinds)})")
    print(f"Counted as earthquakes (not blasts, explosions or deleted events): {real}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
