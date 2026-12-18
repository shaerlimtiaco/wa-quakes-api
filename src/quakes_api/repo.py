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


FAULTS_NEAR_SQL = """
WITH p AS (SELECT ST_MakePoint(%(lon)s, %(lat)s)::geography AS pt)
SELECT f.id, f.fault_id, f.fault_name, f.section_name, f.line_type, f.age, f.slip_rate,
       f.slip_sense, f.fault_class, f.fault_url,
       ST_AsGeoJSON(f.geom)::json AS geometry,
       ST_Distance(f.geom, p.pt) / 1000 AS distance_km
FROM faults f, p
WHERE ST_DWithin(f.geom, p.pt, %(meters)s)
ORDER BY distance_km
LIMIT %(limit)s
"""


# Each magnetic edge with its nearest mapped fault. "avg_km" measures how closely the
# whole edge follows a fault: the average, over every point along the edge, of the
# distance to the nearest fault. "min_km" is the single closest approach.
EDGES_SQL = """
SELECT e.edge_id, e.length_km, e.mean_gradient_nt_per_km, e.method,
       ST_AsGeoJSON(e.geom)::json AS geometry,
       nearest.fault_name AS nearest_fault,
       nearest.min_km,
       (SELECT avg(d.km) FROM (
            SELECT (SELECT ST_Distance(f.geom, pt.geom::geography) / 1000
                    FROM faults f
                    ORDER BY f.geom <-> pt.geom::geography
                    LIMIT 1) AS km
            FROM ST_DumpPoints(e.geom::geometry) AS pt) AS d) AS avg_km
FROM magnetic_edges e
LEFT JOIN LATERAL (
    SELECT f.fault_name, ST_Distance(f.geom, e.geom) / 1000 AS min_km
    FROM faults f
    ORDER BY f.geom <-> e.geom
    LIMIT 1
) AS nearest ON true
ORDER BY e.edge_id
"""


# Linear referencing: which state highway is near a point, and at what route measure?
# Step 1 shortlists the 20 nearest route parts by bounding box (fast, uses the index).
# Step 2 measures true distance in meters, keeps parts within the limit, and gives one
# answer per route (the closest part), so a spot where two routes overlap returns both.
LOCATE_SQL = """
WITH p AS (SELECT ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326) AS pt),
candidates AS (
    SELECT h.route_id, h.geom
    FROM highway_routes h, p
    ORDER BY h.geom <-> p.pt
    LIMIT 20
),
measured AS (
    SELECT c.route_id,
           ST_InterpolatePoint(c.geom, p.pt) AS arm,
           ST_Distance(ST_Force2D(c.geom)::geography, p.pt::geography) AS distance_m
    FROM candidates c, p
)
SELECT DISTINCT ON (route_id) route_id, arm, distance_m
FROM measured
WHERE distance_m <= %(max_m)s
ORDER BY route_id, distance_m
"""

# The reverse: given a route and a measure, where is it on the map?
POINT_SQL = """
SELECT ST_X(pt) AS lon, ST_Y(pt) AS lat
FROM (
    SELECT ST_GeometryN(ST_LocateAlong(geom, %(arm)s), 1) AS pt
    FROM highway_routes
    WHERE route_id = %(route_id)s
      AND %(arm)s BETWEEN least(ST_M(ST_StartPoint(geom)), ST_M(ST_EndPoint(geom)))
                      AND greatest(ST_M(ST_StartPoint(geom)), ST_M(ST_EndPoint(geom)))
) found
WHERE pt IS NOT NULL
LIMIT 1
"""

ROUTE_RANGE_SQL = """
SELECT min(least(ST_M(ST_StartPoint(geom)), ST_M(ST_EndPoint(geom)))) AS start_arm,
       max(greatest(ST_M(ST_StartPoint(geom)), ST_M(ST_EndPoint(geom)))) AS end_arm
FROM highway_routes WHERE route_id = %(route_id)s
"""

# All routes, simplified for drawing on a map (about 100 m detail, no measures).
ROUTES_SQL = """
SELECT route_id,
       ST_AsGeoJSON(ST_Simplify(ST_Collect(ST_Force2D(geom)), 0.001), 5)::json AS geometry
FROM highway_routes
GROUP BY route_id
ORDER BY route_id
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

    def faults_near(self, lat, lon, km, limit=200):
        params = {"lat": lat, "lon": lon, "meters": km * 1000, "limit": limit}
        return self._query(FAULTS_NEAR_SQL, params)

    def magnetic_edges(self):
        return self._query(EDGES_SQL)

    def stats(self):
        sql = """
        SELECT count(*)                          AS total,
               max(magnitude)                    AS largest_magnitude,
               round(avg(depth_km)::numeric, 1)  AS average_depth_km
        FROM earthquakes
        """
        return self._query(sql)[0]

    def locate_highway(self, lat, lon, max_m):
        rows = self._query(LOCATE_SQL, {"lat": lat, "lon": lon, "max_m": max_m})
        return sorted(rows, key=lambda r: r["distance_m"])

    def highway_point(self, route_id, arm):
        rows = self._query(POINT_SQL, {"route_id": route_id, "arm": arm})
        return rows[0] if rows else None

    def route_range(self, route_id):
        row = self._query(ROUTE_RANGE_SQL, {"route_id": route_id})[0]
        return None if row["start_arm"] is None else row

    def highway_routes(self):
        return self._query(ROUTES_SQL)
