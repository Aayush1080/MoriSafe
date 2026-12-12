"""Admin app: long "remember me" sign-in and new-report alerts for reviewers.

These tests use an in-memory stand-in for the database, so they run anywhere (no devstack needed):
    python -m pytest -q tests/test_admin_push.py"""
import io
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

for _k, _v in {"SUPABASE_URL": "https://x.supabase.co", "SUPABASE_SERVICE_ROLE_KEY": "k", "APP_SECRET": "s" * 40,
               "AUTO_DELETE_HOURS": "0", "HUMAN_CHECK": "off", "FIREBASE_SERVICE_ACCOUNT": ""}.items():
    os.environ.setdefault(_k, _v)

import jwt  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

from app import cleanup, core, push, routes, rules  # noqa: E402
from app.core import Admin, User  # noqa: E402
from app.main import create_app  # noqa: E402

@pytest.fixture(autouse=True)
def _rate_limits_off(monkeypatch):
    """Only this file runs with the limits off, so the other test files still see them."""
    monkeypatch.setenv("RATE_LIMITS", "off")
    core.settings.cache_clear()


NOW = datetime.now(timezone.utc)
iso = lambda h: (NOW - timedelta(hours=h)).isoformat()  # noqa: E731


# ---------------------------------------------------------------- a tiny in-memory database
class Res:
    def __init__(self, data):
        self.data = data


class Q:
    def __init__(self, db, name):
        self.db, self.name, self.filters, self.op, self.payload, self.conflict, self.n = db, name, [], "select", None, None, None
        self.sort = self.rng = None

    def select(self, *_a):
        self.op = "select"
        return self

    def in_(self, col, vals):
        self.filters.append(lambda r: r.get(col) in vals)
        return self

    def eq(self, col, val):
        self.filters.append(lambda r: r.get(col) == val)
        return self

    def lt(self, col, val):
        self.filters.append(lambda r: r.get(col) < val)
        return self

    @property
    def not_(self):
        outer = self

        class Not:
            def is_(self, col, val):  # .not_.is_("push_token", "null"): the column is not null
                outer.filters.append(lambda r: r.get(col) is not None)
                return outer
        return Not()

    def order(self, col, desc=False):
        self.sort = (col, desc)
        return self

    def range(self, start, end):
        self.rng = (start, end)  # inclusive, like PostgREST
        return self

    def limit(self, n):
        self.n = n
        return self

    def insert(self, row):
        self.op, self.payload = "insert", row
        return self

    def upsert(self, row, on_conflict=None):
        self.op, self.payload, self.conflict = "upsert", row, on_conflict
        return self

    def delete(self):
        self.op = "delete"
        return self

    def execute(self):
        rows = self.db.tables.setdefault(self.name, [])
        if self.op == "insert":
            self.db.seq += 1  # report_audit has a numeric identity id that only ever grows
            row = {"id": self.db.seq if self.name == "report_audit" else str(uuid.uuid4()), "created_at": NOW.isoformat(), **self.payload}
            rows.append(row)
            return Res([row])
        if self.op == "upsert":
            keys = self.conflict.split(",")  # e.g. "report_id,voter"
            old = next((r for r in rows if all(r.get(k) == self.payload.get(k) for k in keys)), None)
            if old:
                old.update(self.payload)
            else:
                rows.append(dict(self.payload))
            return Res([self.payload])
        hit = [r for r in rows if all(f(r) for f in self.filters)]
        if self.op == "delete":
            for r in hit:
                rows.remove(r)
            return Res(hit)
        if self.sort:
            hit = sorted(hit, key=lambda r: r[self.sort[0]], reverse=self.sort[1])
        if self.rng:
            hit = hit[self.rng[0]: self.rng[1] + 1]
        return Res([dict(r) for r in hit][: self.n])


class FakeStorage:
    def __init__(self):
        self.calls, self.removed = [], []

    def from_(self, bucket):
        return self

    def create_signed_urls(self, paths, ttl):
        self.calls.append(list(paths))
        return [{"path": p, "signedURL": f"https://s/{p}?n={len(self.calls)}", "error": None} for p in paths]

    def remove(self, paths):
        self.removed += list(paths)


class FakeDB:
    def __init__(self):
        self.tables = {}
        self.seq = 0
        self.storage = FakeStorage()

    def table(self, name):
        return Q(self, name)


@pytest.fixture()
def fake(monkeypatch):
    db = FakeDB()
    monkeypatch.setattr(routes, "db", lambda: db)
    monkeypatch.setattr(push, "db", lambda: db)
    monkeypatch.setattr(core, "db", lambda: db)
    monkeypatch.setattr(cleanup, "db", lambda: db)
    monkeypatch.setattr(rules, "db", lambda: db)
    rules._URL_CACHE.clear()
    core.limiter.reset()
    return db


@pytest.fixture()
def client(fake, monkeypatch):
    admins = {"u-mod": Admin("u-mod", "mod@x.test", "Mod", "moderator"), "u-view": Admin("u-view", "v@x.test", "View", "viewer"),
              "u-adm": Admin("u-adm", "a@x.test", "Adm", "admin")}
    monkeypatch.setattr(core, "load_admin", lambda uid: admins.get(uid))
    monkeypatch.setattr(routes, "load_admin", lambda uid: admins.get(uid))
    monkeypatch.setattr(routes, "supabase_password_login", lambda email, pw: {"mod@x.test": "u-mod", "a@x.test": "u-adm"}.get(email))
    monkeypatch.setattr(routes, "_audit", lambda *a, **k: None)
    return TestClient(create_app())


def token_for(client, email="mod@x.test", remember=None):
    body = {"email": email, "password": "pw"}
    if remember is not None:
        body["remember"] = remember
    r = client.post("/api/admin/login", json=body)
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------- stay signed in
def test_browser_login_keeps_the_short_session(client):
    d = token_for(client)
    c = jwt.decode(d["token"], core.settings().app_secret, algorithms=["HS256"])
    assert c["exp"] - c["iat"] == int(core.settings().session_hours * 3600) == 8 * 3600


def test_app_login_with_remember_lasts_30_days(client):
    d = token_for(client, remember=True)
    c = jwt.decode(d["token"], core.settings().app_secret, algorithms=["HS256"])
    assert c["exp"] - c["iat"] == 30 * 24 * 3600
    assert abs(d["expires_at"] - (time.time() + 30 * 24 * 3600)) < 5


def test_remember_still_requires_valid_credentials_and_admin_status(client):
    r = client.post("/api/admin/login", json={"email": "nobody@x.test", "password": "pw", "remember": True})
    assert r.status_code == 401


def test_removing_an_admin_cuts_off_even_a_long_session(client, monkeypatch):
    d = token_for(client, remember=True)
    auth = {"Authorization": "Bearer " + d["token"]}
    assert client.get("/api/admin/me", headers=auth).status_code == 200
    monkeypatch.setattr(core, "load_admin", lambda uid: None)  # removed from public.admins
    assert client.get("/api/admin/me", headers=auth).status_code == 401


# ---------------------------------------------------------------- admin phone registration
def test_register_move_and_forget_an_admin_phone(client, fake):
    mod = {"Authorization": "Bearer " + token_for(client, "mod@x.test", True)["token"]}
    adm = {"Authorization": "Bearer " + token_for(client, "a@x.test", True)["token"]}
    tok = "T" * 40
    assert client.put("/api/admin/devices", json={"push_token": tok, "platform": "android"}, headers=mod).status_code == 204
    assert [(r["push_token"], r["admin_id"]) for r in fake.tables["admin_devices"]] == [(tok, "u-mod")]
    # the same phone signed in by someone else: reassigned, not duplicated
    assert client.put("/api/admin/devices", json={"push_token": tok, "platform": "android"}, headers=adm).status_code == 204
    assert [(r["push_token"], r["admin_id"]) for r in fake.tables["admin_devices"]] == [(tok, "u-adm")]
    # one admin cannot remove another admin's phone
    assert client.request("DELETE", "/api/admin/devices", json={"push_token": tok}, headers=mod).status_code == 204
    assert len(fake.tables["admin_devices"]) == 1
    assert client.request("DELETE", "/api/admin/devices", json={"push_token": tok}, headers=adm).status_code == 204
    assert fake.tables["admin_devices"] == []


def test_phone_registration_needs_an_admin_session_and_a_real_token(client):
    assert client.put("/api/admin/devices", json={"push_token": "T" * 40}).status_code == 401
    auth = {"Authorization": "Bearer " + token_for(client)["token"]}
    assert client.put("/api/admin/devices", json={"push_token": "short"}, headers=auth).status_code == 422


# ---------------------------------------------------------------- who gets the alert
def test_select_admin_targets():
    devs = [{"push_token": "a" * 30, "admin_id": "u-mod", "updated_at": iso(1)},
            {"push_token": "b" * 30, "admin_id": "u-view", "updated_at": iso(1)},   # viewer: cannot review
            {"push_token": "c" * 30, "admin_id": "u-adm", "updated_at": iso(24 * 60)},  # not seen for 60 days
            {"push_token": "a" * 30, "admin_id": "u-mod", "updated_at": iso(1)},     # duplicate address
            {"push_token": "d" * 30, "admin_id": "u-adm", "updated_at": None},         # no timestamp: kept
            {"push_token": None, "admin_id": "u-adm", "updated_at": iso(1)}]
    out = push.select_admin_targets(devs, {"u-mod", "u-adm"}, NOW - timedelta(days=31))
    assert [d["push_token"] for d in out] == ["a" * 30, "d" * 30]


# ---------------------------------------------------------------- sending
class FakeResp:
    def __init__(self, code, text=""):
        self.status_code, self.text = code, text


class FakeHttp:
    sent = []
    plan = {}

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def post(self, url, headers=None, json=None):
        m = json["message"]
        FakeHttp.sent.append(m)
        return FakeResp(*FakeHttp.plan.get(m["token"], (200,)))


@pytest.fixture()
def fcm(monkeypatch):
    FakeHttp.sent, FakeHttp.plan = [], {}
    monkeypatch.setattr(push.httpx, "Client", FakeHttp)
    monkeypatch.setattr(push, "_credentials", lambda: (SimpleNamespace(token="tok", refresh=lambda req: None), "proj"))
    monkeypatch.setattr(push, "settings", lambda: SimpleNamespace(firebase_credentials="key.json", remember_hours=720))
    return FakeHttp


def seed_admins(db):
    db.tables["admins"] = [{"user_id": "u-mod", "role": "moderator"}, {"user_id": "u-view", "role": "viewer"}, {"user_id": "u-adm", "role": "admin"}]
    db.tables["admin_devices"] = [{"push_token": "mod-phone-" + "x" * 20, "admin_id": "u-mod", "updated_at": iso(2)},
                                  {"push_token": "view-phone-" + "x" * 20, "admin_id": "u-view", "updated_at": iso(2)},
                                  {"push_token": "gone-phone-" + "x" * 20, "admin_id": "u-adm", "updated_at": iso(2)}]


def test_reviewers_are_alerted_and_dead_phones_are_forgotten(fake, fcm):
    seed_admins(fake)
    fcm.plan = {"gone-phone-" + "x" * 20: (404, '{"error":{"status":"NOT_FOUND","details":[{"errorCode":"UNREGISTERED"}]}}')}
    n = push.notify_admins_new_report({"id": "r1", "category": "Fire", "custom_category": None, "location_name": "Royal Road", "town": "Port Louis"})
    assert n == 1  # the moderator's phone; the viewer is skipped, the dead phone failed
    m = {x["token"]: x for x in fcm.sent}
    assert set(m) == {"mod-phone-" + "x" * 20, "gone-phone-" + "x" * 20}
    one = m["mod-phone-" + "x" * 20]
    assert one["notification"] == {"title": "New report to review", "body": "Fire - Royal Road"}
    assert one["data"] == {"report_id": "r1", "kind": "review"}
    assert one["android"]["notification"]["channel_id"] == "review"
    assert sorted(r["admin_id"] for r in fake.tables["admin_devices"]) == ["u-mod", "u-view"]  # dead phone removed


def test_other_names_use_the_custom_label_and_missing_location_falls_back(fake, fcm):
    seed_admins(fake)
    push.notify_admins_new_report({"id": "r2", "category": "Other", "custom_category": "Fallen tree", "location_name": None, "town": None})
    assert fcm.sent[0]["notification"]["body"] == "Fallen tree - Mauritius"


def test_no_phones_or_no_firebase_key_is_harmless(fake, fcm, monkeypatch):
    assert push.notify_admins_new_report({"id": "r3", "category": "Fire"}) == 0 and fcm.sent == []
    seed_admins(fake)
    monkeypatch.setattr(push, "settings", lambda: SimpleNamespace(firebase_credentials=None, remember_hours=720))
    assert push.notify_admins_new_report({"id": "r4", "category": "Fire"}) == 0 and fcm.sent == []


def test_a_failure_while_alerting_never_raises(fake, fcm, monkeypatch):
    seed_admins(fake)
    monkeypatch.setattr(push, "_credentials", lambda: (_ for _ in ()).throw(RuntimeError("bad key")))
    assert push.notify_admins_new_report({"id": "r5", "category": "Fire"}) == 0


# ---------------------------------------------------------------- the trigger: a citizen submits a report
def jpeg():
    out = io.BytesIO()
    Image.new("RGB", (400, 300), (30, 120, 200)).save(out, "JPEG")
    return out.getvalue()


@pytest.fixture()
def submit(client, fake, monkeypatch):
    alerts = []
    monkeypatch.setattr(push, "notify_admins_new_report", lambda rep: alerts.append(rep))
    monkeypatch.setattr(routes, "store_photo", lambda p: "photos/x.jpg")
    cands = []
    monkeypatch.setattr(routes, "_duplicate_candidates", lambda *a: cands)
    client.app.dependency_overrides[core.current_user] = lambda: User("u1", "Test", "citizen", "A******1")

    def go(**extra):
        data = {"category": "Fire", "location_name": "Royal Road", "latitude": "-20.16", "longitude": "57.50", "observed_time": "08:30",
                "my_latitude": "-20.16", "my_longitude": "57.50", **extra}
        return client.post("/api/reports", data=data, files={"photo": ("p.jpg", jpeg(), "image/jpeg")},
                           headers={"X-Device-Id": str(uuid.uuid4())})
    go.alerts, go.cands = alerts, cands
    return go


def test_a_new_report_alerts_reviewers_once(submit):
    r = submit()
    assert r.status_code == 201, r.text
    assert len(submit.alerts) == 1
    assert submit.alerts[0]["id"] == r.json()["report"]["id"] and submit.alerts[0]["category"] == "Fire"


def test_a_report_merged_into_an_open_incident_does_not_alert_again(submit):
    submit.cands.append({"id": "existing-1", "status": "pending", "km": 0.1, "category": "Fire"})
    r = submit()
    assert r.status_code == 201, r.text
    assert r.json()["report"]["merged"] is True and submit.alerts == []


# ---------------------------------------------------------------- the audit log keeps only the newest entries
def keep(monkeypatch, n):
    monkeypatch.setattr(core, "settings", lambda: SimpleNamespace(audit_keep=n))


def audit_ids(fake):
    return [r["id"] for r in fake.tables.get("report_audit", [])]


def test_the_default_limit_is_100(monkeypatch):
    monkeypatch.delenv("AUDIT_KEEP", raising=False)
    assert core.Settings.from_env().audit_keep == 100
    monkeypatch.setenv("AUDIT_KEEP", "250")
    assert core.Settings.from_env().audit_keep == 250


def test_old_audit_entries_are_deleted_as_new_ones_arrive(fake, monkeypatch):
    keep(monkeypatch, 5)
    adm = Admin("u-adm", "a@x.test", "Adm", "admin")
    for i in range(12):
        routes._audit(adm, None, "edit", changes={"n": i})
    assert audit_ids(fake) == [8, 9, 10, 11, 12]  # the newest five survive


def test_nothing_is_deleted_below_the_limit(fake, monkeypatch):
    keep(monkeypatch, 100)
    adm = Admin("u-adm", "a@x.test", "Adm", "admin")
    for _ in range(100):
        routes._audit(adm, None, "login")
    assert len(audit_ids(fake)) == 100 and core.prune_audit() == 0
    routes._audit(adm, None, "login")  # the 101st pushes the oldest out
    assert audit_ids(fake) == list(range(2, 102))


def test_an_existing_backlog_is_trimmed_by_the_next_entry(fake, monkeypatch):
    keep(monkeypatch, 100)
    fake.tables["report_audit"] = [{"id": i, "action": "edit"} for i in range(1, 251)]
    fake.seq = 250
    routes._audit(Admin("u-adm", "a@x.test", "Adm", "admin"), None, "login")
    assert audit_ids(fake) == list(range(152, 252))


def test_a_limit_of_zero_keeps_everything(fake, monkeypatch):
    keep(monkeypatch, 0)
    adm = Admin("u-adm", "a@x.test", "Adm", "admin")
    for _ in range(30):
        routes._audit(adm, None, "login")
    assert len(audit_ids(fake)) == 30


def test_a_failing_trim_never_breaks_the_action(fake, monkeypatch):
    keep(monkeypatch, 5)

    def boom():
        raise RuntimeError("database down")
    adm = Admin("u-adm", "a@x.test", "Adm", "admin")
    routes._audit(adm, None, "login")
    monkeypatch.setattr(core, "db", boom)
    assert core.prune_audit() == 0          # logged, not raised
    routes._audit(adm, None, "login")        # the insert itself still works through routes.db
    assert len(audit_ids(fake)) == 2


def test_the_automatic_deletion_line_also_trims(fake, monkeypatch):
    keep(monkeypatch, 3)
    adm = Admin("u-adm", "a@x.test", "Adm", "admin")
    for _ in range(3):
        routes._audit(adm, None, "login")
    cleanup._audit(2, 1, 20)
    ids = audit_ids(fake)
    assert ids == [2, 3, 4]
    last = fake.tables["report_audit"][-1]
    assert last["admin_email"] == "system (auto-delete)" and last["changes"]["reports"] == 2


# ---------------------------------------------------------------- update 4: 48 h, 100 m answers with a photo, "may be gone" alert
def test_the_new_rules():
    assert (rules.CURRENT_HOURS, rules.OLDER_HOURS, rules.NEAR_KM) == (48, 24, 1)
    assert rules.GONE_ALERT_AT == 10 and rules.FEEDBACK_KM == 0.15


def test_automatic_deletion_defaults_to_48_hours(monkeypatch):
    monkeypatch.delenv("AUTO_DELETE_HOURS", raising=False)
    assert cleanup.retention_hours() == 48


@pytest.fixture()
def fb(client, fake, monkeypatch):
    rep = {"id": str(uuid.uuid4()), "category": "Fire", "latitude": -20.16, "longitude": 57.50, "location_name": "Royal Road", "town": "Port Louis"}
    monkeypatch.setattr(routes, "_public_rows", lambda **k: [rep])
    stored, alerts = [], []
    monkeypatch.setattr(routes, "store_photo", lambda p: (stored.append(p), f"photos/fb{len(stored)}.jpg")[1])
    monkeypatch.setattr(push, "notify_admins_report_gone", lambda r, n: alerts.append((r["id"], n)))

    def go(still, lat=-20.16, lng=57.50, photo=False, dev=None):
        data = {"still_there": "true" if still else "false"}
        if lat is not None:
            data.update(my_latitude=str(lat), my_longitude=str(lng))
        files = {"photo": ("p.jpg", jpeg(), "image/jpeg")} if photo else None
        return client.post(f"/api/reports/{rep['id']}/feedback", data=data, files=files, headers={"X-Device-Id": dev or str(uuid.uuid4())})
    go.rep, go.stored, go.alerts = rep, stored, alerts
    return go


def test_an_answer_from_within_100_m_is_recorded(fb, fake):
    assert fb(True).status_code == 200
    assert len(fake.tables["report_feedback"]) == 1 and "photo_path" not in fake.tables["report_feedback"][0]


def test_an_answer_from_far_away_or_without_a_position_is_refused(fb, fake):
    r = fb(True, lat=-20.1600 + 0.0020)  # about 220 m north
    assert r.status_code == 403 and r.json()["error"]["code"] == "feedback_too_far"
    assert fb(True, lat=None).status_code == 422
    assert fb(True, lat=10.0, lng=10.0).status_code == 403
    assert fake.tables.get("report_feedback", []) == []


def test_the_answer_can_carry_an_optional_photo_and_a_new_photo_replaces_the_old(fb, fake):
    dev = str(uuid.uuid4())
    assert fb(True, photo=True, dev=dev).status_code == 200
    assert [r["photo_path"] for r in fake.tables["report_feedback"]] == ["photos/fb1.jpg"]
    assert fb(False, photo=True, dev=dev).status_code == 200  # same person answers again with a new photo
    assert [r["photo_path"] for r in fake.tables["report_feedback"]] == ["photos/fb2.jpg"] and fake.storage.removed == ["photos/fb1.jpg"]
    assert fb(False, dev=dev).status_code == 200  # a later answer without a photo keeps the photo
    assert fake.tables["report_feedback"][0]["photo_path"] == "photos/fb2.jpg"


def test_ten_people_saying_it_is_gone_alert_the_reviewers_once(fb, fake):
    for i in range(9):
        assert fb(False).status_code == 200
    assert fb.alerts == []
    assert fb(True).status_code == 200 and fb.alerts == []      # "still there" does not count
    assert fb(False).status_code == 200
    assert fb.alerts == [(fb.rep["id"], 10)]
    assert fb(False).status_code == 200 and len(fb.alerts) == 1  # the 11th does not alert again


def test_the_gone_alert_text(monkeypatch, fake):
    seen = []
    monkeypatch.setattr(push, "_notify_reviewers", lambda rid, title, body, kind: seen.append((rid, title, body, kind)) or 1)
    push.notify_admins_report_gone({"id": "r1", "category": "Fire", "location_name": "Royal Road"}, 10)
    assert seen[0][1] == "Report may be gone" and seen[0][3] == "gone" and "10 people say it is gone" in seen[0][2] and "Royal Road" in seen[0][2]


def test_superadmin_is_no_longer_a_role(client):
    auth = {"Authorization": "Bearer " + token_for(client, "a@x.test", True)["token"]}
    r = client.post("/api/admin/admins", json={"email": "n@x.test", "password": "longenough1", "role": "superadmin"}, headers=auth)
    assert r.status_code == 422
    assert client.patch(f"/api/admin/admins/{uuid.uuid4()}", json={"role": "superadmin"}, headers=auth).status_code == 422


def test_an_old_superadmin_row_is_treated_as_admin(fake):
    fake.tables["admins"] = [{"user_id": "u9", "email": "s@x.test", "full_name": "S", "role": "superadmin"}]
    assert core.load_admin("u9").role == "admin"


def test_photo_links_are_reused_instead_of_asked_for_again(fake):
    first = rules.signed_urls(["a.jpg", "b.jpg"], 3600)
    again = rules.signed_urls(["a.jpg", "b.jpg", "c.jpg"], 3600)
    assert again["a.jpg"] == first["a.jpg"] and again["b.jpg"] == first["b.jpg"]
    assert fake.storage.calls == [["a.jpg", "b.jpg"], ["c.jpg"]]


def test_confirmation_photo_paths_are_listed_for_deletion(fake):
    fake.tables["report_feedback"] = [{"report_id": "r1", "voter": "d:1", "photo_path": "p1.jpg"}, {"report_id": "r1", "voter": "d:2", "photo_path": None},
                                      {"report_id": "r2", "voter": "d:3", "photo_path": "p3.jpg"}, {"report_id": "r9", "voter": "d:4", "photo_path": "x.jpg"}]
    assert sorted(rules.feedback_photo_paths(["r1", "r2"])) == ["p1.jpg", "p3.jpg"]


def test_citizen_push_carries_the_position_so_the_app_can_word_the_100_m_notice(fake, fcm):
    fake.tables["devices"] = [{"device_hash": "d1", "push_token": "cit-phone-" + "x" * 20, "notify_categories": None,
                               "only_nearby": True, "approx_lat": -20.162, "approx_lng": 57.502}]
    n = push.notify_approved({"id": "r9", "category": "Fire", "custom_category": None, "location_name": "Royal Road",
                              "latitude": -20.1625, "longitude": 57.5025})
    assert n == 1 and len(fcm.sent) == 1  # exactly one message for the incident
    m = fcm.sent[0]
    assert m["data"] == {"report_id": "r9", "label": "Fire", "lat": "-20.1625", "lng": "57.5025"}
    assert all(isinstance(v, str) for v in m["data"].values())  # FCM data values must be strings
