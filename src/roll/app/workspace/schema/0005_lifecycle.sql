-- The lifecycle: processed becomes processing, and db.upgrade() then marks the rolls that have
-- a contact sheet archived. The column is replaced in place: rebuilding the table inside a
-- transaction would drop the tags, features and lenses of every roll (ON DELETE CASCADE).
ALTER TABLE rolls ADD COLUMN stage TEXT NOT NULL DEFAULT 'loaded'
    CHECK (stage IN ('loaded', 'processing', 'archived', 'failed'));
UPDATE rolls SET stage = CASE status WHEN 'processed' THEN 'processing' ELSE status END;
ALTER TABLE rolls DROP COLUMN status;
ALTER TABLE rolls RENAME COLUMN stage TO status;
-- NULL for a failed roll: it failed before this version, and nothing is guessed.
ALTER TABLE rolls ADD COLUMN failed_from TEXT CHECK (
    failed_from IS NULL
    OR (status = 'failed' AND failed_from IN ('loaded', 'processing', 'archived'))
);
ALTER TABLE rolls ADD COLUMN failed_comment TEXT CHECK (
    failed_comment IS NULL OR (status = 'failed' AND failed_comment <> '')
);
-- Failed film that was never loaded: a position of its own per film, note and reason.
ALTER TABLE stock ADD COLUMN failed INTEGER NOT NULL DEFAULT 0 CHECK (failed IN (0, 1));
ALTER TABLE stock ADD COLUMN failed_comment TEXT CHECK (
    failed_comment IS NULL OR (failed = 1 AND failed_comment <> '')
);
