"""Shared set-up, so the whole suite runs in one go:  python -m pytest -q

The database tests (test_api.py, test_passwords.py) need the local stack running (devstack/reset_db.sh, then
devstack/serve.sh). test_admin_push.py and test_proxy_ip.py need nothing: they use an in-memory stand-in."""
import os

import pytest

# Values every test module can share. A module that needs something different sets it inside a fixture.
for _k, _v in {"SUPABASE_URL": "http://127.0.0.1:1", "SUPABASE_SERVICE_ROLE_KEY": "x", "APP_SECRET": "s" * 40,
               "AUTO_DELETE_HOURS": "0", "HUMAN_CHECK": "off", "FIREBASE_SERVICE_ACCOUNT": ""}.items():
    os.environ.setdefault(_k, _v)


@pytest.fixture(autouse=True)
def _read_settings_again():
    """Settings are cached after the first read; start every test from the environment as it is now."""
    from app import core
    core.settings.cache_clear()
    yield
    core.settings.cache_clear()
