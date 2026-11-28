"""Push notifications via Firebase Cloud Messaging (HTTP v1).

Two kinds:
  * notify_approved            - citizens: a newly approved report near them (channel "alerts").
  * notify_admins_new_report   - reviewers: a citizen just sent a new report that needs review (channel "review").

Inactive until FIREBASE_SERVICE_ACCOUNT is set (path to, or JSON of, a Firebase service account key).
Without it the citizen app still shows in-app notifications while it is running."""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta

import httpx

from .core import ROLE_PERMS, db, log, settings
from .rules import NEAR_KM, distance_km, label, now_utc, parse_ts

NEARBY_MARGIN_KM = 0.15  # device locations are rounded to 0.001 degrees (~110 m)
ALERT_CHANNEL = "alerts"   # citizen app
REVIEW_CHANNEL = "review"  # admin app


def select_targets(devices: list[dict], report: dict) -> list[dict]:
    """Devices that asked for this incident type (no choice saved = every type), minus
    "only within 1 km" devices that are further away."""
    out = []
    for d in devices:
        cats = d.get("notify_categories")
        if not d.get("push_token") or (cats is not None and report["category"] not in cats):
            continue
        if d.get("only_nearby"):
            if d.get("approx_lat") is None or d.get("approx_lng") is None:
                continue
            km = distance_km(float(d["approx_lat"]), float(d["approx_lng"]), float(report["latitude"]), float(report["longitude"]))
            if km > NEAR_KM + NEARBY_MARGIN_KM:
                continue
        out.append(d)
    return out


def select_admin_targets(devices: list[dict], reviewer_ids: set[str], fresh_after: datetime | None = None) -> list[dict]:
    """Admin phones to alert: the token belongs to someone who may review reports, and the phone has checked in
    recently. The admin app registers again every time it opens, so a phone not seen for longer than a sign-in
    lasts is no longer signed in and gets nothing."""
    out, seen = [], set()
    for d in devices:
        token = d.get("push_token")
        if not token or token in seen or d.get("admin_id") not in reviewer_ids:
            continue
        if fresh_after is not None:
            try:
                if parse_ts(d.get("updated_at")) < fresh_after:
                    continue
            except TypeError:
                pass  # no usable timestamp: keep the phone rather than silently dropping it
        seen.add(token)
        out.append(d)
    return out


def _credentials():
    from google.oauth2 import service_account  # imported lazily: only needed when push is configured
    raw = settings().firebase_credentials
    info = json.loads(raw) if raw.strip().startswith("{") else json.load(open(os.path.expanduser(raw)))
    creds = service_account.Credentials.from_service_account_info(info, scopes=["https://www.googleapis.com/auth/firebase.messaging"])
    return creds, info["project_id"]


def _send(http: httpx.Client, project: str, access_token: str, token: str, title: str, body: str, data: dict, channel: str) -> httpx.Response:
    return http.post(f"https://fcm.googleapis.com/v1/projects/{project}/messages:send",
                     headers={"Authorization": f"Bearer {access_token}"},
                     json={"message": {"token": token, "notification": {"title": title, "body": body}, "data": data,
                                       "android": {"priority": "high", "notification": {"channel_id": channel}}}})


def _token_is_dead(r: httpx.Response) -> bool:
    """FCM says this address no longer exists (app uninstalled, data cleared) or was never valid."""
    return r.status_code == 404 or "UNREGISTERED" in r.text or (r.status_code == 400 and "registration token" in r.text.lower())


def notify_approved(report: dict) -> int:
    """Runs as a background task after approval. Returns the number of messages accepted by FCM."""
    if not settings().firebase_credentials:
        log.info("push not configured; skipped notification for report %s", report["id"])
        return 0
    try:
        import google.auth.transport.requests
        creds, project = _credentials()
        creds.refresh(google.auth.transport.requests.Request())
        devices = (db().table("devices").select("device_hash,push_token,notify_categories,"
                   "only_nearby,approx_lat,approx_lng").not_.is_("push_token", "null").limit(10000).execute().data)
        targets = select_targets(devices, report)
        title = f"{label(report)} reported"
        body = report.get("location_name") or "Mauritius"
        # The app uses the position to word the one notification as "you are close to a reported incident" (within 100 m).
        data = {"report_id": str(report["id"]), "label": label(report)}
        if report.get("latitude") is not None and report.get("longitude") is not None:
            data.update(lat=str(report["latitude"]), lng=str(report["longitude"]))
        sent = 0
        with httpx.Client(timeout=10) as http:
            for d in targets:
                r = _send(http, project, creds.token, d["push_token"], title, body, data, ALERT_CHANNEL)
                if r.status_code == 200:
                    sent += 1
                elif r.status_code in (400, 404) and ("UNREGISTERED" in r.text or "INVALID_ARGUMENT" in r.text):
                    db().table("devices").update({"push_token": None}).eq("device_hash", d["device_hash"]).execute()
                else:
                    log.warning("FCM %s: %s", r.status_code, r.text[:200])
        log.info("push for report %s: %d/%d sent", report["id"], sent, len(targets))
        return sent
    except Exception:
        log.exception("push notification failed for report %s", report.get("id"))
        return 0


def _notify_reviewers(rid, title: str, body: str, kind: str) -> int:
    """Tells every signed-in reviewer's phone (channel "review"). Returns the number of messages accepted by FCM."""
    if not settings().firebase_credentials:
        log.info("push not configured; skipped reviewer alert for report %s", rid)
        return 0
    try:
        devices = db().table("admin_devices").select("push_token,admin_id,updated_at").limit(1000).execute().data
        if not devices:
            log.info("review alert for report %s: no admin phone is registered", rid)
            return 0
        admins = db().table("admins").select("user_id,role").limit(1000).execute().data
        reviewers = {a["user_id"] for a in admins if "review" in ROLE_PERMS.get(a.get("role") or "admin", {"read"})}
        cutoff = now_utc() - timedelta(hours=settings().remember_hours + 24)
        targets = select_admin_targets(devices, reviewers, cutoff)
        if not targets:
            log.info("review alert for report %s: no reviewer phone to alert (%d registered)", rid, len(devices))
            return 0
        import google.auth.transport.requests
        creds, project = _credentials()
        creds.refresh(google.auth.transport.requests.Request())
        sent = 0
        with httpx.Client(timeout=10) as http:
            for d in targets:
                r = _send(http, project, creds.token, d["push_token"], title, body, {"report_id": str(rid), "kind": kind}, REVIEW_CHANNEL)
                if r.status_code == 200:
                    sent += 1
                elif _token_is_dead(r):
                    db().table("admin_devices").delete().eq("push_token", d["push_token"]).execute()
                else:
                    log.warning("FCM %s: %s", r.status_code, r.text[:200])
        log.info("review alert for report %s: %d/%d sent", rid, sent, len(targets))
        return sent
    except Exception:
        log.exception("review alert failed for report %s", rid)
        return 0


def _where(report: dict) -> str:
    return f"{label(report)} - {report.get('location_name') or report.get('town') or 'Mauritius'}"


def notify_admins_new_report(report: dict) -> int:
    """Background task after a citizen submits a NEW incident: tells every signed-in reviewer's phone."""
    return _notify_reviewers(report.get("id"), "New report to review", _where(report), "review")


def notify_admins_report_gone(report: dict, gone: int) -> int:
    """Background task when enough people say a published incident is gone: it may be over, so a reviewer should look."""
    return _notify_reviewers(report.get("id"), "Report may be gone", f"{_where(report)}: {gone} people say it is gone. Please review it.", "gone")
