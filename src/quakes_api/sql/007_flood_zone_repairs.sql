-- Remember which FEMA polygons were invalid and repaired with ST_MakeValid, so their
-- effect on the results can be measured.
ALTER TABLE flood_zones ADD COLUMN IF NOT EXISTS was_repaired boolean NOT NULL DEFAULT false;
