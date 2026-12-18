"""Test setup: isolated data dir per test session, fresh DB per test."""
import os
import shutil
import tempfile

_TMP = tempfile.mkdtemp(prefix="olympiad-tests-")
os.environ["OLYMPIAD_DATA"] = _TMP  # must be set before the app is imported

import pytest  # noqa: E402

from app import config, db, security  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_state():
    config.DB_PATH.unlink(missing_ok=True)
    shutil.rmtree(config.UPLOAD_DIR, ignore_errors=True)
    db.init_db()
    security._failures.clear()
    yield


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_TMP, ignore_errors=True)
