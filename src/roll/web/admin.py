"""What cockpit's admin API does with the accounts of rl serve; hub-kit owns the paths, the token and the format.

Off without ROLL_ADMIN_TOKEN. nginx keeps /admin-api/ off the internet; cockpit calls the
container over the Docker network hub."""

from contextlib import closing
from pathlib import Path

from fastapi import FastAPI
from hub_kit import admin

from roll.app.workspace import accounts


def user_view(user: accounts.User, analytics) -> admin.User:
    return admin.User(
        id=user.id,
        name=user.name,
        username=user.username,
        telegram_id=user.telegram_id,
        email=None,  # roll keeps no email
        created_at=user.created_at,
        approved_at=user.approved_at,
        disabled_at=user.disabled_at,
        analytics=analytics.status(user),
    )


def install(app: FastAPI, data: Path, settings, analytics) -> None:
    def using(function):
        """function(conn, ...) as a function that opens the database itself."""

        def run(*args):
            with closing(accounts.connect(data)) as conn:
                return function(conn, *args)

        return run

    def change(action):
        def run(conn, user_id: str) -> admin.User | None:
            try:
                return user_view(action(conn, user_id), analytics)
            except LookupError:
                return None

        return using(run)

    backend = admin.Backend(
        registration=using(accounts.registration),
        set_registration=using(accounts.set_registration),
        issue_invitation=using(accounts.issue_invitation),
        users=using(
            lambda conn: [user_view(user, analytics) for user in accounts.users(conn)]
        ),
        approve=change(accounts.approve),
        disable=change(accounts.disable),
        enable=change(accounts.enable),
        # Not the key alone: analytics also stays off without an owner.
        analytics_enabled=lambda: analytics.client is not None,
    )
    app.include_router(
        admin.create_router(settings.admin_token, backend, settings.public_url)
    )
