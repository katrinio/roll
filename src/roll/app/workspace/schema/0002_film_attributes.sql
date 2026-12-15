-- A film is its name, nominal ISO and format. Existing films keep NULLs: nothing is guessed.
-- The list of formats lives in the code, so a new one needs no schema change.
ALTER TABLE films ADD COLUMN iso INTEGER CHECK (iso > 0);
ALTER TABLE films ADD COLUMN format TEXT CHECK (format <> '');
-- key is now name, ISO and format, joined by unit separators; see films.key().
UPDATE films SET key = key || char(31) || char(31);
