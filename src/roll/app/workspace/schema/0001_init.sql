CREATE TABLE films (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL CHECK (name <> ''),
    key TEXT NOT NULL UNIQUE
);

CREATE TABLE cameras (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL CHECK (name <> ''),
    key TEXT NOT NULL UNIQUE
);

CREATE TABLE keywords (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL CHECK (name <> ''),
    key TEXT NOT NULL UNIQUE
);

CREATE TABLE features (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL CHECK (name <> ''),
    key TEXT NOT NULL UNIQUE
);

-- AUTOINCREMENT: a used-up position's id never comes back, so a stale choice cannot take another film.
CREATE TABLE stock (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    film_id INTEGER NOT NULL REFERENCES films ON DELETE RESTRICT,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    comment TEXT
);
CREATE INDEX stock_film ON stock (film_id);

CREATE TABLE rolls (
    id TEXT PRIMARY KEY,
    name TEXT,
    status TEXT NOT NULL CHECK (status IN ('loaded', 'processed', 'failed')),
    film_id INTEGER NOT NULL REFERENCES films ON DELETE RESTRICT,
    camera_id INTEGER NOT NULL REFERENCES cameras ON DELETE RESTRICT,
    -- date() returns NULL for invalid input, and NULL = x would pass the check.
    loaded_at TEXT NOT NULL CHECK (date(loaded_at) IS loaded_at),
    original_source TEXT NOT NULL DEFAULT 'unknown',
    digital_copy TEXT NOT NULL DEFAULT 'unknown',
    original_status TEXT NOT NULL DEFAULT 'unknown',
    comment TEXT,
    scans_dir TEXT UNIQUE,
    extra TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX rolls_loaded_at ON rolls (loaded_at);
CREATE INDEX rolls_film ON rolls (film_id);
CREATE INDEX rolls_camera ON rolls (camera_id);

CREATE TABLE roll_keywords (
    roll_id TEXT NOT NULL REFERENCES rolls ON DELETE CASCADE,
    keyword_id INTEGER NOT NULL REFERENCES keywords ON DELETE RESTRICT,
    PRIMARY KEY (roll_id, keyword_id)
) WITHOUT ROWID;
CREATE INDEX roll_keywords_keyword ON roll_keywords (keyword_id);

CREATE TABLE roll_features (
    roll_id TEXT NOT NULL REFERENCES rolls ON DELETE CASCADE,
    feature_id INTEGER NOT NULL REFERENCES features ON DELETE RESTRICT,
    PRIMARY KEY (roll_id, feature_id)
) WITHOUT ROWID;
CREATE INDEX roll_features_feature ON roll_features (feature_id);

CREATE TABLE fs_moves (
    roll_id TEXT PRIMARY KEY REFERENCES rolls ON DELETE CASCADE,
    src TEXT NOT NULL,
    dst TEXT NOT NULL,
    src_empty INTEGER NOT NULL CHECK (src_empty IN (0, 1)),
    started_at TEXT NOT NULL
);
