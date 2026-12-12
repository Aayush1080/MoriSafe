"""End-to-end API tests against the local stack (PostgreSQL + PostgREST + auth/storage stand-ins).

Run:  devstack/reset_db.sh  &&  (devstack/serve.sh &)  &&  python -m pytest -q
Tests 1-6 from the brief are test_1_* ... test_6_*.

Reports can only be sent by a signed-in citizen who is within 500 m of the incident, so submit() signs in a fresh
citizen for every call (unless one is passed in) and sends the reporter's position as the incident's position.
The proof-of-work human check is switched off here; it is tested in test_passwords.py and test_proxy_ip.py."""
import io
import os
import time
import uuid
from pathlib import Path

import httpx
import jwt
import psycopg
import pytest
from PIL import Image

ENV = Path(__file__).resolve().parent.parent / "devstack" / ".env.devstack"
for _line in ENV.read_text().splitlines():
    if "=" in _line:
        _k, _v = _line.split("=", 1)
        os.environ[_k] = _v
os.environ["FIREBASE_SERVICE_ACCOUNT"] = ""
os.environ["AUTO_DELETE_HOURS"] = "0"  # the tests seed old reports on purpose; keep the automatic deletion off
os.environ["HUMAN_CHECK"] = "off"      # no proof-of-work puzzle in these tests

from fastapi.testclient import TestClient  # noqa: E402

from app import core  # noqa: E402
from app.main import create_app  # noqa: E402
from app.push import select_targets  # noqa: E402
from app.routes import CHECKLIST  # noqa: E402

DB = "postgresql://postgres@127.0.0.1:5432/morisafe"
URL = os.environ["SUPABASE_URL"]
FILES = Path(os.environ["DEVSTACK_FILES"]) / "report-photos"
ADMIN = ("admin@morisafe.test", "Admin-Pass-123")
ADMIN_ID = "11111111-1111-4111-8111-111111111111"
_spot = iter(range(100))


def spot():
    """A fresh location ~2 km from every other test's, so duplicate checks don't interfere."""
    i = next(_spot)
    return -20.48 + (i % 20) * 0.025, 57.40 + (i // 20) * 0.03


def sql(q, *args):
    with psycopg.connect(DB, autocommit=True) as c:
        cur = c.execute(q, args or None)
        return cur.fetchall() if cur.description else None


@pytest.fixture(scope="session", autouse=True)
def _clean_previous_runs():
    """Remove reports left by an earlier test run so reruns start from the migrated seed data."""
    sql("delete from reports where id::text not like 'aaaaaaaa%'")
    sql("delete from devices")
    sql("delete from report_audit")


@pytest.fixture(autouse=True)
def _fresh_limits():
    core.limiter.reset()


@pytest.fixture(scope="module")
def client():
    return TestClient(create_app())


def jpeg(size=(800, 600), color=(30, 120, 200), exif=True) -> bytes:
    img, out = Image.new("RGB", size, color), io.BytesIO()
    if exif:
        ex = Image.Exif()
        ex[0x010F] = "TestCam"   # camera make
        ex[0x0112] = 6           # orientation: rotate 90 degrees
        img.save(out, "JPEG", exif=ex.tobytes())
    else:
        img.save(out, "JPEG")
    return out.getvalue()


def citizen():
    """A signed-in citizen: the account is created straight in the database and given a real sign-in token."""
    tag = uuid.uuid4().hex
    uid = sql("insert into users (nid_hash, nid_masked, full_name, password_hash, email) values (%s, 'T*********', 'Test Citizen', 'scrypt$test', %s) "
              "returning id::text", tag, f"{tag[:12]}@example.com")[0][0]
    row = {"id": uid, "full_name": "Test Citizen", "role": "citizen", "nid_masked": "T*********"}
    return {"Authorization": "Bearer " + core.issue_user_token(core.user_from_row(row))["token"]}


def submit(client, lat, lng, cat="Flooding", photo=None, device=None, name="p.jpg", ctype="image/jpeg", user=None, **extra):
    """Sends a report as a citizen (a new one each time unless `user` is given), standing at the incident."""
    data = {"category": cat, "location_name": "Royal Road, Port Louis", "latitude": str(lat), "longitude": str(lng),
            "observed_time": "08:30", "my_latitude": str(lat), "my_longitude": str(lng), **{k: str(v) for k, v in extra.items()}}
    files = {"photo": (name, jpeg() if photo is None else photo, ctype)}
    return client.post("/api/reports", data=data, files=files, headers={"X-Device-Id": device or str(uuid.uuid4()), **(user or citizen())})


def login(client, creds=ADMIN):
    r = client.post("/api/admin/login", json={"email": creds[0], "password": creds[1]})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}


def set_status(client, auth, rid, status, reason=None, checklist=True):
    """Approving needs every point of the review checklist ticked; pass checklist=None to send none."""
    body = {"status": status, "reason": reason}
    if status == "approved" and checklist:
        body["checklist"] = {k: True for k in CHECKLIST}
    return client.patch(f"/api/admin/reports/{rid}/status", json=body, headers=auth)


def public(client):
    r = client.get("/api/reports")
    assert r.status_code == 200
    return {x["id"]: x for x in r.json()["reports"]}


# ---------------------------------------------------------------- migration
def test_migration_backfilled_existing_rows_and_locked_down_direct_access(client):
    rows = {r[0]: r[1:] for r in sql("select id::text, category, custom_category, severity, approved_at is not null, "
                                       "observed_at, status from public.reports where id::text like 'aaaaaaaa%'")}
    assert rows["aaaaaaaa-0000-4000-8000-000000000001"][:4] == ("Other", "Fallen tree on road", "info", True)
    flood = rows["aaaaaaaa-0000-4000-8000-000000000002"]
    assert flood[2] == "warning"
    # sent 00:30 Mauritius time on the 14th with "23:59" -> 23:59 on the 13th = 19:59 UTC
    from datetime import datetime, timezone
    assert flood[4] == datetime(2026, 11, 13, 19, 59, tzinfo=timezone.utc)
    assert rows["aaaaaaaa-0000-4000-8000-000000000003"][2:5:2] == ("urgent", None)
    assert sql("select storage_path from report_photos where report_id = 'aaaaaaaa-0000-4000-8000-000000000001'") == [("legacy-1.jpg",)]
    assert sql("select public, allowed_mime_types from storage.buckets where id = 'report-photos'")[0] == (False, ["image/jpeg"])
    policies = {r[0] for r in sql("select policyname from pg_policies where tablename in ('reports', 'objects')")}
    assert not policies & {"public submits", "public reads approved", "anyone uploads report photos", "public reads report photos"}
    assert {"admins read all", "admins update", "admins delete"} <= policies

    # The prototype's public photo URL and its anon-key reads/writes no longer work.
    assert httpx.get(f"{URL}/storage/v1/object/public/report-photos/legacy-1.jpg").status_code == 400
    anon = {"apikey": os.environ["DEVSTACK_ANON_KEY"], "Authorization": "Bearer " + os.environ["DEVSTACK_ANON_KEY"]}
    assert httpx.get(f"{URL}/rest/v1/reports?select=id", headers=anon).json() == []
    ins = httpx.post(f"{URL}/rest/v1/reports", headers=anon, json={"title": "x", "category": "Fire", "latitude": -20.2,
                                                                   "longitude": 57.5, "status": "pending"})
    assert ins.status_code in (401, 403)

    # The legacy approved report is public through the API, with its photo via a signed URL.
    legacy = public(client)["aaaaaaaa-0000-4000-8000-000000000001"]
    assert legacy["label"] == "Fallen tree on road" and legacy["older"] is False
    assert httpx.get(legacy["photo_url"]).headers["content-type"] == "image/jpeg"


# ---------------------------------------------------------------- brief tests 1-6
def test_1_submitted_report_is_saved_pending_with_its_photo_and_not_public(client):
    lat, lng = spot()
    r = submit(client, lat, lng, description="Water across both lanes")
    assert r.status_code == 201, r.text
    rid = r.json()["report"]["id"]
    assert r.json()["report"]["status"] == "pending"
    assert sql("select status, observed_time, reporter_hash is not null, user_id is not null from reports where id = %s", rid) == \
        [("pending", "08:30", True, True)]
    path, mime, size, w, h = sql("select storage_path, mime_type, size_bytes, width, height from report_photos where report_id = %s", rid)[0]
    stored = Image.open(FILES / path)
    assert (mime, stored.format, (w, h), stored.size) == ("image/jpeg", "JPEG", (600, 800), (600, 800))  # EXIF rotation applied
    assert len(stored.getexif()) == 0 and size == (FILES / path).stat().st_size  # metadata (incl. GPS) stripped
    assert rid not in public(client)
    assert client.get(f"/api/reports/{rid}").status_code == 404


def test_2_and_3_admin_reviews_photo_and_location_then_approval_publishes(client):
    lat, lng = spot()
    rid = submit(client, lat, lng, cat="Accident").json()["report"]["id"]
    auth = login(client)
    listed = {x["id"]: x for x in client.get("/api/admin/reports", headers=auth).json()["reports"]}
    item = listed[rid]
    assert item["status"] == "pending" and (item["latitude"], item["longitude"]) == (lat, lng)
    photo = httpx.get(item["image_url"])
    assert photo.status_code == 200 and photo.headers["content-type"] == "image/jpeg"

    blocked = set_status(client, auth, rid, "approved", checklist=None)     # the six review points must all be ticked
    assert (blocked.status_code, blocked.json()["error"]["code"]) == (422, "checklist_incomplete")
    assert sql("select status from reports where id = %s", rid) == [("pending",)]
    r = set_status(client, auth, rid, "approved")
    assert r.status_code == 200, r.text
    assert sql("select status, reviewed_by::text, approved_at is not null from reports where id = %s", rid) == [("approved", ADMIN_ID, True)]
    assert sql("select action, old_status, new_status, admin_email from report_audit where report_id = %s", rid) == \
        [("status", "pending", "approved", "admin@morisafe.test")]

    pub = public(client)[rid]
    assert (pub["latitude"], pub["longitude"], pub["category"], pub["older"]) == (lat, lng, "Accident", False)
    assert httpx.get(pub["photo_url"]).status_code == 200
    assert client.get(f"/api/reports/{rid}").json()["report"]["id"] == rid
    assert "reporter_hash" not in pub and "reviewed_by" not in pub


def test_4_rejected_and_resolved_reports_never_appear_publicly(client):
    auth = login(client)
    rid = submit(client, *spot(), cat="Fire").json()["report"]["id"]
    assert set_status(client, auth, rid, "rejected").status_code == 422  # a reason is required
    assert set_status(client, auth, rid, "rejected", "Not a real fire, controlled burn").status_code == 200
    assert sql("select status, rejection_reason from reports where id = %s", rid) == [("rejected", "Not a real fire, controlled burn")]
    assert rid not in public(client) and client.get(f"/api/reports/{rid}").status_code == 404

    rid2 = submit(client, *spot(), cat="Fire").json()["report"]["id"]
    set_status(client, auth, rid2, "approved")
    assert rid2 in public(client)
    assert set_status(client, auth, rid2, "resolved").status_code == 200
    assert rid2 not in public(client)


def test_5_reports_and_photos_persist_across_a_server_restart(client):
    rid = submit(client, *spot()).json()["report"]["id"]
    core.settings.cache_clear()
    core.db.cache_clear()
    fresh = TestClient(create_app())  # a brand-new app process: nothing in memory
    detail = fresh.get(f"/api/admin/reports/{rid}", headers=login(fresh)).json()
    assert detail["report"]["status"] == "pending"
    assert httpx.get(detail["report"]["photos"][0]["url"]).status_code == 200


def test_6_security_rejects_unauthorised_and_invalid_requests(client):
    rid = submit(client, *spot()).json()["report"]["id"]
    s = core.settings()
    # no session, garbage, wrong signature, expired
    assert client.get("/api/admin/reports").json()["error"]["code"] == "not_authenticated"
    for token, code in [("garbage", "invalid_token"),
                        (jwt.encode({"sub": ADMIN_ID, "typ": "morisafe-admin", "jti": "x", "exp": time.time() + 99}, "wrong-secret-wrong-secret-wrong-secret"), "invalid_token"),
                        (jwt.encode({"sub": ADMIN_ID, "typ": "morisafe-admin", "jti": "x", "exp": time.time() - 5}, s.app_secret), "session_expired")]:
        r = client.get("/api/admin/reports", headers={"Authorization": f"Bearer {token}"})
        assert (r.status_code, r.json()["error"]["code"]) == (401, code)
    # a member of the public cannot approve
    r = client.patch(f"/api/admin/reports/{rid}/status", json={"status": "approved"})
    assert r.status_code == 401 and sql("select status from reports where id = %s", rid) == [("pending",)]
    # real Supabase account that is not in public.admins; wrong password
    r = client.post("/api/admin/login", json={"email": "citizen@morisafe.test", "password": "Citizen-Pass-123"})
    assert (r.status_code, r.json()["error"]["code"]) == (403, "not_admin")
    r = client.post("/api/admin/login", json={"email": ADMIN[0], "password": "wrong"})
    assert (r.status_code, r.json()["error"]["code"]) == (401, "invalid_credentials")
    assert "token" not in r.text and "password" not in r.text.lower().replace("email or password", "")
    # role checks: viewer can read but not approve or delete
    viewer = login(client, ("viewer@morisafe.test", "Viewer-Pass-123"))
    assert client.get("/api/admin/reports", headers=viewer).status_code == 200
    assert set_status(client, viewer, rid, "approved").status_code == 403
    assert client.delete(f"/api/admin/reports/{rid}", headers=viewer).status_code == 403
    # removing someone from public.admins revokes access immediately
    sql("delete from admins where email = 'viewer@morisafe.test'")
    assert client.get("/api/admin/me", headers=viewer).json()["error"]["code"] == "not_admin"
    sql("insert into admins (user_id, email, full_name, role) values ('33333333-3333-4333-8333-333333333333', 'viewer@morisafe.test', 'Test Viewer', 'viewer')")
    # logout revokes the token
    auth = login(client)
    assert client.post("/api/admin/logout", headers=auth).status_code == 204
    assert client.get("/api/admin/me", headers=auth).status_code == 401

    # invalid uploads: text, a PHP script named .jpg, a GIF, too large
    for payload in [b"just some text pretending to be a photo" * 10, b"<?php system($_GET['c']); ?>" * 10]:
        r = submit(client, *spot(), photo=payload, name="evil.jpg")
        assert (r.status_code, r.json()["error"]["code"]) == (415, "unsupported_photo_type")
    gif = io.BytesIO()
    Image.new("RGB", (20, 20)).save(gif, "GIF")
    assert submit(client, *spot(), photo=gif.getvalue(), name="a.gif", ctype="image/gif").status_code == 415
    assert submit(client, *spot(), photo=os.urandom(11 * 1024 * 1024)).json()["error"]["code"] == "photo_too_large"
    # a real JPEG with a script appended is accepted, but only re-encoded pixels are stored
    rid_poly = submit(client, *spot(), photo=jpeg(exif=False) + b"<?php echo 1; ?>").json()["report"]["id"]
    path = sql("select storage_path from report_photos where report_id = %s", rid_poly)[0][0]
    assert b"<?php" not in (FILES / path).read_bytes()
    # invalid fields
    assert submit(client, -20.0, 56.0).json()["error"]["code"] == "outside_mauritius"
    assert submit(client, "nan", 57.5).status_code == 422
    assert submit(client, *spot(), cat="Other").status_code == 422          # needs a description of the incident
    assert submit(client, *spot(), cat="Volcano").status_code == 422
    assert submit(client, *spot(), observed_time="25:99").status_code == 422
    r = client.post("/api/reports", headers=citizen(), data={"category": "Fire", "location_name": "x", "latitude": "-20.2",
                                                             "longitude": "57.5", "observed_time": "08:00", "my_latitude": "-20.2", "my_longitude": "57.5"})
    assert (r.status_code, r.json()["error"]["code"]) == (422, "validation_error")   # photo missing
    # hostile text is stored literally, never executed
    r = submit(client, *spot(), location_name="x'); drop table reports;--", description="<script>alert(1)</script>")
    assert r.status_code == 201 and sql("select count(*) > 0 from reports")[0][0]
    assert sql("select description from reports where id = %s", r.json()["report"]["id"]) == [("<script>alert(1)</script>",)]


# ---------------------------------------------------------------- incident rules
def test_duplicate_within_500_m_asks_for_confirmation_instead_of_rejecting(client):
    auth = login(client)
    lat, lng = spot()
    first = submit(client, lat, lng, cat="Fire").json()["report"]["id"]
    set_status(client, auth, first, "approved")
    near = submit(client, lat + 0.0018, lng, cat="Fire")  # ~200 m north
    err = near.json()["error"]
    assert near.status_code == 409 and err["code"] == "possible_duplicate"
    assert err["details"]["existing"]["id"] == first and 150 < err["details"]["existing"]["distance_m"] < 250
    assert submit(client, lat + 0.0018, lng, cat="Fire", confirm_distinct="true").status_code == 201  # a distinct fire
    assert submit(client, lat, lng, cat="Accident").status_code == 201        # different type, same spot
    assert submit(client, lat + 0.009, lng, cat="Fire").status_code == 201    # ~1 km away


def test_retry_with_the_same_client_ref_does_not_create_a_second_report(client):
    ref, device, me = str(uuid.uuid4()), str(uuid.uuid4()), citizen()
    lat, lng = spot()
    a = submit(client, lat, lng, device=device, user=me, client_ref=ref)
    b = submit(client, lat, lng, device=device, user=me, client_ref=ref)
    assert (a.status_code, b.status_code) == (201, 200) and b.json()["already_received"] is True
    assert a.json()["report"]["id"] == b.json()["report"]["id"]
    assert sql("select count(*) from reports where client_ref = %s", ref) == [(1,)]
    assert submit(client, lat, lng, client_ref=ref).status_code == 409  # someone else's reference


def test_admin_edit_validates_corrects_coordinates_and_is_audited(client):
    auth = login(client)
    rid = submit(client, *spot()).json()["report"]["id"]
    bad = client.patch(f"/api/admin/reports/{rid}", json={"latitude": -21.5}, headers=auth)
    assert bad.json()["error"]["code"] == "outside_mauritius"
    lat, lng = spot()
    r = client.patch(f"/api/admin/reports/{rid}", headers=auth, json={"category": "Other", "custom_category": "Fallen power line",
                                                                       "latitude": lat, "longitude": lng, "location_name": "Curepipe market"})
    rep = r.json()["report"]
    assert r.json()["changed"] and (rep["label"], rep["town"], rep["latitude"]) == ("Fallen power line", "Curepipe", lat)
    changes = sql("select changes from report_audit where report_id = %s and action = 'edit'", rid)[0][0]
    assert {"category", "custom_category", "latitude", "location_name", "town"} <= changes.keys()
    assert "longitude" not in changes  # unchanged values are not logged
    assert client.patch(f"/api/admin/reports/{rid}", json={"latitude": lat}, headers=auth).json()["changed"] is False


def test_delete_removes_row_and_photo_but_keeps_the_audit_trail(client):
    auth = login(client)
    rid = submit(client, *spot()).json()["report"]["id"]
    path = sql("select storage_path from report_photos where report_id = %s", rid)[0][0]
    assert (FILES / path).exists()
    assert client.delete(f"/api/admin/reports/{rid}", headers=auth).status_code == 204
    assert not (FILES / path).exists()
    assert sql("select count(*) from reports where id = %s", rid) == [(0,)]
    assert sql("select count(*) from report_photos where report_id = %s", rid) == [(0,)]
    assert sql("select action from report_audit where report_id = %s and action = 'delete'", rid) == [("delete",)]
    assert client.get(f"/api/admin/reports/{rid}", headers=auth).status_code == 404


def test_heic_and_transparent_png_are_converted_to_jpeg(client):
    import pillow_heif
    heic = io.BytesIO()
    pillow_heif.from_pillow(Image.new("RGB", (400, 300), (10, 200, 10))).save(heic, quality=60)
    png = io.BytesIO()
    Image.new("RGBA", (300, 300), (255, 0, 0, 128)).save(png, "PNG")
    for data, name, ctype in [(heic.getvalue(), "IMG_0001.HEIC", "image/heic"), (png.getvalue(), "a.png", "image/png")]:
        r = submit(client, *spot(), photo=data, name=name, ctype=ctype)
        assert r.status_code == 201, r.text
        path = sql("select storage_path from report_photos where report_id = %s", r.json()["report"]["id"])[0][0]
        assert Image.open(FILES / path).format == "JPEG"


def test_public_window_is_48_hours_and_older_than_24_hours_is_flagged(client):
    auth = login(client)
    rid = submit(client, *spot(), cat="Falling debris").json()["report"]["id"]
    set_status(client, auth, rid, "approved")
    sql("update reports set approved_at = now() - interval '25 hours' where id = %s", rid)
    assert public(client)[rid]["older"] is True
    sql("update reports set approved_at = now() - interval '49 hours' where id = %s", rid)
    assert rid not in public(client)
    near = client.get("/api/reports", params={"near_lat": -20.16, "near_lng": 57.50, "radius_km": 5}).json()["reports"]
    assert all(abs(x["latitude"] + 20.16) < 0.1 for x in near)


def test_rate_limits_submissions_and_logins(client):
    me = citizen()
    codes = [submit(client, -20.0, 56.0, user=me).status_code for _ in range(7)]
    assert codes[:6] == [422] * 6 and codes[6] == 429       # 6 reports per 10 minutes per account
    r = submit(client, -20.0, 56.0, user=me)
    assert int(r.headers["retry-after"]) > 0
    codes = [client.post("/api/admin/login", json={"email": "x@y.z", "password": "no"}).status_code for _ in range(9)]
    assert codes[-1] == 429


def test_citizen_sees_their_own_report_statuses_only(client):
    me, other = citizen(), citizen()
    rid = submit(client, *spot(), user=me).json()["report"]["id"]
    mine = client.get("/api/reports/mine", headers=me).json()["reports"]
    assert [(m["id"], m["status"]) for m in mine] == [(rid, "pending")]
    assert client.get("/api/reports/mine", headers=other).json()["reports"] == []
    assert client.get("/api/reports/mine").json()["error"]["code"] == "device_id_required"   # neither signed in nor a device


def test_device_registration_and_push_targeting(client):
    device = str(uuid.uuid4())
    r = client.put("/api/devices", headers={"X-Device-Id": device}, json={"push_token": "tok-1", "platform": "android",
               "categories": ["Fire", "Flooding"], "only_nearby": True, "latitude": -20.16234, "longitude": 57.50187})
    assert r.status_code == 200 and r.json()["push_server_configured"] is False
    assert sql("select approx_lat::float, approx_lng::float from devices where push_token = 'tok-1'") == [(-20.162, 57.502)]  # about 1 km
    assert set(sql("select notify_categories from devices where push_token = 'tok-1'")[0][0]) == {"Fire", "Flooding"}
    devices = [
        {"push_token": "a", "notify_categories": None, "only_nearby": False},                    # no choice saved = every type
        {"push_token": "b", "notify_categories": ["Flooding"], "only_nearby": False},             # not interested in fires
        {"push_token": "c", "notify_categories": ["Fire"], "only_nearby": True, "approx_lat": -20.168, "approx_lng": 57.505},   # about 0.7 km away
        {"push_token": "d", "notify_categories": None, "only_nearby": True, "approx_lat": -20.50, "approx_lng": 57.50},   # too far
        {"push_token": "f", "notify_categories": ["Fire"], "only_nearby": True},                  # wants nearby but no position saved
        {"push_token": None, "notify_categories": None, "only_nearby": False},                    # no push token
    ]
    targets = select_targets(devices, {"category": "Fire", "latitude": -20.17, "longitude": 57.51})
    assert [d["push_token"] for d in targets] == ["a", "c"]
    assert client.delete("/api/devices", headers={"X-Device-Id": device}).status_code == 204


def test_cors_and_consistent_errors(client):
    ok = client.options("/api/reports", headers={"Origin": "http://localhost:5174", "Access-Control-Request-Method": "POST",
                                                  "Access-Control-Request-Headers": "x-device-id"})
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:5174"
    bad = client.options("/api/reports", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    assert "access-control-allow-origin" not in bad.headers
    assert client.get("/api/nope").json()["error"]["code"] == "not_found"
    assert client.get("/api/reports/not-a-uuid").json()["error"]["code"] == "validation_error"
    assert client.get("/api/health").json() == {"status": "ok", "database": "ok"}
    assert client.get("/").json()["status"] == "online"
