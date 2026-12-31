-- Macro capability and a note for lenses. equipment.normalize_lenses() then rewrites
-- focal lengths and apertures of older versions, see db.upgrade().
ALTER TABLE lenses ADD COLUMN macro INTEGER NOT NULL DEFAULT 0 CHECK (macro IN (0, 1));
ALTER TABLE lenses ADD COLUMN comment TEXT CHECK (comment <> '');
