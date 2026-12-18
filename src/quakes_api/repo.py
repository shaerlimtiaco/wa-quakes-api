"""All the SQL the API runs, in one place.

The API talks to this class, never to the database directly. That makes the
API easy to test: tests swap in a fake repository with known data.
"""

import os

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row

NEAR_SQL = """
SELECT id, magnitude, place, occurred_at, depth_km, url,
       ST_X(geom::geometry) AS lon, ST_Y(geom::geometry) AS lat,
       ST_Distance(geom, ST_MakePoint(%(lon)s, %(lat)s)::geography) / 1000 AS distance_km
FROM earthquakes
WHERE ST_DWithin(geom, ST_MakePoint(%(lon)s, %(lat)s)::geography, %(meters)s)
  AND (%(min_mag)s::float IS NULL OR magnitude >= %(min_mag)s::float)
ORDER BY distance_km
LIMIT %(limit)s
"""

ONE_SQL = """
SELECT id, magnitude, place, occurred_at, depth_km, url,
       ST_X(geom::geometry) AS lon, ST_Y(geom::geometry) AS lat
FROM earthquakes WHERE id = %(id)s
"""


class Repo:
    def __init__(self, url=None):
        load_dotenv()
        self.url = url or os.getenv("DATABASE_URL")
        if not self.url:
            raise RuntimeError("DATABASE_URL is not set. Copy .env.example to .env.")

    def _query(self, sql, params=None):
        with psycopg.connect(self.url, row_factory=dict_row) as conn:
            return conn.execute(sql, params or {}).fetchall()

    def count(self):
        return self._query("SELECT count(*) AS n FROM earthquakes")[0]["n"]

    def near(self, lat, lon, km, min_mag=None, limit=50):
        params = {"lat": lat, "lon": lon, "meters": km * 1000, "min_mag": min_mag, "limit": limit}
        return self._query(NEAR_SQL, params)

    def get(self, quake_id):
        rows = self._query(ONE_SQL, {"id": quake_id})
        return rows[0] if rows else None
