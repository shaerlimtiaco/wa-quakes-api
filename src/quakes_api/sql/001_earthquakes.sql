-- Earthquakes table. Safe to run more than once.
CREATE EXTENSION IF NOT EXISTS postgis;

CREATE TABLE IF NOT EXISTS earthquakes (
    id          text PRIMARY KEY,              -- USGS event id
    magnitude   double precision,
    place       text,
    occurred_at timestamptz NOT NULL,
    depth_km    double precision,
    url         text,
    geom        geography(Point, 4326) NOT NULL, -- lon/lat; distances come out in meters
    loaded_at   timestamptz NOT NULL DEFAULT now()
);

-- Spatial index: lets "within X km of this point" skip most rows instead of checking all.
CREATE INDEX IF NOT EXISTS earthquakes_geom_idx ON earthquakes USING GIST (geom);
CREATE INDEX IF NOT EXISTS earthquakes_time_idx ON earthquakes (occurred_at);
