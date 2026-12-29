-- Equipment: mounts, a lens type for cameras, lenses, adapters and the lenses of a roll.
-- Existing cameras keep NULLs: nothing is guessed about their lenses or mounts.
CREATE TABLE mounts (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL CHECK (name <> ''),
    key TEXT NOT NULL UNIQUE
);

-- NULL: not set yet, 0: fixed lens, 1: interchangeable.
ALTER TABLE cameras ADD COLUMN interchangeable INTEGER CHECK (interchangeable IN (0, 1));
ALTER TABLE cameras ADD COLUMN mount_id INTEGER REFERENCES mounts ON DELETE RESTRICT;

-- key is the folded label, see equipment.lens_key(): rolls name a lens by its label.
CREATE TABLE lenses (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL CHECK (name <> ''),
    focal TEXT CHECK (focal <> ''),
    aperture TEXT CHECK (aperture <> ''),
    mount_id INTEGER REFERENCES mounts ON DELETE RESTRICT,
    key TEXT NOT NULL UNIQUE
);

CREATE TABLE adapters (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL CHECK (name <> ''),
    key TEXT NOT NULL UNIQUE,
    lens_mount_id INTEGER NOT NULL REFERENCES mounts ON DELETE RESTRICT,
    camera_mount_id INTEGER NOT NULL REFERENCES mounts ON DELETE RESTRICT,
    CHECK (lens_mount_id <> camera_mount_id)
);

CREATE TABLE roll_lenses (
    roll_id TEXT NOT NULL REFERENCES rolls ON DELETE CASCADE,
    lens_id INTEGER NOT NULL REFERENCES lenses ON DELETE RESTRICT,
    PRIMARY KEY (roll_id, lens_id)
) WITHOUT ROWID;
CREATE INDEX roll_lenses_lens ON roll_lenses (lens_id);
