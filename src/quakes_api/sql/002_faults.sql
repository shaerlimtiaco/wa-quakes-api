-- USGS Quaternary faults (Washington). Safe to run more than once.
CREATE TABLE IF NOT EXISTS faults (
    id           serial PRIMARY KEY,
    fault_id     text,
    fault_name   text,
    section_name text,
    location     text,
    line_type    text,                      -- e.g. Well constrained, Moderately constrained, Inferred
    age          text,                      -- most recent deformation, e.g. <15,000 (years)
    slip_rate    text,
    slip_sense   text,
    fault_class  text,
    fault_url    text,
    geom         geography(MultiLineString, 4326) NOT NULL
);

CREATE INDEX IF NOT EXISTS faults_geom_idx ON faults USING GIST (geom);
