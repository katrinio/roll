"""Product analytics of rl serve: named events of users who agreed, sent to PostHog in the EU.

Imported only in server mode: it needs the server extra. Nothing is sent without
ROLL_POSTHOG_KEY, for the owner, or for the accounts in ROLL_ANALYTICS_EXCLUDE."""

import logging
import time

from posthog import Posthog

from roll.app.workspace import accounts

log = logging.getLogger(__name__)
HOST = "https://eu.i.posthog.com"  # the SDK sends to the US by default
PAUSE = 30 * 60  # seconds without a request that end a visit

# Every event and all it may say. Counts, fixed words and field names only: never a value
# the user typed or chose.
EVENTS = {
    "analytics_started": {"catalog", "rolls_total"},
    "visit_started": set(),
    "signed_in": set(),
    "equipment_added": {"kind"},
    "equipment_edited": {"kind"},
    "film_stocked": {"quantity", "method"},
    "stock_edited": {"fields"},
    "roll_created": {
        "method",
        "source",
        "new_camera",
        "lenses_count",
        "rolls_total",
    },
    "roll_lifecycle_transition": {"from_status", "to_status", "trigger"},
    "roll_edited": {"fields", "place"},
    "contact_sheet_saved": {"method"},
    "sheet_prepared": {"outcome", "format"},
    "save_failed": {"operation", "reason"},
    "section_opened": {"section"},
    "archive_searched": {"tool", "field", "found"},
    "settings_menu_opened": set(),
}
# The SDK also adds the operating system and the Python version of the server.
SDK_PROPERTIES = {"$lib", "$lib_version", "$is_server", "$set"}


def only_known(message: dict) -> dict | None:
    """The last step before an event leaves: drops whatever EVENTS does not name."""
    if message["event"] not in EVENTS:
        return None
    allowed = EVENTS[message["event"]] | SDK_PROPERTIES
    properties = {k: v for k, v in message["properties"].items() if k in allowed}
    return message | {"properties": properties | {"$geoip_disable": True}}


class Analytics:
    def __init__(self, settings):
        self.client = None
        self.seen = {}  # user id: time of the last request
        # None: an account without a Telegram ID cannot be told from an excluded one.
        self.excluded = {settings.owner_id, *settings.analytics_exclude, None}
        if settings.posthog_key and settings.owner_id is None:
            log.warning("Analytics is off: set ROLL_OWNER_TELEGRAM_ID to exclude it.")
        elif settings.posthog_key:
            self.client = Posthog(
                settings.posthog_key,
                host=HOST,
                disable_geoip=True,
                enable_exception_autocapture=False,
                before_send=only_known,
                # Events are lost rather than kept for long when PostHog is down.
                timeout=3,
                max_retries=1,
                max_queue_size=1000,
            )

    def offered(self, user: accounts.User) -> bool:
        return self.client is not None and user.telegram_id not in self.excluded

    def state(self, user: accounts.User) -> str | None:
        """What the page shows: ask, on or off; None hides analytics."""
        if not self.offered(user):
            return None
        return {None: "ask", 0: "off", 1: "on"}[user.analytics_consent]

    def status(self, user: accounts.User) -> str:
        """What cockpit shows: excluded, or the answer, also while analytics is off."""
        if user.telegram_id in self.excluded:
            return "excluded"
        return {None: "ask", 0: "off", 1: "on"}[user.analytics_consent]

    def track(self, user: accounts.User, event: str, **properties) -> None:
        """Queue an event; a thread of the SDK sends it. Never raises, never waits."""
        if self.client is None or self.state(user) != "on":
            return
        if "rolls_total" in properties:
            properties["$set"] = {"rolls_total": properties["rolls_total"]}
        self.client.capture(event, distinct_id=user.analytics_id, properties=properties)

    def visit(self, user: accounts.User) -> None:
        """Called on every request: the first one after a pause starts a visit."""
        if self.state(user) != "on":
            return
        now = time.monotonic()
        last = self.seen.get(user.id)
        self.seen[user.id] = now
        if last is None or now - last > PAUSE:
            self.track(user, "visit_started")

    def close(self) -> None:
        # Not shutdown(): it waits for the queue without a limit.
        if self.client:
            self.client.flush(3)
