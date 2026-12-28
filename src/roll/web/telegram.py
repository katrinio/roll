"""Telegram OpenID Connect authorization code flow with PKCE, ported from postbox."""

import base64
import hashlib
from urllib.parse import urlencode

import httpx
import jwt

ISSUER = "https://oauth.telegram.org"


class TelegramIdentityError(ValueError):
    pass


def authorization_url(
    client_id: str, redirect_uri: str, state: str, nonce: str, verifier: str
) -> str:
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()
    ).rstrip(b"=")
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid profile",
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge.decode(),
        "code_challenge_method": "S256",
    }
    return f"{ISSUER}/auth?" + urlencode(params)


def identity(
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    code: str,
    verifier: str,
    nonce: str,
    transport: httpx.BaseTransport | None = None,
) -> dict:
    """Verified ID token claims; claims["id"] is the numeric Telegram user ID."""
    with httpx.Client(timeout=10, transport=transport) as client:
        token = client.post(
            f"{ISSUER}/token",
            auth=(client_id, client_secret),
            data={
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
            },
        )
        token.raise_for_status()
        id_token = token.json().get("id_token")
        if not isinstance(id_token, str) or not id_token:
            raise TelegramIdentityError("Invalid Telegram ID token")
        keys = client.get(f"{ISSUER}/.well-known/jwks.json")
        keys.raise_for_status()
    kid = jwt.get_unverified_header(id_token).get("kid")
    key = next((k for k in keys.json()["keys"] if k.get("kid") == kid), None)
    if key is None:
        raise TelegramIdentityError("Telegram signing key not found")
    claims = jwt.decode(
        id_token,
        jwt.PyJWK.from_dict(key, algorithm="RS256").key,
        algorithms=["RS256"],
        options={"require": ["exp", "iat", "sub"]},
        audience=client_id,
        issuer=ISSUER,
    )
    if claims.get("nonce") != nonce:
        raise TelegramIdentityError("Telegram nonce mismatch")
    if not isinstance(claims.get("sub"), str) or not claims["sub"].strip():
        raise TelegramIdentityError("Invalid Telegram identity")
    telegram_id = claims.get("id")
    if (
        isinstance(telegram_id, str)
        and len(telegram_id) <= 19
        and telegram_id.isascii()
        and telegram_id.isdecimal()
    ):
        telegram_id = int(telegram_id)
    if type(telegram_id) is not int or not 0 < telegram_id < 2**63:
        raise TelegramIdentityError("Invalid Telegram user ID")
    claims["id"] = telegram_id
    return claims
