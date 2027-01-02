-- The ISO of a film is what its maker advertises: one value, kept as equal bounds, or a range.
-- films.key keeps its form for one value, so no key changes; see films.key().
ALTER TABLE films ADD COLUMN iso_min INTEGER CHECK (iso_min > 0);
ALTER TABLE films ADD COLUMN iso_max INTEGER CHECK (
    (iso_min IS NULL) = (iso_max IS NULL) AND (iso_min IS NULL OR iso_min <= iso_max)
);
UPDATE films SET iso_min = iso, iso_max = iso;
ALTER TABLE films DROP COLUMN iso;
-- The exposure index the photographer chose. NULL for existing rolls: nothing is guessed.
ALTER TABLE rolls ADD COLUMN exposure_index INTEGER CHECK (exposure_index > 0);
