-- The USGS feed includes more than earthquakes: quarry blasts, explosions and other
-- events, plus events later marked deleted. Keep the type and review status, and count
-- only real earthquakes. Rows loaded before these columns existed have NULLs until the
-- next load, and are treated as earthquakes until then.
ALTER TABLE earthquakes ADD COLUMN IF NOT EXISTS event_type text;
ALTER TABLE earthquakes ADD COLUMN IF NOT EXISTS review_status text;

CREATE OR REPLACE VIEW real_earthquakes AS
SELECT * FROM earthquakes
WHERE coalesce(event_type, 'earthquake') = 'earthquake'
  AND coalesce(review_status, '') <> 'deleted';

-- City center points from the wa-hazards-dbt project's seed, so "near a city" means the
-- same thing in both projects.
CREATE TABLE IF NOT EXISTS city_centers (
    name    text PRIMARY KEY,
    county  text NOT NULL,
    geom    geography(Point, 4326) NOT NULL
);

INSERT INTO city_centers (name, county, geom) VALUES
    ('Seattle', 'King', ST_MakePoint(-122.3321, 47.6062)::geography),
    ('Tacoma', 'Pierce', ST_MakePoint(-122.4443, 47.2529)::geography),
    ('Federal Way', 'King', ST_MakePoint(-122.3126, 47.3223)::geography),
    ('Kent', 'King', ST_MakePoint(-122.2348, 47.3809)::geography),
    ('Auburn', 'King', ST_MakePoint(-122.2285, 47.3073)::geography),
    ('Renton', 'King', ST_MakePoint(-122.2171, 47.4829)::geography),
    ('Tukwila', 'King', ST_MakePoint(-122.2610, 47.4740)::geography),
    ('SeaTac', 'King', ST_MakePoint(-122.3016, 47.4436)::geography),
    ('Burien', 'King', ST_MakePoint(-122.3468, 47.4704)::geography),
    ('Des Moines', 'King', ST_MakePoint(-122.3243, 47.4018)::geography),
    ('Fife', 'Pierce', ST_MakePoint(-122.3571, 47.2393)::geography),
    ('Milton', 'Pierce', ST_MakePoint(-122.3132, 47.2482)::geography),
    ('Puyallup', 'Pierce', ST_MakePoint(-122.2929, 47.1854)::geography),
    ('Lakewood', 'Pierce', ST_MakePoint(-122.5185, 47.1718)::geography)
ON CONFLICT (name) DO NOTHING;
