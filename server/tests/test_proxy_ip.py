"""The edge Worker passes the visitor's address; the server believes it only with the shared key.
Run on its own:  python -m pytest -q tests/test_proxy_ip.py"""
import os

for _k, _v in {"SUPABASE_URL": "http://127.0.0.1:1", "SUPABASE_SERVICE_ROLE_KEY": "x", "APP_SECRET": "s" * 40,
               "FIREBASE_SERVICE_ACCOUNT": "", "AUTO_DELETE_HOURS": "0"}.items():
    os.environ.setdefault(_k, _v)

import pytest  # noqa: E402
from starlette.requests import Request  # noqa: E402

from app import core  # noqa: E402
from app.core import client_ip  # noqa: E402

KEY = "k" * 48


@pytest.fixture(autouse=True)
def _shared_key(monkeypatch):
    """The shared key is set for these tests only, so other test files are not affected by it."""
    monkeypatch.setenv("PROXY_KEY", KEY)
    core.settings.cache_clear()


def req(headers: dict, host="203.0.113.9"):
    raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    return Request({"type": "http", "headers": raw, "client": (host, 1234), "method": "GET", "path": "/", "query_string": b""})


def test_uses_the_forwarded_address_with_the_right_key():
    assert client_ip(req({"X-MoriSafe-Proxy-Key": KEY, "X-MoriSafe-Client-IP": "198.51.100.7"})) == "198.51.100.7"
    assert client_ip(req({"X-MoriSafe-Proxy-Key": KEY, "X-MoriSafe-Client-IP": "2001:db8::1"})) == "2001:db8::1"


def test_ignores_it_without_the_key_or_with_a_wrong_key():
    assert client_ip(req({"X-MoriSafe-Client-IP": "198.51.100.7"})) == "203.0.113.9"
    assert client_ip(req({"X-MoriSafe-Proxy-Key": "wrong", "X-MoriSafe-Client-IP": "198.51.100.7"})) == "203.0.113.9"
    assert client_ip(req({"X-MoriSafe-Proxy-Key": KEY[:-1], "X-MoriSafe-Client-IP": "198.51.100.7"})) == "203.0.113.9"


def test_ignores_garbage_addresses():
    for bad in ("", "not an ip", "1.2.3.4, 5.6.7.8", "<script>", "x" * 80):
        assert client_ip(req({"X-MoriSafe-Proxy-Key": KEY, "X-MoriSafe-Client-IP": bad})) == "203.0.113.9"
