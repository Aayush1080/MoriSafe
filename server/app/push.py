"""Push notifications for newly approved reports, via Firebase Cloud Messaging (HTTP v1).

Inactive until FIREBASE_SERVICE_ACCOUNT is set (path to, or JSON of, a Firebase service account key).
Without it the mobile app still shows in-app notifications while it is running."""
from __future__ import annotations

import json
import os

import httpx

from .core import db, log, settings
from .rules import NEAR_KM, distance_km, label

NEARBY_MARGIN_KM = 1.6  # device locations are rounded to 0.01 degrees (~1.1 km)


def select_targets(devices: list[dict], report: dict) -> list[dict]:
    """Devices that asked for this incident type (no choice saved = every type), minus
    "only within 10 km" devices that are further away."""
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


def _credentials():
    from google.oauth2 import service_account  # imported lazily: only needed when push is configured
    raw = settings().firebase_credentials
    info = json.loads(raw) if raw.strip().startswith("{") else json.load(open(os.path.expanduser(raw)))
    creds = service_account.Credentials.from_service_account_info(info, scopes=["https://www.googleapis.com/auth/firebase.messaging"])
    return creds, info["project_id"]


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
        sent = 0
        with httpx.Client(timeout=10) as http:
            for d in targets:
                r = http.post(f"https://fcm.googleapis.com/v1/projects/{project}/messages:send",
                              headers={"Authorization": f"Bearer {creds.token}"},
                              json={"message": {"token": d["push_token"], "notification": {"title": title, "body": body},
                                                "data": {"report_id": report["id"]}, "android": {"priority": "high", "notification": {"channel_id": "alerts"}}}})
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
