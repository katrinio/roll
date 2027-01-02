"""Tests for roll. They never see the real home folder, and neither do their subprocesses."""

import os
import sys
import tempfile

if "roll.app.config" in sys.modules:  # it has the path of the real config already
    raise RuntimeError("Import tests before roll: the tests need a temporary HOME.")

# All temporary files of this run, its workers and Chrome: an interrupted worker cannot delete its own.
_tmp = tempfile.TemporaryDirectory(prefix="roll-tests-")
tempfile.tempdir = os.environ["TMPDIR"] = _tmp.name
_home = tempfile.TemporaryDirectory(prefix="roll-tests-home-")
os.environ["HOME"] = _home.name
os.environ["XDG_CONFIG_HOME"] = os.path.join(_home.name, ".config")
