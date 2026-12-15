"""Archive lock: folder operations, init and migrate never run in parallel."""

import fcntl
import time
from contextlib import contextmanager
from pathlib import Path

from roll.messages import Storage

LOCK_NAME = "archive.lock"


class ArchiveBusy(Exception):
    pass


@contextmanager
def archive_lock(archive: Path, timeout: float = 30):
    workspace = archive / ".roll"
    workspace.mkdir(parents=True, exist_ok=True)
    # A fresh open per acquisition, so threads of one process exclude each other too.
    with open(workspace / LOCK_NAME, "a") as file:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ArchiveBusy(str(Storage.ARCHIVE_BUSY)) from None
                time.sleep(0.1)
        yield  # closing the file releases the lock
