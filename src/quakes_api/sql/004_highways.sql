-- Washington state highway routes from WSDOT's linear referencing system (LRS).
-- Each route can have several parts, so each part is its own row.
-- The geometry keeps WSDOT's M values: the route measure at every vertex.
-- These measures are accumulated route miles (ARM), not posted mileposts (SRMP).
-- geometry (not geography) because PostGIS's linear referencing functions need it.
CREATE TABLE IF NOT EXISTS highway_routes (
    id        serial PRIMARY KEY,
    route_id  text NOT NULL,          -- '005', '099', '410': text, so leading zeros survive
    part      integer NOT NULL,
    geom      geometry(LineStringM, 4326) NOT NULL
);

CREATE INDEX IF NOT EXISTS highway_routes_geom_idx ON highway_routes USING GIST (geom);
CREATE INDEX IF NOT EXISTS highway_routes_route_idx ON highway_routes (route_id);
