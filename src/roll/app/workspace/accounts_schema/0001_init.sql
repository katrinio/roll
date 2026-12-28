-- Accounts of rl serve. A user's archive folder is named after id, so ids are never reused.
CREATE TABLE users (
    id TEXT PRIMARY KEY,
    telegram_sub TEXT UNIQUE CHECK (telegram_sub <> ''),
    telegram_id INTEGER UNIQUE,
    name TEXT NOT NULL CHECK (name <> ''),
    username TEXT,
    created_at TEXT NOT NULL,
    approved_at TEXT,
    disabled_at TEXT
);

-- Only the SHA-256 of a code is stored; a code is shown once.
CREATE TABLE invitations (
    digest TEXT PRIMARY KEY,
    expires_at TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    registration TEXT NOT NULL CHECK (registration IN ('open', 'invite', 'closed'))
);
INSERT INTO settings (id, registration) VALUES (1, 'invite');
