-- FEMA flood exposure for 14 Seattle-Tacoma cities.
-- Stored in Washington State Plane South (EPSG:2927, US feet), the same coordinate
-- system as the original analysis, so areas and point-in-polygon results match it.

CREATE TABLE IF NOT EXISTS cities (
    name  text PRIMARY KEY,
    geom  geometry(MultiPolygon, 2927) NOT NULL
);
CREATE INDEX IF NOT EXISTS cities_geom_idx ON cities USING GIST (geom);

-- Only polygons with mapped flood risk are kept:
-- priority 1 = 100-year floodplain, 2 = 500-year, 3 = levee-protected.
CREATE TABLE IF NOT EXISTS flood_zones (
    id          serial PRIMARY KEY,
    fld_zone    text,
    zone_subty  text,
    priority    smallint NOT NULL,
    risk        text NOT NULL,
    geom        geometry(MultiPolygon, 2927) NOT NULL
);
CREATE INDEX IF NOT EXISTS flood_zones_geom_idx ON flood_zones USING GIST (geom);

-- One point per building (a point guaranteed to be inside its footprint).
CREATE TABLE IF NOT EXISTS buildings (
    id    bigserial PRIMARY KEY,
    geom  geometry(Point, 2927) NOT NULL
);
CREATE INDEX IF NOT EXISTS buildings_geom_idx ON buildings USING GIST (geom);

-- Results of the exposure analysis, recomputed by `quakes-flood analyze`.
CREATE TABLE IF NOT EXISTS city_flood_exposure (
    name             text PRIMARY KEY,
    year_100         integer NOT NULL,
    year_500         integer NOT NULL,
    levee            integer NOT NULL,
    total            integer NOT NULL,
    all_buildings    integer NOT NULL,
    city_sqmi        double precision NOT NULL,
    sqmi_100         double precision NOT NULL,
    sqmi_500         double precision NOT NULL,
    sqmi_levee       double precision NOT NULL,
    computed_at      timestamptz NOT NULL DEFAULT now()
);
