"""Update 5: citizen email at sign-up, "forgot password" by emailed code, recovery email for older accounts, and an
administrator changing their own dashboard password.

Needs the local stack (see test_api.py):  devstack/reset_db.sh && (devstack/serve.sh &)
and migrations 003, 004 and 005 applied.  Run on its own:  python -m pytest -q tests/test_passwords.py"""
import os
import re
from pathlib import Path

import psycopg
import pytest

ENV = Path(__file__).resolve().parent.parent / "devstack" / ".env.devstack"
for _line in ENV.read_text().splitlines():
    if "=" in _line:
        _k, _v = _line.split("=", 1)
        os.environ[_k] = _v
os.environ.update({"FIREBASE_SERVICE_ACCOUNT": "", "AUTO_DELETE_HOURS": "0", "HUMAN_CHECK": "off",
                   "SMTP_HOST": "smtp.test.invalid", "SMTP_FROM": "MoriSafe <noreply@morisafe.test>"})

from fastapi.testclient import TestClient  # noqa: E402

from app import core, routes  # noqa: E402
from app.main import create_app  # noqa: E402

DB = "postgresql://postgres@127.0.0.1:5432/morisafe"
ADMIN = ("admin@morisafe.test", "Admin-Pass-123")
ADMIN_ID = "11111111-1111-4111-8111-111111111111"
OK_PW = "Lagoon-Walk-2026"


def sql(q, *args):
    with psycopg.connect(DB, autocommit=True) as c:
        cur = c.execute(q, args or None)
        return cur.fetchall() if cur.description else None


@pytest.fixture(scope="module")
def client():
    return TestClient(create_app())


@pytest.fixture(autouse=True)
def _fresh_limits():
    core.limiter.reset()


@pytest.fixture(autouse=True)
def outbox(monkeypatch):
    """Collects the emails the server would send."""
    box = []
    monkeypatch.setattr(routes, "send_email", lambda to, subject, body: box.append((to, subject, body)))
    return box


_n = iter(range(10, 10_000))


def fresh_nid():
    """A valid NID nobody used in an earlier run: letter, a date of birth, then 7 random characters."""
    import random
    import string
    return "D010190" + "".join(random.choices(string.digits + string.ascii_uppercase, k=7))


def new_account(client, email=None, pw=OK_PW):
    i = next(_n)
    nid = fresh_nid()
    email = email or f"citizen{i}-{nid[-7:].lower()}@example.com"
    r = client.post("/api/auth/register", json={"nid": nid, "full_name": "Test Citizen", "email": email, "password": pw})
    assert r.status_code == 201, r.text
    return nid, email, r.json()


def code_in(outbox_item) -> str:
    return re.search(r"\b(\d{6})\b", outbox_item[2]).group(1)


def login(client, nid, pw):
    return client.post("/api/auth/login", json={"nid": nid, "password": pw})


# ------------------------------------------------------------------ citizen: email at sign-up
def test_email_is_required_validated_stored_lowercase_and_unique(client):
    nid = fresh_nid()
    base = {"nid": nid, "full_name": "Test Citizen", "password": OK_PW}
    assert client.post("/api/auth/register", json=base).status_code == 422                      # missing
    assert client.post("/api/auth/register", json={**base, "email": "not-an-email"}).status_code == 422
    assert client.post("/api/auth/register", json={**base, "email": "a@b"}).status_code == 422
    tag = nid[-7:].lower()
    n1, e1, d = new_account(client, email=f"  Mixed.{tag}@Example.COM ")
    assert sql("select email from users where nid_hash = %s", core.nid_hash(n1))[0][0] == f"mixed.{tag}@example.com"
    assert d["user"]["has_email"] is True and d["user"]["email"] == "m***@example.com"
    assert f"mixed.{tag}" not in str(d)                                                         # never sent back in full
    again = client.post("/api/auth/register", json={"nid": fresh_nid(), "full_name": "Other Person", "email": f"MIXED.{tag}@example.com", "password": OK_PW})
    assert again.status_code == 409 and again.json()["error"]["code"] == "email_taken"


def test_plus_addresses_and_apostrophes_work_for_reset(client, outbox):
    tag = fresh_nid()[-7:].lower()
    for email in (f"anna+morisafe.{tag}@example.com", f"o'brien.{tag}@example.com"):
        nid, _, _ = new_account(client, email=email)
        assert client.post("/api/auth/forgot", json={"email": email}).status_code == 200
        assert outbox and outbox[-1][0] == email, email
        r = client.post("/api/auth/reset", json={"email": email, "code": code_in(outbox[-1]), "new_password": "Harbour-Light-77"})
        assert r.status_code == 200, (email, r.text)
        assert login(client, nid, "Harbour-Light-77").status_code == 200


# ------------------------------------------------------------------ citizen: forgot password
def test_forgot_sends_one_code_and_stores_only_a_hash(client, outbox):
    nid, email, _ = new_account(client)
    r = client.post("/api/auth/forgot", json={"email": email.upper()})
    assert r.status_code == 200 and r.json() == {"sent": True, "minutes": 15}
    assert len(outbox) == 1 and outbox[0][0] == email and "reset code" in outbox[0][1]
    code = code_in(outbox[0])
    row = sql("select reset_code_hash, reset_expires_at, reset_attempts from users where nid_hash = %s", core.nid_hash(nid))[0]
    assert row[0] and code not in row[0] and row[1] is not None and row[2] == 0
    client.post("/api/auth/forgot", json={"email": email})                                      # right away again: no second email
    assert len(outbox) == 1


def test_forgot_answers_the_same_for_unknown_and_known_addresses(client, outbox):
    _, email, _ = new_account(client)
    known = client.post("/api/auth/forgot", json={"email": email})
    unknown = client.post("/api/auth/forgot", json={"email": "nobody-here@example.com"})
    assert known.status_code == unknown.status_code == 200 and known.json() == unknown.json()
    assert len(outbox) == 1                                                                     # nothing was sent for the unknown one


def test_forgot_is_refused_clearly_when_email_is_not_set_up(client, monkeypatch):
    _, email, _ = new_account(client)
    monkeypatch.setattr(routes, "email_ready", lambda: False)
    r = client.post("/api/auth/forgot", json={"email": email})
    assert r.status_code == 503 and r.json()["error"]["code"] == "email_not_set_up"


def test_forgot_is_rate_limited_per_address(client):
    _, email, _ = new_account(client)
    codes = [client.post("/api/auth/forgot", json={"email": email}).status_code for _ in range(5)]
    assert codes[:3] == [200, 200, 200] and 429 in codes[3:]


def test_a_disabled_account_gets_no_code(client, outbox):
    nid, email, _ = new_account(client)
    sql("update users set disabled = true where nid_hash = %s", core.nid_hash(nid))
    assert client.post("/api/auth/forgot", json={"email": email}).status_code == 200
    assert outbox == []


# ------------------------------------------------------------------ citizen: reset with the code
def test_reset_changes_the_password_once_and_clears_a_lockout(client, outbox):
    nid, email, _ = new_account(client)
    for _ in range(core_lockout()):
        login(client, nid, "Wrong-Pass-999")
    assert login(client, nid, OK_PW).status_code == 429                                         # locked
    client.post("/api/auth/forgot", json={"email": email})
    code = code_in(outbox[0])
    new_pw = "Harbour-Light-77"
    r = client.post("/api/auth/reset", json={"email": email, "code": code, "new_password": new_pw})
    assert r.status_code == 200 and r.json() == {"reset": True}
    assert login(client, nid, new_pw).status_code == 200                                        # new password works, lock is gone
    assert login(client, nid, OK_PW).status_code == 401                                         # old one does not
    assert any("was changed" in m[1] for m in outbox)                                           # the owner is told
    again = client.post("/api/auth/reset", json={"email": email, "code": code, "new_password": "Another-Pass-88"})
    assert again.status_code == 400 and again.json()["error"]["code"] == "invalid_code"         # a code works once


def core_lockout():
    return core.LOCKOUT_AFTER if hasattr(core, "LOCKOUT_AFTER") else routes.LOCKOUT_AFTER


def test_wrong_codes_burn_the_code_after_five_tries(client, outbox):
    nid, email, _ = new_account(client)
    client.post("/api/auth/forgot", json={"email": email})
    code = code_in(outbox[0])
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        r = client.post("/api/auth/reset", json={"email": email, "code": wrong, "new_password": "Harbour-Light-77"})
        assert r.status_code == 400
    r = client.post("/api/auth/reset", json={"email": email, "code": code, "new_password": "Harbour-Light-77"})
    assert r.status_code == 400                                                                 # even the right code is dead now
    assert login(client, nid, OK_PW).status_code == 200                                         # password untouched


def test_expired_code_is_refused(client, outbox):
    nid, email, _ = new_account(client)
    client.post("/api/auth/forgot", json={"email": email})
    sql("update users set reset_expires_at = now() - interval '1 minute' where nid_hash = %s", core.nid_hash(nid))
    r = client.post("/api/auth/reset", json={"email": email, "code": code_in(outbox[0]), "new_password": "Harbour-Light-77"})
    assert r.status_code == 400


def test_weak_new_password_keeps_the_code_usable(client, outbox):
    nid, email, _ = new_account(client)
    client.post("/api/auth/forgot", json={"email": email})
    code = code_in(outbox[0])
    weak = client.post("/api/auth/reset", json={"email": email, "code": code, "new_password": "short1"})
    assert weak.status_code == 422 and weak.json()["error"]["code"] == "weak_password"
    ok = client.post("/api/auth/reset", json={"email": email, "code": code, "new_password": "Harbour-Light-77"})
    assert ok.status_code == 200


def test_reset_for_an_unknown_email_fails_like_a_wrong_code(client):
    r = client.post("/api/auth/reset", json={"email": "nobody-here@example.com", "code": "123456", "new_password": "Harbour-Light-77"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_code"


def test_a_code_cannot_be_used_on_another_account(client, outbox):
    _, email_a, _ = new_account(client)
    nid_b, email_b, _ = new_account(client)
    client.post("/api/auth/forgot", json={"email": email_a})
    code_a = code_in(outbox[0])
    r = client.post("/api/auth/reset", json={"email": email_b, "code": code_a, "new_password": "Harbour-Light-77"})
    assert r.status_code == 400
    assert login(client, nid_b, OK_PW).status_code == 200


# ------------------------------------------------------------------ citizen: recovery email for older accounts
def test_an_older_account_adds_its_email_with_the_password(client, outbox):
    i = next(_n)
    nid = fresh_nid()
    sql("insert into users (nid_hash, nid_masked, full_name, password_hash) values (%s, %s, %s, %s)",
        core.nid_hash(nid), core.nid_masked(nid), "Old Account", core.hash_password(OK_PW))
    token = login(client, nid, OK_PW).json()["token"]
    auth = {"Authorization": f"Bearer {token}"}
    me = client.get("/api/auth/me", headers=auth).json()["user"]
    assert me["has_email"] is False and me["email"] is None
    email = f"older{i}-{nid[-7:].lower()}@example.com"
    assert client.put("/api/auth/me/email", headers=auth, json={"email": email, "password": "Wrong-Pass-999"}).status_code == 401
    other_nid, other_email, _ = new_account(client)
    taken = client.put("/api/auth/me/email", headers=auth, json={"email": other_email, "password": OK_PW})
    assert taken.status_code == 409 and taken.json()["error"]["code"] == "email_taken"
    r = client.put("/api/auth/me/email", headers=auth, json={"email": email, "password": OK_PW})
    assert r.status_code == 200 and r.json()["user"]["has_email"] is True
    assert client.get("/api/auth/me", headers=auth).json()["user"]["email"].endswith("@example.com")
    client.post("/api/auth/forgot", json={"email": email})
    assert len(outbox) == 1                                                                     # and now the reset works for them
    assert client.put("/api/auth/me/email", json={"email": email, "password": OK_PW}).status_code == 401  # needs a sign-in


# ------------------------------------------------------------------ administrators: change own password
def admin_login(client, pw=ADMIN[1]):
    return client.post("/api/admin/login", json={"email": ADMIN[0], "password": pw})


def test_admin_changes_their_own_password_and_it_is_audited(client):
    token = admin_login(client).json()["token"]
    auth = {"Authorization": f"Bearer {token}"}
    new_pw = "Coral-Reef-Admin-55"
    try:
        assert client.post("/api/admin/password", json={"current_password": ADMIN[1], "new_password": new_pw}).status_code == 401  # signed out
        bad = client.post("/api/admin/password", headers=auth, json={"current_password": "Wrong-Pass-1234", "new_password": new_pw})
        assert bad.status_code == 400 and bad.json()["error"]["code"] == "wrong_password"      # not 401: that would end the dashboard session
        assert client.get("/api/admin/me", headers=auth).status_code == 200
        for weak in ("short1A", "onlyletterslongenough", "1234567890123", ADMIN[1]):
            r = client.post("/api/admin/password", headers=auth, json={"current_password": ADMIN[1], "new_password": weak})
            assert r.status_code == 422 and r.json()["error"]["code"] == "weak_password", weak
        assert admin_login(client).status_code == 200                                           # nothing changed yet
        ok = client.post("/api/admin/password", headers=auth, json={"current_password": ADMIN[1], "new_password": new_pw})
        assert ok.status_code == 200 and ok.json() == {"changed": True}
        assert admin_login(client).status_code == 401                                           # old password is dead
        assert admin_login(client, new_pw).status_code == 200
        assert client.get("/api/admin/me", headers=auth).status_code == 200                     # this session carries on
        assert sql("select count(*) from report_audit where action = 'password_change' and admin_id = %s", ADMIN_ID)[0][0] >= 1
    finally:  # put the shared test password back for the other test files
        core.limiter.reset()
        t = admin_login(client, new_pw)
        if t.status_code == 200:
            client.post("/api/admin/password", headers={"Authorization": f"Bearer {t.json()['token']}"},
                        json={"current_password": new_pw, "new_password": ADMIN[1]})
    assert admin_login(client).status_code == 200
