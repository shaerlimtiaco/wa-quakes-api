-- WSDOT fish passage barriers (culverts that block salmon) in King and Pierce counties.
-- recorded_route_id comes from WSDOT's own road name ('SR 410' -> '410', 'I-90; EB' -> '090').
-- Each barrier is located only on its recorded route, never on whichever route is closest.
CREATE TABLE IF NOT EXISTS culverts (
    site_num           text PRIMARY KEY,
    road_name          text,
    recorded_route_id  text,
    srmp               double precision,   -- WSDOT's recorded (posted) milepost
    county             text,
    stream_name        text,
    percent_passable   text,
    lineal_gain_m      double precision,   -- upstream habitat opened if fixed, in meters
    geom               geography(Point, 4326) NOT NULL
);

CREATE INDEX IF NOT EXISTS culverts_geom_idx ON culverts USING GIST (geom);
