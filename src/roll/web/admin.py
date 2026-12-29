"""Admin API of rl serve for cockpit: registration mode, invitations and users.

Off without ROLL_ADMIN_TOKEN. nginx keeps /admin-api/ off the internet; cockpit calls the
container over the Docker network hub."""

import hmac
from contextlib import closing
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel

from roll.app.workspace import accounts


USER_FIELDS = (
    "id",
    "name",
    "username",
    "telegram_id",
    "created_at",
    "approved_at",
    "disabled_at",
)


class Registration(BaseModel):
    registration: Literal["open", "invite", "closed"]


def install(app: FastAPI, data: Path, settings) -> None:
    def authorize(request: Request) -> None:
        if not settings.admin_token:
            raise HTTPException(404)
        given = request.headers.get("authorization", "").encode()
        if not hmac.compare_digest(given, f"Bearer {settings.admin_token}".encode()):
            raise HTTPException(401)

    router = APIRouter(prefix="/admin-api", dependencies=[Depends(authorize)])

    def connect():
        return closing(accounts.connect(data))

    def user_view(user: accounts.User) -> dict:
        view = {name: getattr(user, name) for name in USER_FIELDS}
        return view | {"email": None}  # roll keeps no email

    @router.get("/settings")
    def read_settings():
        with connect() as conn:
            return {"registration": accounts.registration(conn)}

    @router.put("/settings")
    def write_settings(body: Registration):
        with connect() as conn:
            accounts.set_registration(conn, body.registration)
        return body

    @router.post("/invitations")
    def new_invitation():
        with connect() as conn:
            code, expires_at = accounts.issue_invitation(conn)
        return {"url": f"{settings.public_url}/invite/{code}", "expires_at": expires_at}

    @router.get("/users")
    def list_users():
        with connect() as conn:
            return [user_view(user) for user in accounts.users(conn)]

    @router.post("/users/{user_id}/{action}")
    def change(user_id: str, action: Literal["approve", "disable", "enable"]):
        with connect() as conn:
            try:
                user = getattr(accounts, action)(conn, user_id)
            except LookupError:
                raise HTTPException(404, "User not found.") from None
        return user_view(user)

    app.include_router(router)
