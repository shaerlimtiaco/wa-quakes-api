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
FROM real_earthquakes
WHERE ST_DWithin(geom, ST_MakePoint(%(lon)s, %(lat)s)::geography, %(meters)s)
  AND (%(min_mag)s::float IS NULL OR magnitude >= %(min_mag)s::float)
ORDER BY distance_km
LIMIT %(limit)s
"""

ONE_SQL = """
SELECT id, magnitude, place, occurred_at, depth_km, url, event_type,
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
# The measure is read in UTM zone 10N meters (EPSG:32610), not in longitude/latitude
# degrees. In degrees, a degree of longitude is shorter than a degree of latitude here,
# which skews which spot on a diagonal route counts as "closest" and shifts the measure
# for points off the route (found by comparing with ArcGIS Pro: up to 0.04 mile).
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
           ST_InterpolatePoint(ST_Transform(c.geom, 32610), ST_Transform(p.pt, 32610)) AS arm,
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


# Each fish passage barrier located on its RECORDED route only, within 1,000 feet
# (304.8 m), like ArcGIS Pro's Locate Features Along Routes in the wa-highway-lrs
# project. A barrier recorded on SR 99 is never snapped to I-5 just because I-5 is
# closer. Barriers that can't be located come back with arm = NULL.
CULVERTS_SQL = """
SELECT c.site_num, c.road_name, c.recorded_route_id, c.srmp, c.county, c.stream_name,
       c.percent_passable, c.lineal_gain_m,
       ST_X(c.geom::geometry) AS lon, ST_Y(c.geom::geometry) AS lat,
       loc.route_id, loc.arm, loc.distance_m
FROM culverts c
LEFT JOIN LATERAL (
    SELECT h.route_id,
           ST_InterpolatePoint(ST_Transform(h.geom, 32610), ST_Transform(c.geom::geometry, 32610))
               AS arm,
           ST_Distance(ST_Force2D(h.geom)::geography, c.geom) AS distance_m
    FROM highway_routes h
    WHERE h.route_id = c.recorded_route_id
    ORDER BY ST_Distance(ST_Force2D(h.geom)::geography, c.geom)
    LIMIT 1
) loc ON loc.distance_m <= 304.8
ORDER BY c.site_num
"""


# ---------------------------------------------------------------------------
# Flood exposure. Everything is in EPSG:2927 (State Plane South, US feet), like the
# original analysis. 27,878,400 square feet = 1 square mile; 3,280.84 feet = 1 km.

# Recompute the exposure table: for each building point, its city and its highest
# flood risk (100-year beats 500-year beats levee-protected), then land area by risk.
EXPOSURE_SQL = """
INSERT INTO city_flood_exposure (name, year_100, year_500, levee, total, all_buildings,
                                 city_sqmi, sqmi_100, sqmi_500, sqmi_levee)
WITH pts AS (
    SELECT b.id, c.name, b.geom
    FROM buildings b JOIN cities c ON ST_Within(b.geom, c.geom)
),
hits AS (
    SELECT p.id, p.name, min(z.priority) AS priority
    FROM pts p JOIN flood_zones z ON ST_Within(p.geom, z.geom)
    GROUP BY p.id, p.name
),
building_counts AS (
    SELECT name,
           count(*) FILTER (WHERE priority = 1) AS year_100,
           count(*) FILTER (WHERE priority = 2) AS year_500,
           count(*) FILTER (WHERE priority = 3) AS levee,
           count(*) AS total
    FROM hits GROUP BY name
),
all_counts AS (SELECT name, count(*) AS n FROM pts GROUP BY name),
land AS (
    SELECT c.name,
           sum(ST_Area(ST_Intersection(c.geom, z.geom))) FILTER (WHERE z.priority = 1) AS a100,
           sum(ST_Area(ST_Intersection(c.geom, z.geom))) FILTER (WHERE z.priority = 2) AS a500,
           sum(ST_Area(ST_Intersection(c.geom, z.geom))) FILTER (WHERE z.priority = 3) AS alev
    FROM cities c JOIN flood_zones z ON ST_Intersects(c.geom, z.geom)
    GROUP BY c.name
)
SELECT c.name,
       coalesce(bc.year_100, 0), coalesce(bc.year_500, 0), coalesce(bc.levee, 0),
       coalesce(bc.total, 0), coalesce(ac.n, 0),
       ST_Area(c.geom) / 27878400,
       coalesce(l.a100, 0) / 27878400, coalesce(l.a500, 0) / 27878400,
       coalesce(l.alev, 0) / 27878400
FROM cities c
LEFT JOIN building_counts bc ON bc.name = c.name
LEFT JOIN all_counts ac ON ac.name = c.name
LEFT JOIN land l ON l.name = c.name
"""

# The highest-risk flood zone at a point (if any) and the city it's in (if any).
FLOOD_AT_SQL = """
WITH p AS (SELECT ST_Transform(ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326), 2927) AS pt)
SELECT z.risk, z.fld_zone, z.zone_subty,
       (SELECT c.name FROM cities c WHERE ST_Within(p.pt, c.geom) LIMIT 1) AS city
FROM p
LEFT JOIN LATERAL (
    SELECT risk, fld_zone, zone_subty FROM flood_zones
    WHERE ST_Within(p.pt, geom) ORDER BY priority LIMIT 1
) z ON true
"""

# Flood zones near a point, clipped to a circle so a huge river floodplain only sends
# the part near the click, and simplified to 10 feet for drawing.
# ST_ForcePolygonCW makes outer rings clockwise and holes counterclockwise. The ArcGIS
# Maps SDK reads ring direction to tell a hole from a shape: a hole drawn the wrong way
# round is filled in, which once painted a floodway's hole over farmland.
FLOOD_ZONES_NEAR_SQL = """
WITH p AS (
    SELECT ST_Buffer(ST_Transform(ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326), 2927),
                     %(feet)s, 32) AS circle
)
SELECT z.id, z.risk, z.fld_zone, z.zone_subty,
       ST_AsGeoJSON(ST_ForcePolygonCW(ST_Transform(
           ST_SimplifyPreserveTopology(ST_Intersection(z.geom, p.circle), 10), 4326)), 6)::json
           AS geometry
FROM flood_zones z, p
WHERE ST_Intersects(z.geom, p.circle)
ORDER BY z.priority
LIMIT %(limit)s
"""

CITY_EXPOSURE_SQL = """
SELECT e.*,
       ST_AsGeoJSON(ST_ForcePolygonCW(ST_Transform(ST_SimplifyPreserveTopology(c.geom, 50), 4326)),
                    5)::json AS geometry
FROM city_flood_exposure e JOIN cities c ON c.name = e.name
ORDER BY e.total DESC, e.name
"""


# Earthquakes near each city center, the same question as the wa-hazards-dbt project.
# Every city comes back, including cities with none (a left join). One earthquake can be
# near several cities, so the per-city counts overlap: DISTINCT_QUAKES_SQL gives the true
# number of different earthquakes.
CITY_QUAKES_SQL = """
SELECT c.name, c.county,
       count(q.id)          AS earthquakes,
       max(q.magnitude)     AS strongest_magnitude,
       max(q.occurred_at)   AS most_recent_at
FROM city_centers c
LEFT JOIN real_earthquakes q ON ST_DWithin(c.geom, q.geom, %(meters)s)
GROUP BY c.name, c.county
ORDER BY count(q.id) DESC, c.name
"""

DISTINCT_QUAKES_SQL = """
SELECT count(DISTINCT q.id) AS distinct_earthquakes, count(*) AS city_earthquake_pairs,
       max(ST_Distance(c.geom, q.geom)) / 1609.344 AS max_distance_mi
FROM city_centers c JOIN real_earthquakes q ON ST_DWithin(c.geom, q.geom, %(meters)s)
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
        return self._query("SELECT count(*) AS n FROM real_earthquakes")[0]["n"]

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
        FROM real_earthquakes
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

    def culverts(self):
        return self._query(CULVERTS_SQL)

    def flood_at(self, lat, lon):
        return self._query(FLOOD_AT_SQL, {"lat": lat, "lon": lon})[0]

    def flood_zones_near(self, lat, lon, km, limit=400):
        params = {"lat": lat, "lon": lon, "feet": km * 3280.8399, "limit": limit}
        return self._query(FLOOD_ZONES_NEAR_SQL, params)

    def city_exposure(self):
        return self._query(CITY_EXPOSURE_SQL)

    def city_earthquakes(self, miles):
        params = {"meters": miles * 1609.344}
        return self._query(CITY_QUAKES_SQL, params), self._query(DISTINCT_QUAKES_SQL, params)[0]
