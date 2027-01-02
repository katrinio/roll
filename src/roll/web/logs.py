"""JSON logs of rl serve. Imported only there: Hub Kit comes with the server extra."""

import logging
import re

from hub_kit import logs

from roll.version import get_version

USER_FOLDER = re.compile(r"\busers/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


class WithoutUsers(logging.Formatter):
    """Hides the id of a user in the path of their catalog, as the text of an error has it."""

    def __init__(self, inner: logging.Formatter):
        super().__init__()
        self.inner = inner

    def format(self, record: logging.LogRecord) -> str:
        return USER_FOLDER.sub("users/<user>", self.inner.format(record))


def setup() -> None:
    logs.setup("roll", get_version())
    for handler in logging.getLogger().handlers:
        handler.setFormatter(WithoutUsers(handler.formatter or logging.Formatter()))


RequestLog = logs.RequestLog
