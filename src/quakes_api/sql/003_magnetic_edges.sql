-- Magnetic edges traced from the 1973 USGS Puget Sound aeromagnetic survey
-- (tilt angle = 0 on the reduced-to-pole grid). Safe to run more than once.
CREATE TABLE IF NOT EXISTS magnetic_edges (
    edge_id                 integer PRIMARY KEY,
    length_km               double precision,
    mean_gradient_nt_per_km double precision,
    method                  text,
    geom                    geography(LineString, 4326) NOT NULL
);

CREATE INDEX IF NOT EXISTS magnetic_edges_geom_idx ON magnetic_edges USING GIST (geom);
