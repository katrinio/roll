"""Telegram sign-in and sessions of rl serve. Imported only in server mode: it needs the server extra."""

import html
import hmac
import logging
import os
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import httpx
import jwt
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from hub_kit.auth import sessions, telegram

from roll.app.workspace import accounts

log = logging.getLogger(__name__)
SESSION, LOGIN, INVITE = "roll_session", "roll_login", "roll_invite"
POLICY = sessions.Policy(idle=timedelta(days=14), absolute=timedelta(days=30))
INVITE_CODE = re.compile(
    r"[A-Za-z0-9_-]{1,128}"
)  # as accounts.issue_invitation makes them
STEP_AGE = 600  # seconds for the Telegram round trip and for a pending invitation
# Pages a link from another site may open: Telegram's redirect and an invitation from a messenger.
NAVIGATION = ("/", "/login", "/auth/telegram/callback")
PUBLIC = ("/health", "/login", "/logout", "/auth/telegram", "/auth/telegram/callback")
MESSAGES = {
    "closed": "Registration is closed.",
    "invite": "Ask for an invitation link to join.",
    "invited": "Invitation accepted. Sign in with Telegram to finish.",
    "pending": "Your account is waiting for approval.",
    "disabled": "Your access is turned off.",
    "telegram": "Telegram sign-in failed. Try again.",
}


@dataclass(frozen=True)
class Settings:
    public_url: str
    client_id: str
    client_secret: str
    owner_id: int | None = None
    limit: int = 5
    daily_limit: int = 3
    admin_token: str = ""  # the admin API is off without it
    posthog_key: str = ""  # analytics is off without it
    analytics_exclude: tuple[int, ...] = ()  # Telegram IDs of test accounts

    @classmethod
    def from_env(cls, public_url: str) -> "Settings":
        names = [
            "ROLL_TELEGRAM_CLIENT_ID",
            "ROLL_TELEGRAM_CLIENT_SECRET",
        ]
        missing = [name for name in names if not os.environ.get(name, "").strip()]
        if missing:
            raise ValueError("Set " + ", ".join(missing) + " to run rl serve.")
        exclude = os.environ.get("ROLL_ANALYTICS_EXCLUDE", "").replace(",", " ").split()
        if not all(value.isdecimal() for value in exclude):
            raise ValueError(
                "ROLL_ANALYTICS_EXCLUDE takes numeric Telegram IDs, not usernames."
            )

        def number(name: str, default: int) -> int:
            value = os.environ.get(name, "").strip()
            if value and not value.isdecimal():
                raise ValueError(f"{name} takes a number.")
            return int(value or default)

        return cls(
            public_url=public_url.rstrip("/"),
            client_id=os.environ["ROLL_TELEGRAM_CLIENT_ID"].strip(),
            client_secret=os.environ["ROLL_TELEGRAM_CLIENT_SECRET"].strip(),
            owner_id=number("ROLL_OWNER_TELEGRAM_ID", 0) or None,
            limit=number("ROLL_REGISTRATION_LIMIT", 5),
            daily_limit=number("ROLL_DAILY_REGISTRATION_LIMIT", 3),
            admin_token=os.environ.get("ROLL_ADMIN_TOKEN", "").strip(),
            posthog_key=os.environ.get("ROLL_POSTHOG_KEY", "").strip(),
            analytics_exclude=tuple(map(int, exclude)),
        )

    @property
    def redirect_uri(self) -> str:
        return self.public_url + "/auth/telegram/callback"

    @property
    def secure(self) -> bool:
        return self.public_url.startswith("https://")

    def cookie_name(self, name: str) -> str:
        # __Host- keeps other subdomains from setting it. Browsers take it only over HTTPS.
        return "__Host-" + name if self.secure else name

    @property
    def session_cookie(self) -> str:
        return self.cookie_name(SESSION)


def navigable(path: str) -> bool:
    return path in NAVIGATION or path.startswith("/invite/")


def public(path: str) -> bool:
    # /admin-api/ checks its own bearer token.
    return path in PUBLIC or path.startswith(("/invite/", "/assets/", "/admin-api/"))


def read_cookie(request: Request, name: str) -> str:
    """The cookie with exactly this name, or "".

    request.cookies strips every kind of space from a name. Browsers do not, so for them
    "\\xa0__Host-..." has no prefix, and another subdomain may set it in place of ours."""
    for part in ";".join(request.headers.getlist("cookie")).split(";"):
        key, _, value = part.strip(" ").partition("=")
        if key == name:
            return value
    return ""


def start_session(data: Path, user_id: str, earlier: str = "") -> str | None:
    """The token of a new session in place of the earlier one of this browser.

    None if the user has been disabled since they were checked."""
    token, now = sessions.new_token(), datetime.now(UTC)
    with closing(accounts.connect(data)) as conn:
        made = accounts.start_session(
            conn, user_id, sessions.digest(token), now, sessions.digest(earlier)
        )
        if made is None:
            return None
        started, replaced = made
        log.info("Session started", extra={"session_id": started})
        if replaced is not None:
            log_ended(replaced, "replaced")
        try:
            accounts.delete_old_sessions(conn, now - POLICY.absolute, now - POLICY.idle)
        except sqlite3.Error:  # the next sign-in deletes them
            log.warning("Old sessions not deleted", exc_info=True)
    return token


def log_ended(session_id: int, reason: str) -> None:
    log.info("Session ended", extra={"session_id": session_id, "reason": reason})


def session_user(data: Path, token: str) -> accounts.User | None:
    """The active user of a session cookie. A disabled user is signed out on the next request."""
    digest, now = sessions.digest(token), datetime.now(UTC)
    with closing(accounts.connect(data)) as conn:
        session = accounts.session(conn, digest)
        user = accounts.get(conn, session.user_id) if session else None
        if session is None or user is None or not user.active:
            return None
        refusal = POLICY.refusal(session.created_at, session.last_seen_at, now)
        if refusal:
            log.info(
                "Session refused", extra={"session_id": session.id, "reason": refusal}
            )
            return None
        if POLICY.stale(session.last_seen_at, now):
            try:
                accounts.touch_session(conn, digest, now)
            except sqlite3.Error:  # the next request tries again
                log.warning(
                    "Session not refreshed",
                    exc_info=True,
                    extra={"session_id": session.id},
                )
    return user


def is_owner(settings: Settings, user: accounts.User) -> bool:
    return settings.owner_id is not None and user.telegram_id == settings.owner_id


def install(app: FastAPI, data: Path, settings: Settings, page: str, analytics) -> None:
    """Login routes. page is login.html with {{message}} in place of the message."""
    login_cookie, invite_cookie = map(settings.cookie_name, (LOGIN, INVITE))

    def forget_old_cookie(response) -> None:
        """The signed cookie of Roll up to 0.32 is never read. Over HTTP it has the name of the new one."""
        if settings.secure:
            response.delete_cookie(SESSION)

    def login_page(message: str = "", invite: str = "") -> HTMLResponse:
        text = html.escape(MESSAGES.get(message, ""))
        start = "/auth/telegram"
        if invite:
            start += "?invite=" + invite  # checked against INVITE_CODE
        response = HTMLResponse(
            page.replace("{{message}}", text).replace("{{start}}", html.escape(start)),
            headers={"Cache-Control": "no-cache"},
        )
        forget_old_cookie(response)
        return response

    def cookie(response, name: str, value: str, max_age: int) -> None:
        response.set_cookie(
            name,
            value,
            max_age=max_age,
            httponly=True,
            secure=settings.secure,
            samesite="lax",
        )

    def forget(response, *names: str) -> None:
        # Without these attributes the browser keeps a __Host- cookie.
        for name in names:
            response.delete_cookie(
                name, secure=settings.secure, httponly=True, samesite="lax"
            )

    def redirect(location: str):
        return RedirectResponse(location, status_code=303)

    @app.get("/login")
    def login(message: str = "", invite: str = ""):
        return login_page(message, invite if INVITE_CODE.fullmatch(invite) else "")

    # The code also rides in the address: a messenger's built-in browser keeps its own cookies,
    # and the page opened from it in another browser must still carry the invitation.
    @app.get("/invite/{code}")
    def invite(code: str):
        response = redirect(f"/login?message=invited&invite={quote(code, safe='')}")
        cookie(response, invite_cookie, code, STEP_AGE)
        return response

    @app.get("/auth/telegram")
    def start(invite: str = ""):
        state, nonce, verifier = telegram.login_secrets()
        response = redirect(
            telegram.authorization_url(
                settings.client_id, settings.redirect_uri, state, nonce, verifier
            )
        )
        cookie(response, login_cookie, f"{state}.{nonce}.{verifier}", STEP_AGE)
        if INVITE_CODE.fullmatch(invite):
            cookie(response, invite_cookie, invite, STEP_AGE)
        return response

    @app.get("/auth/telegram/callback")
    def telegram_callback(request: Request, state: str = "", code: str = ""):
        parts = read_cookie(request, login_cookie).split(".")
        if (
            len(parts) != 3
            or not code
            or not hmac.compare_digest(parts[0].encode(), state.encode())
        ):
            log.warning("Telegram sign-in failed", extra={"reason": "state"})
            return redirect("/login?message=telegram")
        _, nonce, verifier = parts
        try:
            claims = telegram.identity(
                settings.client_id,
                settings.client_secret,
                settings.redirect_uri,
                code,
                verifier,
                nonce,
            )
        except (httpx.HTTPError, jwt.PyJWTError, ValueError, KeyError) as exc:
            # The reason only: never the code or the tokens.
            reason = (
                str(exc)
                if isinstance(exc, telegram.TelegramIdentityError)
                else type(exc).__name__
            )
            log.warning("Telegram sign-in failed", extra={"reason": reason})
            return redirect("/login?message=telegram")
        name = (claims.get("name") or claims.get("given_name") or "").strip()
        owner = claims["id"] == settings.owner_id
        with closing(accounts.connect(data)) as conn:
            try:
                user = accounts.sign_in(
                    conn,
                    telegram_sub=claims["sub"],
                    telegram_id=claims["id"],
                    name=name[:64] or "Telegram user",
                    username=claims.get("preferred_username"),
                    invitation=read_cookie(request, invite_cookie),
                    limit=settings.limit,
                    daily_limit=settings.daily_limit,
                    owner=owner,
                )
            except accounts.RegistrationRefused as refused:
                log.warning("Sign-in refused", extra={"reason": refused.args[0]})
                response = redirect(f"/login?message={refused.args[0]}")
                forget(response, login_cookie, invite_cookie)
                return response
        token = None
        if user.active:
            accounts.archive(data, user, owner)
            earlier = read_cookie(request, settings.session_cookie)
            token = start_session(data, user.id, earlier)
        if token is None:
            # An active user without a session has been disabled a moment ago.
            reason = "disabled" if user.disabled_at or user.active else "pending"
            log.warning("Sign-in refused", extra={"reason": reason})
            response = redirect(f"/login?message={reason}")
        else:
            analytics.track(user, "signed_in")
            response = redirect("/")
            age = int(POLICY.absolute.total_seconds())
            cookie(response, settings.session_cookie, token, age)
            forget_old_cookie(response)
        forget(response, login_cookie, invite_cookie)
        return response

    @app.post("/logout")
    def logout(request: Request):
        digest = sessions.digest(read_cookie(request, settings.session_cookie))
        with closing(accounts.connect(data)) as conn:
            ended = accounts.end_session(conn, digest)
        if ended is not None:
            log_ended(ended, "logout")
        response = redirect("/login")
        forget(response, settings.session_cookie)
        return response
