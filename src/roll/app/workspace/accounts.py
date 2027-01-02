"""Accounts of rl serve in <data>/auth.db: users, sessions, invitations and the registration mode."""

import hashlib
import logging
import os
import secrets
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from roll.app.workspace import archive_db, db
from roll.app.workspace.db import transaction

log = logging.getLogger(__name__)
DB_NAME = "auth.db"
SCHEMA = "accounts_schema"
LATEST = db.migrations(SCHEMA)[-1][0]
MODES = ("open", "invite", "closed")
INVITATION_LIFETIME = timedelta(days=1)
FIELDS = (
    "id, telegram_sub, telegram_id, name, username, created_at, approved_at, disabled_at, "
    "analytics_consent, analytics_id"
)


@dataclass(frozen=True)
class User:
    id: str
    telegram_sub: str | None
    telegram_id: int | None
    name: str
    username: str | None
    created_at: str
    approved_at: str | None
    disabled_at: str | None
    analytics_consent: int | None  # None: not asked yet
    analytics_id: str | None

    @property
    def active(self) -> bool:
        return self.approved_at is not None and self.disabled_at is None


@dataclass(frozen=True)
class Session:
    id: int  # for logs; SQLite may give the number of a deleted session to a new one
    user_id: str
    created_at: datetime
    last_seen_at: datetime


class RegistrationRefused(Exception):
    """args[0] is the reason: closed or invite."""


def create(data: Path) -> sqlite3.Connection:
    """Open <data>/auth.db, creating or upgrading it. rl serve calls this once at startup.

    An older version is copied to <data>/backups first; without the copy it stays as it is."""
    path = data / DB_NAME
    conn = db._open(path, "rwc")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > LATEST:
            raise ValueError(
                f"Accounts database version {version} is not supported. Update roll."
            )
        copy = db.backup(conn, path, version) if 0 < version < LATEST else None
        db.upgrade(conn, SCHEMA)
        if copy:
            db.log_upgrade("accounts", version, LATEST, copy)
    except BaseException:
        conn.close()
        raise
    return conn


def connect(data: Path) -> sqlite3.Connection:
    """Open the auth.db that create() has prepared."""
    return db._open(data / DB_NAME, "rw")  # the pragmas of an archive connection


def _iso(moment: datetime) -> str:
    # The format of db.now(): expiry and the daily limit compare these strings.
    return moment.isoformat(timespec="seconds")


def _digest(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def get(conn: sqlite3.Connection, user_id: str) -> User | None:
    row = conn.execute(
        f"SELECT {FIELDS} FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    return User(*row) if row else None


def users(conn: sqlite3.Connection) -> list[User]:
    return [
        User(*row)
        for row in conn.execute(f"SELECT {FIELDS} FROM users ORDER BY created_at, id")
    ]


def registration(conn: sqlite3.Connection) -> str:
    return conn.execute("SELECT registration FROM settings").fetchone()[0]


def set_registration(conn: sqlite3.Connection, mode: str) -> None:
    if mode not in MODES:
        raise ValueError(f"Unknown registration mode: {mode}")
    with transaction(conn):
        conn.execute("UPDATE settings SET registration = ?", (mode,))


def issue_invitation(conn: sqlite3.Connection) -> tuple[str, str]:
    """A new one-time code and its expiry time. Only the digest is stored."""
    now = datetime.now(UTC)
    code, expires_at = secrets.token_urlsafe(24), _iso(now + INVITATION_LIFETIME)
    with transaction(conn):
        conn.execute("DELETE FROM invitations WHERE expires_at <= ?", (_iso(now),))
        conn.execute(
            "INSERT INTO invitations (digest, expires_at) VALUES (?, ?)",
            (_digest(code), expires_at),
        )
    return code, expires_at


def _redeem(conn: sqlite3.Connection, code: str) -> bool:
    if not code:
        return False
    deleted = conn.execute(
        "DELETE FROM invitations WHERE digest = ? AND expires_at > ?",
        (_digest(code), db.now()),
    )
    return deleted.rowcount == 1


def _approve_within_limits(
    conn: sqlite3.Connection, user_id: str, mode: str, limit: int, daily_limit: int
) -> None:
    if (
        conn.execute(
            "SELECT count(*) FROM users WHERE approved_at IS NOT NULL"
        ).fetchone()[0]
        >= limit
    ):
        return
    if mode == "open":
        today = _iso(
            datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        )
        if (
            conn.execute(
                "SELECT count(*) FROM users WHERE approved_at >= ?", (today,)
            ).fetchone()[0]
            >= daily_limit
        ):
            return
    conn.execute("UPDATE users SET approved_at = ? WHERE id = ?", (db.now(), user_id))


def sign_in(
    conn: sqlite3.Connection,
    *,
    telegram_sub: str,
    telegram_id: int,
    name: str,
    username: str | None,
    invitation: str = "",
    limit: int,
    daily_limit: int,
    owner: bool = False,
) -> User:
    """Find or register the user of a Telegram identity.

    The mode must let a new or pending user in: open, or invite with a valid code. Within the limits they
    are approved at once; over them they stay pending until an admin approves them. The owner is always
    approved."""
    with transaction(conn):
        # By telegram_id too: a new OIDC client gives the same person another sub.
        row = conn.execute(
            "SELECT id, approved_at FROM users WHERE telegram_sub = ? OR telegram_id = ?",
            (telegram_sub, telegram_id),
        ).fetchone()
        mode = registration(conn)
        if row:
            user_id, approved_at = row
            conn.execute(
                "UPDATE users SET telegram_sub = ?, telegram_id = ?, name = ?, username = ? "
                "WHERE id = ?",
                (telegram_sub, telegram_id, name, username, user_id),
            )
            admitted = mode == "open" or (
                approved_at is None and mode == "invite" and _redeem(conn, invitation)
            )
        else:
            if not owner and mode == "closed":
                raise RegistrationRefused("closed")
            if not owner and mode == "invite" and not _redeem(conn, invitation):
                raise RegistrationRefused("invite")
            user_id, approved_at, admitted = str(uuid.uuid4()), None, mode != "closed"
            conn.execute(
                "INSERT INTO users (id, telegram_sub, telegram_id, name, username, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, telegram_sub, telegram_id, name, username, db.now()),
            )
        if approved_at is None:
            if owner:
                conn.execute(
                    "UPDATE users SET approved_at = ? WHERE id = ?", (db.now(), user_id)
                )
            elif admitted:
                _approve_within_limits(conn, user_id, mode, limit, daily_limit)
        user = get(conn, user_id)
        assert user is not None  # its row was written above
        return user


def _set(conn: sqlite3.Connection, user_id: str, assignment: str, *values) -> User:
    with transaction(conn):
        if (
            conn.execute(
                f"UPDATE users SET {assignment} WHERE id = ?", (*values, user_id)
            ).rowcount
            != 1
        ):
            raise LookupError(user_id)
        user = get(conn, user_id)
        assert user is not None  # its row was written above
        return user


def approve(conn: sqlite3.Connection, user_id: str) -> User:
    """An admin decision: ignores the mode and the limits."""
    return _set(conn, user_id, "approved_at = coalesce(approved_at, ?)", db.now())


def disable(conn: sqlite3.Connection, user_id: str) -> User:
    """Also ends the sessions of the user, so that enabling brings none of them back."""
    with transaction(conn):
        user = _set(conn, user_id, "disabled_at = coalesce(disabled_at, ?)", db.now())
        ended = conn.execute(
            "DELETE FROM sessions WHERE user_id = ?", (user_id,)
        ).rowcount
    if ended:
        log.info("Sessions ended", extra={"count": ended, "reason": "disabled"})
    return user


def enable(conn: sqlite3.Connection, user_id: str) -> User:
    return _set(conn, user_id, "disabled_at = NULL")


# Sessions are found by the digest of their token. The token, its digest and the time limits are
# rules of Hub Kit, which only the server has: they come from roll.web.auth.
def start_session(
    conn: sqlite3.Connection, user_id: str, digest: str, now: datetime, replaces: str
) -> tuple[int, int | None] | None:
    """Ids of the new session and of the one it replaces; None if the user is not active.

    One statement checks the user and inserts, so a session never outlives a disable."""
    moment = _iso(now)
    with transaction(conn):
        made = conn.execute(
            "INSERT INTO sessions (digest, user_id, created_at, last_seen_at) "
            "SELECT ?, id, ?, ? FROM users "
            "WHERE id = ? AND approved_at IS NOT NULL AND disabled_at IS NULL "
            "RETURNING id",
            (digest, moment, moment, user_id),
        ).fetchall()
        if not made:
            return None
        return made[0][0], _end_session(conn, replaces)


def session(conn: sqlite3.Connection, digest: str) -> Session | None:
    row = conn.execute(
        "SELECT id, user_id, created_at, last_seen_at FROM sessions WHERE digest = ?",
        (digest,),
    ).fetchone()
    if row is None:
        return None
    return Session(*row[:2], *map(datetime.fromisoformat, row[2:]))


def touch_session(conn: sqlite3.Connection, digest: str, now: datetime) -> None:
    """Only an update: a session that has just ended does not come back."""
    with transaction(conn):
        conn.execute(
            "UPDATE sessions SET last_seen_at = ? WHERE digest = ?", (_iso(now), digest)
        )


def _end_session(conn: sqlite3.Connection, digest: str) -> int | None:
    ended = conn.execute(
        "DELETE FROM sessions WHERE digest = ? RETURNING id", (digest,)
    ).fetchall()
    return ended[0][0] if ended else None


def end_session(conn: sqlite3.Connection, digest: str) -> int | None:
    """The id of the ended session; None if there was none."""
    with transaction(conn):
        return _end_session(conn, digest)


def delete_old_sessions(
    conn: sqlite3.Connection, created: datetime, seen: datetime
) -> None:
    """Delete sessions made at or before created, or last used at or before seen."""
    with transaction(conn):
        conn.execute(
            "DELETE FROM sessions WHERE created_at <= ? OR last_seen_at <= ?",
            (_iso(created), _iso(seen)),
        )


def set_analytics_consent(
    conn: sqlite3.Connection, user_id: str, allow: bool
) -> tuple[User, bool]:
    """Returns the user and whether they agreed for the first time. The id outlives a refusal."""
    with transaction(conn):
        user = get(conn, user_id)
        if user is None:
            raise LookupError(user_id)
        first = allow and user.analytics_id is None
        user = _set(
            conn,
            user_id,
            "analytics_consent = ?, analytics_consent_at = ?, "
            "analytics_id = coalesce(analytics_id, ?)",
            int(allow),
            db.now(),
            str(uuid.uuid4()) if first else None,
        )
    return user, first


_archives = threading.Lock()


def archive(data: Path, user: User, owner: bool) -> Path:
    """The user's catalog, made on first use. The owner adopts the single catalog of earlier versions."""
    root = data / "users" / user.id
    with _archives:
        if db.db_path(root).is_file():
            return root
        root.mkdir(parents=True, exist_ok=True)
        # A failed rename is retried next time: an empty archive never takes the owner's place.
        if owner and db.db_path(data).is_file():
            os.rename(data / ".roll", root / ".roll")
        else:
            archive_db.create_archive(root)
    return root
