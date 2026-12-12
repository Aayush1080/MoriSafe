"""HTTP API. Browsing needs no account; sending a report needs a citizen account (NID sign-in);
/api/admin/* need an admin session token."""
from __future__ import annotations

import hmac
import re
import secrets
import uuid
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Header, Query, Request, Response, UploadFile
from pydantic import BaseModel, Field

from . import push
from .core import (RESET_MINUTES, RESET_TRIES, Admin, ApiError, User, burn_password_time, check_password, clean_email, client_ip,
                   current_admin, current_user, db, device_hash, email_ready, reset_code_hash, send_email, hash_password, issue_admin_token, issue_challenge, issue_user_token, limiter, load_admin, log,
                   nid_hash, nid_masked, optional_user, prune_audit, require, revoke, settings, supabase_password_login,
                   user_from_row, validate_nid, verify_human, verify_password, USER_COLS)
from .rules import (CATEGORIES, CURRENT_HOURS, DUPLICATE_KM, STATUSES, TOWNS, admin_item, clean_text, distance_km,
                    in_mauritius, label, match_town, now_utc, observed_at_from_hhmm, parse_ts, photo_paths, process_photo,
                    public_item, remove_photos, signed_urls, store_photo)
from .rules import FEEDBACK_KM, GONE_ALERT_AT, OLDER_HOURS, feedback_photo_paths  # noqa: E402
from .translate import LANGS, translate_many

router = APIRouter(prefix="/api")
PHOTO_COLS = "report_photos(id,storage_path,mime_type,size_bytes,width,height,created_at)"
ADMIN_COLS = f"*,{PHOTO_COLS},users(full_name,nid_masked,role)"
PUBLIC_URL_TTL, ADMIN_URL_TTL = 3600, 900
# What a reviewer confirms before publishing. The dashboard shows the same list (ConfirmActionModal.jsx).
CHECKLIST = ("photo", "location", "category", "content", "not_duplicate", "current")
LOCKOUT_AFTER, LOCKOUT_MIN = 5, 15
REPORT_RADIUS_KM = 0.5  # a report's location must be this close to the reporter's own position


def _public_rows(category: str | None = None, report_id: str | None = None):
    since = (now_utc() - timedelta(hours=CURRENT_HOURS)).isoformat()
    q = (db().table("reports").select(f"*,{PHOTO_COLS}").eq("status", "approved").gte("approved_at", since)
         .is_("duplicate_of", "null"))
    if category:
        q = q.eq("category", category)
    if report_id:
        q = q.eq("id", report_id)
    return q.order("approved_at", desc=True).limit(500).execute().data


def _validate_category(category: str, custom: str | None) -> tuple[str, str | None]:
    if category not in CATEGORIES:
        raise ApiError(422, "validation_error", "Choose an incident type.", [{"field": "category", "message": f"one of {', '.join(CATEGORIES)}"}])
    if category == "Other":
        return category, clean_text(custom, "Incident description", 60, required=True)
    return category, None


def _validate_point(lat, lng) -> None:
    if not in_mauritius(lat, lng):
        raise ApiError(422, "outside_mauritius", "The incident location must be in Mauritius.",
                       [{"field": "latitude/longitude", "message": "outside Mauritius"}])


def _translate_items(items: list[dict], lang: str | None) -> None:
    """Adds the description (and an "Other" incident name) in the reader's language. The original stays
    available as description_original."""
    if not lang or lang not in LANGS or not items:
        return
    texts = [i["description"] for i in items] + [i["custom_category"] for i in items if i.get("custom_category")]
    tr = translate_many(texts, lang)
    for i in items:
        d = i["description"]
        if d and tr.get(d, d) != d:
            i["description_original"], i["description"], i["translated"] = d, tr[d], True
        c = i.get("custom_category")
        if c and tr.get(c, c) != c:
            i["label"], i["translated"] = tr[c], True


# ================================================================ public
@router.get("/health")
def health():
    try:
        db().table("reports").select("id").limit(1).execute()
        return {"status": "ok", "database": "ok"}
    except Exception as exc:
        log.error("health check failed: %s", exc)
        raise ApiError(503, "database_unavailable", "The database is not reachable.")


@router.get("/reports")
def list_public(response: Response, category: str | None = None, town: str | None = None,
                source: Literal["citizen", "police"] | None = None, lang: str | None = None,
                near_lat: float | None = None, near_lng: float | None = None, radius_km: float = Query(10, gt=0, le=60)):
    """Approved reports published in the last 48 hours (one per incident: merged duplicates are hidden)."""
    if category and category not in CATEGORIES:
        raise ApiError(422, "validation_error", "Unknown incident type.")
    now = now_utc()
    rows = _public_rows(category)
    urls = signed_urls(photo_paths(rows), PUBLIC_URL_TTL)
    items = [public_item(r, now, urls) for r in rows]
    if town:
        items = [i for i in items if i["town"] == town]
    if source:
        items = [i for i in items if i["source"] == source]
    if near_lat is not None and near_lng is not None:
        _validate_point(near_lat, near_lng)
        items = [i for i in items if distance_km(near_lat, near_lng, i["latitude"], i["longitude"]) <= radius_km]
    _translate_items(items, lang)
    response.headers["Cache-Control"] = "no-store"
    return {"server_time": now.isoformat(), "rules": {"current_hours": CURRENT_HOURS, "older_hours": OLDER_HOURS},
            "reports": items}


@router.get("/reports/mine")
def my_reports(x_device_id: str | None = Header(default=None), user: User | None = Depends(optional_user)):
    """Status of the reports this account (or, signed out, this device) sent in the last 30 days."""
    h = device_hash(x_device_id)
    if not user and not h:
        raise ApiError(400, "device_id_required", "X-Device-Id header with a UUID is required.")
    since = (now_utc() - timedelta(days=30)).isoformat()
    q = db().table("reports").select("id,category,custom_category,location_name,status,created_at,duplicate_of")
    q = q.eq("user_id", user.id) if user else q.eq("reporter_hash", h)
    rows = q.gte("created_at", since).order("created_at", desc=True).limit(20).execute().data
    shown = {"pending": "pending", "approved": "approved", "rejected": "not published",
             "resolved": "resolved", "archived": "not published"}
    return {"reports": [{"id": r["id"], "label": label(r), "category": r["category"], "location_name": r["location_name"],
                         "status": shown[r["status"]], "merged": bool(r.get("duplicate_of")),
                         "created_at": r["created_at"]} for r in rows]}


@router.get("/reports/{report_id}")
def get_public(report_id: uuid.UUID, lang: str | None = None):
    now = now_utc()
    rows = _public_rows(report_id=str(report_id))
    if not rows:
        raise ApiError(404, "not_found", "This incident is not available.")
    item = public_item(rows[0], now, signed_urls(photo_paths(rows), PUBLIC_URL_TTL))
    _translate_items([item], lang)
    return {"report": item}


def _duplicate_candidates(category: str, custom: str | None, lat: float, lng: float) -> list[dict]:
    """Open incidents (pending or published) of the same type within 500 m, published first, nearest first."""
    now = now_utc()
    since = now - timedelta(hours=CURRENT_HOURS)
    rows = (db().table("reports").select("id,status,category,custom_category,location_name,latitude,longitude,created_at,approved_at")
            .in_("status", ["pending", "approved"]).is_("duplicate_of", "null").eq("category", category)
            .gte("created_at", (now - timedelta(days=7)).isoformat()).limit(500).execute().data)
    out = []
    for r in rows:
        fresh = parse_ts(r["approved_at"]) >= since if r["status"] == "approved" and r.get("approved_at") else parse_ts(r["created_at"]) >= since
        if not fresh:
            continue
        if category == "Other" and (r.get("custom_category") or "").strip().lower() != (custom or "").strip().lower():
            continue
        km = distance_km(lat, lng, float(r["latitude"]), float(r["longitude"]))
        if km <= DUPLICATE_KM:
            out.append({**r, "km": km})
    return sorted(out, key=lambda r: (r["status"] != "approved", r["km"]))


@router.post("/reports", status_code=201)
def submit_report(
    request: Request,
    response: Response,
    background: BackgroundTasks,
    category: str = Form(...),
    custom_category: str | None = Form(None),
    description: str | None = Form(None),
    location_name: str = Form(...),
    town: str | None = Form(None),
    latitude: float = Form(...),
    longitude: float = Form(...),
    observed_time: str = Form(...),
    client_ref: uuid.UUID | None = Form(None),
    confirm_distinct: bool = Form(False),
    merge_into: uuid.UUID | None = Form(None),
    my_latitude: float | None = Form(None),
    my_longitude: float | None = Form(None),
    photo: UploadFile = File(...),
    x_device_id: str | None = Header(default=None),
    x_human_proof: str | None = Header(default=None),
    user: User = Depends(current_user),
):
    """Saves a report as PENDING. It becomes public only after an administrator approves it. A report of an
    incident that is already open nearby is merged into it, so reviewers see one incident with every photo."""
    dev = device_hash(x_device_id)
    limiter.hit(f"submit:ip:{client_ip(request)}", 30, 3600)
    limiter.hit(f"submit:user:{user.id}", 6, 600)
    limiter.hit(f"submit:user-day:{user.id}", 30, 86400)

    category, custom = _validate_category(category, custom_category)
    _validate_point(latitude, longitude)
    # The incident must be within 500 m of where the reporter is when sending.
    if my_latitude is None or my_longitude is None or not in_mauritius(my_latitude, my_longitude):
        raise ApiError(422, "location_required", "Your current location in Mauritius is needed to send a report.",
                       [{"field": "my_latitude/my_longitude", "message": "required"}])
    if distance_km(my_latitude, my_longitude, latitude, longitude) > REPORT_RADIUS_KM:
        raise ApiError(422, "too_far", "The incident location must be within 500 m of where you are now.",
                       [{"field": "latitude/longitude", "message": "more than 500 m from your location"}])
    location = clean_text(location_name, "Location", 160, required=True)
    desc = clean_text(description, "Description", 500, multiline=True)
    observed_at = observed_at_from_hhmm(observed_time)
    town = town if town in TOWNS else match_town(location)

    if client_ref:  # the app resends the same client_ref when retrying after a network error
        existing = db().table("reports").select("id,status,created_at,category,custom_category,user_id,duplicate_of") \
            .eq("client_ref", str(client_ref)).limit(1).execute().data
        if existing and existing[0].get("user_id") == user.id:
            response.status_code = 200
            e = existing[0]
            return {"report": {"id": e["id"], "status": e["status"], "label": label(e), "created_at": e["created_at"],
                               "merged": bool(e.get("duplicate_of"))}, "already_received": True}
        if existing:
            raise ApiError(409, "client_ref_in_use", "This submission reference was already used.")

    verify_human(x_human_proof, "report")

    duplicate_of = None
    if not confirm_distinct:
        cands = _duplicate_candidates(category, custom, latitude, longitude)
        target = next((c for c in cands if merge_into and c["id"] == str(merge_into)), None)
        if target:
            duplicate_of = target["id"]
        elif cands and cands[0]["status"] == "approved" and not merge_into:
            c = cands[0]
            raise ApiError(409, "possible_duplicate",
                           f"{label(c)} was already reported {round(c['km'] * 1000)} m away at {c.get('location_name') or 'this location'}.",
                           {"existing": {"id": c["id"], "label": label(c), "location_name": c.get("location_name"),
                                         "distance_m": round(c["km"] * 1000)}})
        elif cands:
            duplicate_of = cands[0]["id"]  # same incident, still being reviewed: merge quietly

    limit = settings().max_upload_bytes
    data = photo.file.read(limit + 1)
    if len(data) > limit:
        raise ApiError(413, "photo_too_large", f"The photo is larger than {limit // (1024 * 1024)} MB.")
    processed = process_photo(data)

    path = store_photo(processed)
    row = {
        "title": f"{custom or category} - {location}"[:200], "category": category, "custom_category": custom,
        "description": desc or "", "latitude": latitude, "longitude": longitude, "location_name": location,
        "town": town, "observed_time": observed_time.strip(), "observed_at": observed_at.isoformat(),
        "status": "pending", "reporter_hash": dev, "user_id": user.id,
        "source": "police" if user.role == "police" else "citizen", "duplicate_of": duplicate_of,
        "client_ref": str(client_ref) if client_ref else None,
    }
    try:
        rep = db().table("reports").insert(row).execute().data[0]
    except Exception:
        remove_photos([path])
        raise
    try:
        db().table("report_photos").insert({"report_id": rep["id"], "storage_path": path, "mime_type": "image/jpeg",
                                            "size_bytes": len(processed.data), "width": processed.width,
                                            "height": processed.height, "sha256": processed.sha256}).execute()
    except Exception:
        db().table("reports").delete().eq("id", rep["id"]).execute()
        remove_photos([path])
        raise
    log.info("report %s submitted (pending%s)", rep["id"], f", merged into {duplicate_of}" if duplicate_of else "")
    if not duplicate_of:  # a new incident to review (a report merged into an open incident adds no new work)
        background.add_task(push.notify_admins_new_report, rep)
    return {"report": {"id": rep["id"], "status": "pending", "label": label(rep), "created_at": rep["created_at"],
                       "merged": bool(duplicate_of)}}


@router.post("/reports/{report_id}/feedback")
def report_feedback(report_id: uuid.UUID, request: Request, background: BackgroundTasks,
                    still_there: bool = Form(...), my_latitude: float = Form(...), my_longitude: float = Form(...),
                    photo: UploadFile | None = File(None),
                    x_device_id: str | None = Header(default=None), user: User | None = Depends(optional_user)):
    """"Is it still there?" answer from someone standing within about 100 m of a published incident, with an optional
    photo taken on the spot. One answer per person. When GONE_ALERT_AT people say it is gone, reviewers are alerted."""
    h = device_hash(x_device_id)
    voter = f"u:{user.id}" if user else f"d:{h}" if h else None
    if not voter:
        raise ApiError(400, "device_id_required", "X-Device-Id header with a UUID is required.")
    limiter.hit(f"feedback:{voter}", 30, 3600)
    limiter.hit(f"feedback:ip:{client_ip(request)}", 120, 3600)
    rows = _public_rows(report_id=str(report_id))
    if not rows:
        raise ApiError(404, "not_found", "This incident is no longer published.")
    rep = rows[0]
    if not in_mauritius(my_latitude, my_longitude) or distance_km(my_latitude, my_longitude, float(rep["latitude"]), float(rep["longitude"])) > FEEDBACK_KM:
        raise ApiError(403, "feedback_too_far", "You need to be within 100 m of the incident to answer.")
    path = None
    if photo is not None and photo.filename:
        limit = settings().max_upload_bytes
        data = photo.file.read(limit + 1)
        if len(data) > limit:
            raise ApiError(413, "photo_too_large", f"The photo is larger than {limit // (1024 * 1024)} MB.")
        path = store_photo(process_photo(data))
    row = {"report_id": str(report_id), "voter": voter, "still_there": still_there, "created_at": now_utc().isoformat()}
    if path:
        row["photo_path"] = path
    try:
        prev = db().table("report_feedback").select("photo_path").eq("report_id", str(report_id)).eq("voter", voter).limit(1).execute().data
    except Exception:
        prev = []
    try:
        db().table("report_feedback").upsert(row, on_conflict="report_id,voter").execute()
    except Exception:
        if path:
            remove_photos([path])
        raise
    if path and prev and prev[0].get("photo_path"):
        remove_photos([prev[0]["photo_path"]])  # this person's earlier photo is replaced
    if not still_there:
        gone = len(db().table("report_feedback").select("voter").eq("report_id", str(report_id)).eq("still_there", False).execute().data)
        if gone == GONE_ALERT_AT:
            background.add_task(push.notify_admins_report_gone, rep, gone)
    return {"recorded": True}


# ================================================================ citizen accounts
@router.get("/auth/challenge")
def human_challenge(request: Request, purpose: Literal["register", "report", "login", "reset"]):
    limiter.hit(f"challenge:ip:{client_ip(request)}", 120, 600)
    return issue_challenge(purpose)


class RegisterIn(BaseModel):
    nid: str = Field(..., max_length=32)
    full_name: str = Field(..., max_length=120)
    phone: str | None = Field(None, max_length=32)
    email: str = Field(..., max_length=254)   # needed to reset a forgotten password
    password: str = Field(..., max_length=200)


@router.post("/auth/register", status_code=201)
def register(body: RegisterIn, request: Request, x_human_proof: str | None = Header(default=None)):
    limiter.hit(f"register:ip:{client_ip(request)}", 10, 3600)
    nid = validate_nid(body.nid)
    name = clean_text(body.full_name, "Full name", 80, required=True)
    if len(name) < 2 or not any(ch.isalpha() for ch in name):
        raise ApiError(422, "validation_error", "Enter your full name.", [{"field": "full_name", "message": "required"}])
    phone = None
    if body.phone and body.phone.strip():
        digits = "".join(ch for ch in body.phone if ch.isdigit())
        digits = digits[3:] if digits.startswith("230") and len(digits) > 8 else digits
        if not 7 <= len(digits) <= 8:
            raise ApiError(422, "validation_error", "Enter a 7 or 8 digit Mauritius phone number.", [{"field": "phone", "message": "format"}])
        phone = "+230 " + digits
    email = clean_email(body.email)
    check_password(body.password, nid)
    verify_human(x_human_proof, "register")
    h = nid_hash(nid)
    taken = ApiError(409, "nid_registered", "An account with this NID already exists. Sign in instead.")
    email_taken = ApiError(409, "email_taken", "This email address is already used by another account.")
    if db().table("users").select("id").eq("nid_hash", h).limit(1).execute().data:
        raise taken
    if db().table("users").select("id").eq("email", email).limit(1).execute().data:
        raise email_taken
    try:
        row = db().table("users").insert({"nid_hash": h, "nid_masked": nid_masked(nid), "full_name": name, "phone": phone, "email": email,
                                          "password_hash": hash_password(body.password),
                                          "last_login_at": now_utc().isoformat()}).execute().data[0]
    except Exception as exc:
        if "duplicate" in str(exc).lower() or "23505" in str(exc):
            raise email_taken if "email" in str(exc).lower() else taken
        raise
    log.info("citizen account %s created", row["id"])
    return issue_user_token(user_from_row(row))


class LoginNidIn(BaseModel):
    nid: str = Field(..., max_length=32)
    password: str = Field(..., min_length=1, max_length=200)


@router.post("/auth/login")
def citizen_login(body: LoginNidIn, request: Request, x_human_proof: str | None = Header(default=None)):
    limiter.hit(f"ulogin:ip:{client_ip(request)}", 30, 900)
    nid = validate_nid(body.nid)
    h = nid_hash(nid)
    limiter.hit(f"ulogin:nid:{h}", 10, 900)
    verify_human(x_human_proof, "login")
    wrong = ApiError(401, "invalid_credentials", "NID number or password is incorrect.")
    rows = db().table("users").select(f"{USER_COLS},password_hash,failed_logins,locked_until").eq("nid_hash", h).limit(1).execute().data
    if not rows:
        burn_password_time(body.password)
        raise wrong
    u = rows[0]
    now = now_utc()
    if u.get("locked_until") and parse_ts(u["locked_until"]) > now:
        mins = max(1, round((parse_ts(u["locked_until"]) - now).total_seconds() / 60))
        raise ApiError(429, "account_locked", f"Too many wrong passwords. Try again in {mins} minute{'s' if mins > 1 else ''}.")
    if not verify_password(body.password, u["password_hash"]):
        fails = (u.get("failed_logins") or 0) + 1
        patch = {"failed_logins": fails}
        if fails >= LOCKOUT_AFTER:
            patch = {"failed_logins": 0, "locked_until": (now + timedelta(minutes=LOCKOUT_MIN)).isoformat()}
        db().table("users").update(patch).eq("id", u["id"]).execute()
        raise wrong
    if u.get("disabled"):
        raise ApiError(403, "account_disabled", "This account has been disabled. Contact MoriSafe support.")
    db().table("users").update({"failed_logins": 0, "locked_until": None, "last_login_at": now.isoformat()}).eq("id", u["id"]).execute()
    return issue_user_token(user_from_row(u))


@router.get("/auth/me")
def citizen_me(user: User = Depends(current_user)):
    return {"user": user.public()}


class ForgotIn(BaseModel):
    email: str = Field(..., max_length=254)


@router.post("/auth/forgot")
def forgot_password(body: ForgotIn, request: Request, background: BackgroundTasks, x_human_proof: str | None = Header(default=None)):
    """Sends a 6-digit code to the e-mail an account was created with. The reply is the same whether or not the
    address belongs to an account, so this cannot be used to find out who is registered."""
    limiter.hit(f"forgot:ip:{client_ip(request)}", 10, 3600)
    email = clean_email(body.email)
    limiter.hit(f"forgot:email:{email}", 3, 3600)
    verify_human(x_human_proof, "reset")
    if not email_ready():
        raise ApiError(503, "email_not_set_up", "Resetting a password by email is not available yet. Contact MoriSafe support.")
    rows = db().table("users").select("id,full_name,disabled,reset_expires_at").eq("email", email).limit(1).execute().data
    if rows and not rows[0].get("disabled"):
        u, now = rows[0], now_utc()
        fresh = u.get("reset_expires_at") and parse_ts(u["reset_expires_at"]) - now > timedelta(minutes=RESET_MINUTES - 1)
        if not fresh:  # a code was sent less than a minute ago: do not send another
            code = f"{secrets.randbelow(10 ** 6):06d}"
            db().table("users").update({"reset_code_hash": reset_code_hash(u["id"], code),
                                        "reset_expires_at": (now + timedelta(minutes=RESET_MINUTES)).isoformat(),
                                        "reset_attempts": 0}).eq("id", u["id"]).execute()
            background.add_task(send_email, email, "Your MoriSafe password reset code",
                                f"Hello {u['full_name'].split()[0]},\n\nYour MoriSafe password reset code is {code}\n\n"
                                f"It works for {RESET_MINUTES} minutes. If you did not ask for it, ignore this email: "
                                "your password has not changed.\n\nMoriSafe")
    return {"sent": True, "minutes": RESET_MINUTES}


class ResetIn(BaseModel):
    email: str = Field(..., max_length=254)
    code: str = Field(..., max_length=16)
    new_password: str = Field(..., max_length=200)


@router.post("/auth/reset")
def reset_password(body: ResetIn, request: Request, background: BackgroundTasks):
    limiter.hit(f"reset:ip:{client_ip(request)}", 30, 3600)
    email = clean_email(body.email)
    limiter.hit(f"reset:email:{email}", 15, 3600)
    code = re.sub(r"\D", "", body.code)
    wrong = ApiError(400, "invalid_code", "That code is wrong or has expired. Ask for a new one.")
    rows = db().table("users").select("id,full_name,disabled,reset_code_hash,reset_expires_at,reset_attempts").eq("email", email).limit(1).execute().data
    if not rows:
        burn_password_time(body.new_password)
        raise wrong
    u, now = rows[0], now_utc()
    if (u.get("disabled") or not u.get("reset_code_hash") or not u.get("reset_expires_at")
            or parse_ts(u["reset_expires_at"]) < now or (u.get("reset_attempts") or 0) >= RESET_TRIES):
        raise wrong
    if len(code) != 6 or not hmac.compare_digest(reset_code_hash(u["id"], code), u["reset_code_hash"]):
        tries = (u.get("reset_attempts") or 0) + 1
        db().table("users").update({"reset_attempts": tries, **({"reset_code_hash": None, "reset_expires_at": None} if tries >= RESET_TRIES else {})}).eq("id", u["id"]).execute()
        raise wrong
    check_password(body.new_password)  # a weak password keeps the code usable so they can try another
    db().table("users").update({"password_hash": hash_password(body.new_password), "reset_code_hash": None, "reset_expires_at": None,
                                "reset_attempts": 0, "failed_logins": 0, "locked_until": None}).eq("id", u["id"]).execute()
    log.info("citizen account %s password reset", u["id"])
    background.add_task(send_email, email, "Your MoriSafe password was changed",
                        f"Hello {u['full_name'].split()[0]},\n\nThe password of your MoriSafe account was just changed. "
                        "If this was not you, reset it again now and contact MoriSafe support.\n\nMoriSafe")
    return {"reset": True}


class EmailIn(BaseModel):
    email: str = Field(..., max_length=254)
    password: str = Field(..., min_length=1, max_length=200)


@router.put("/auth/me/email")
def set_recovery_email(body: EmailIn, request: Request, user: User = Depends(current_user)):
    """Accounts made before e-mail was required add theirs here (and anyone can change it). Needs the password."""
    limiter.hit(f"setemail:{user.id}", 10, 3600)
    email = clean_email(body.email)
    rows = db().table("users").select("password_hash").eq("id", user.id).limit(1).execute().data
    if not rows or not verify_password(body.password, rows[0]["password_hash"]):
        raise ApiError(401, "invalid_credentials", "Your password is incorrect.")
    taken = ApiError(409, "email_taken", "This email address is already used by another account.")
    other = db().table("users").select("id").eq("email", email).limit(1).execute().data
    if other and other[0]["id"] != user.id:
        raise taken
    try:
        row = db().table("users").update({"email": email, "reset_code_hash": None, "reset_expires_at": None, "reset_attempts": 0}).eq("id", user.id).execute().data[0]
    except Exception as exc:
        if "duplicate" in str(exc).lower() or "23505" in str(exc):
            raise taken
        raise
    return {"user": user_from_row(row).public()}


# ================================================================ devices (notification preferences)
class DeviceIn(BaseModel):
    push_token: str | None = Field(None, max_length=4096)
    platform: Literal["android", "ios", "web"] | None = None
    categories: list[str] | None = Field(None, max_length=10)
    only_nearby: bool = False
    latitude: float | None = None
    longitude: float | None = None
    language: str | None = Field(None, max_length=32)


@router.put("/devices")
def register_device(body: DeviceIn, request: Request, x_device_id: str | None = Header(default=None)):
    h = device_hash(x_device_id)
    if not h:
        raise ApiError(400, "device_id_required", "X-Device-Id header with a UUID is required.")
    limiter.hit(f"device:{h}", 30, 3600)
    limiter.hit(f"device:ip:{client_ip(request)}", 120, 3600)
    cats = None if body.categories is None else [c for c in CATEGORIES if c in body.categories]
    near = body.only_nearby and in_mauritius(body.latitude, body.longitude)
    row = {"device_hash": h, "push_token": body.push_token, "platform": body.platform, "notify_categories": cats,
           "only_nearby": body.only_nearby, "approx_lat": round(body.latitude, 3) if near else None,
           "approx_lng": round(body.longitude, 3) if near else None, "language": body.language,
           "updated_at": now_utc().isoformat()}
    if body.push_token:  # a token moves with the phone: drop it from any older registration
        db().table("devices").update({"push_token": None}).eq("push_token", body.push_token).neq("device_hash", h).execute()
    db().table("devices").upsert(row, on_conflict="device_hash").execute()
    return {"registered": True, "push": bool(body.push_token), "push_server_configured": bool(settings().firebase_credentials)}


@router.delete("/devices", status_code=204)
def forget_device(x_device_id: str | None = Header(default=None)):
    h = device_hash(x_device_id)
    if not h:
        raise ApiError(400, "device_id_required", "X-Device-Id header with a UUID is required.")
    db().table("devices").delete().eq("device_hash", h).execute()
    return Response(status_code=204)


# ================================================================ admin
class LoginIn(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)
    password: str = Field(..., min_length=1, max_length=200)
    remember: bool = False  # the Android admin app sets this: a long session so reviewers sign in once


@router.post("/admin/login")
def admin_login(body: LoginIn, request: Request):
    email = body.email.strip().lower()
    limiter.hit(f"login:ip:{client_ip(request)}", 30, 900)
    limiter.hit(f"login:email:{email}", 8, 900)
    user_id = supabase_password_login(email, body.password)
    if not user_id:
        raise ApiError(401, "invalid_credentials", "Email or password is incorrect.")
    admin = load_admin(user_id)
    if admin is None:
        log.warning("login by non-admin account %s", user_id)
        raise ApiError(403, "not_admin", "This account is not an administrator.")
    _audit(admin, None, "login")
    return issue_admin_token(admin, remember=body.remember)


@router.post("/admin/logout", status_code=204)
def admin_logout(authorization: str | None = Header(default=None)):
    revoke(authorization)
    return Response(status_code=204)


@router.get("/admin/me")
def admin_me(admin: Admin = Depends(current_admin)):
    return {"admin": admin.public()}


class PasswordChangeIn(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=200)
    new_password: str = Field(..., max_length=200)


@router.post("/admin/password")
def admin_change_password(body: PasswordChangeIn, admin: Admin = Depends(current_admin)):
    """Any administrator can change their own dashboard password (it lives in Supabase Auth)."""
    limiter.hit(f"adminpw:{admin.id}", 6, 900)
    email = (admin.email or "").strip().lower()
    if not email:  # the admins row has no e-mail saved: ask Supabase Auth
        r = _gotrue("GET", f"/admin/users/{admin.id}")
        email = ((r.json() if r.status_code == 200 else {}).get("email") or "").strip().lower()
    if not email or supabase_password_login(email, body.current_password) != admin.id:
        # not 401: the dashboard treats a 401 as "session ended" and would sign the administrator out
        raise ApiError(400, "wrong_password", "Your current password is incorrect.")
    pw = body.new_password
    def weak(msg):
        raise ApiError(422, "weak_password", msg, [{"field": "new_password", "message": "weak"}])
    if len(pw) < 10:
        weak("Use at least 10 characters.")
    if len(pw) > 128:
        weak("Use 128 characters or fewer.")
    if not re.search(r"[A-Za-z]", pw) or not re.search(r"\d", pw):
        weak("Use at least one letter and one number.")
    if pw == body.current_password:
        weak("Choose a password that is different from your current one.")
    r = _gotrue("PUT", f"/admin/users/{admin.id}", json={"password": pw})
    if r.status_code not in (200, 201):
        log.warning("admin password change refused by Supabase %s: %s", r.status_code, r.text[:200])
        raise ApiError(422, "auth_update_failed", "Supabase did not accept this password. Try a longer one with letters and numbers.")
    _audit(admin, None, "password_change")
    return {"changed": True}


class AdminDeviceIn(BaseModel):
    push_token: str = Field(..., min_length=20, max_length=4096)
    platform: Literal["android", "ios", "web"] | None = None


@router.put("/admin/devices", status_code=204)
def admin_register_device(body: AdminDeviceIn, admin: Admin = Depends(current_admin)):
    """The admin app registers its push address so it is told when a new report needs review. A token that moves
    to another administrator (shared phone) is reassigned, never duplicated."""
    limiter.hit(f"admin-device:{admin.id}", 60, 3600)
    db().table("admin_devices").upsert({"push_token": body.push_token, "admin_id": admin.id, "platform": body.platform,
                                        "updated_at": now_utc().isoformat()}, on_conflict="push_token").execute()
    return Response(status_code=204)


@router.delete("/admin/devices", status_code=204)
def admin_forget_device(body: AdminDeviceIn, admin: Admin = Depends(current_admin)):
    """Called on sign-out: stops alerts going to this phone. Only removes a token that belongs to the caller."""
    db().table("admin_devices").delete().eq("push_token", body.push_token).eq("admin_id", admin.id).execute()
    return Response(status_code=204)


def _audit(admin: Admin, report_id, action: str, old_status=None, new_status=None, changes=None) -> None:
    try:
        db().table("report_audit").insert({"report_id": str(report_id) if report_id else None, "admin_id": admin.id,
                                           "admin_email": admin.email, "action": action, "old_status": old_status,
                                           "new_status": new_status, "changes": changes}).execute()
    except Exception as exc:  # the action itself already succeeded; never fail it over the log
        log.error("audit write failed (%s %s): %s", action, report_id, exc)
        return
    prune_audit()  # only the newest AUDIT_KEEP entries are kept


def _get_row(report_id) -> dict:
    rows = db().table("reports").select(ADMIN_COLS).eq("id", str(report_id)).limit(1).execute().data
    if not rows:
        raise ApiError(404, "not_found", "Report not found. It may have been deleted.")
    return rows[0]


def _children(report_id) -> list[dict]:
    return db().table("reports").select(ADMIN_COLS).eq("duplicate_of", str(report_id)).order("created_at").execute().data


def _feedback(ids: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if not ids:
        return out
    for i in range(0, len(ids), 150):
        for f in db().table("report_feedback").select("report_id,still_there").in_("report_id", ids[i:i + 150]).execute().data:
            c = out.setdefault(f["report_id"], {"still_there": 0, "gone": 0})
            c["still_there" if f["still_there"] else "gone"] += 1
    return out


def _group_items(rows: list[dict], urls: dict[str, str]) -> list[dict]:
    """One item per incident: merged duplicates are nested under the report they were merged into."""
    ids = {r["id"] for r in rows}
    kids: dict[str, list[dict]] = {}
    tops = []
    for r in rows:
        if r.get("duplicate_of") and r["duplicate_of"] in ids:
            kids.setdefault(r["duplicate_of"], []).append(r)
        else:
            tops.append(r)
    fb = _feedback([r["id"] for r in tops if r["status"] == "approved"])
    items = []
    for r in tops:
        item = admin_item(r, urls)
        dups = sorted(kids.get(r["id"], []), key=lambda x: x["created_at"])
        item["duplicates"] = [admin_item(d, urls) for d in dups]
        item["pending_duplicates"] = sum(1 for d in dups if d["status"] == "pending")
        item["feedback"] = fb.get(r["id"], {"still_there": 0, "gone": 0})
        items.append(item)
    return items


@router.get("/admin/reports")
def admin_list(status: str | None = None, admin: Admin = Depends(require("read"))):
    if status and status not in STATUSES:
        raise ApiError(422, "validation_error", "Unknown status.")
    q = db().table("reports").select(ADMIN_COLS)
    rows = q.order("created_at", desc=True).limit(2000).execute().data
    urls = signed_urls(photo_paths(rows), ADMIN_URL_TTL)
    items = _group_items(rows, urls)
    if status:
        items = [i for i in items if i["status"] == status or (status == "pending" and i["pending_duplicates"])]
    stats = {s: sum(1 for i in items if i["status"] == s) for s in STATUSES}
    return {"server_time": now_utc().isoformat(), "reports": items, "stats": {"total": len(items), **stats},
            "checklist": list(CHECKLIST)}


def _detail(report_id) -> dict:
    row = _get_row(report_id)
    rows = [row] + _children(report_id)
    item = _group_items(rows, signed_urls(photo_paths(rows), ADMIN_URL_TTL))[0]
    # photos people took when answering "is it still there?" (only the reviewer sees them)
    item["confirmation_photos"] = list(signed_urls(feedback_photo_paths([r["id"] for r in rows]), ADMIN_URL_TTL).values())
    return item


@router.get("/admin/reports/{report_id}")
def admin_get(report_id: uuid.UUID, admin: Admin = Depends(require("read"))):
    item = _detail(report_id)
    ids = [item["id"]] + [d["id"] for d in item["duplicates"]]
    audit = (db().table("report_audit").select("id,report_id,action,admin_email,old_status,new_status,changes,created_at")
             .in_("report_id", ids).order("created_at", desc=True).limit(100).execute().data)
    return {"report": item, "audit": audit}


class EditIn(BaseModel):
    category: str | None = None
    custom_category: str | None = None
    description: str | None = None
    location_name: str | None = None
    town: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    observed_time: str | None = None


@router.patch("/admin/reports/{report_id}")
def admin_edit(report_id: uuid.UUID, body: EditIn, admin: Admin = Depends(require("edit"))):
    row = _get_row(report_id)
    fields = body.model_dump(exclude_unset=True)
    patch: dict = {}
    if "category" in fields or "custom_category" in fields:
        cat = fields.get("category") or row["category"]
        cat, custom = _validate_category(cat, fields.get("custom_category", row.get("custom_category")))
        patch.update(category=cat, custom_category=custom)
    if "description" in fields:
        patch["description"] = clean_text(fields["description"], "Description", 500, multiline=True) or ""
    if "location_name" in fields:
        patch["location_name"] = clean_text(fields["location_name"], "Location", 160, required=True)
    if "latitude" in fields or "longitude" in fields:
        lat, lng = fields.get("latitude", row["latitude"]), fields.get("longitude", row["longitude"])
        _validate_point(lat, lng)
        patch.update(latitude=float(lat), longitude=float(lng))
    if "town" in fields:
        patch["town"] = fields["town"] if fields["town"] in TOWNS else "Other"
    elif "location_name" in patch:
        patch["town"] = match_town(patch["location_name"])
    if fields.get("observed_time"):
        patch["observed_at"] = observed_at_from_hhmm(fields["observed_time"], parse_ts(row["created_at"])).isoformat()
        patch["observed_time"] = fields["observed_time"].strip()
    changes = {k: {"from": row.get(k), "to": v} for k, v in patch.items()
               if str(row.get(k)) != str(v) and k != "observed_at"}
    if not changes:
        return {"report": _detail(report_id), "changed": False}
    merged = {**row, **patch}
    patch["title"] = f"{label(merged)} - {merged.get('location_name') or 'Mauritius'}"[:200]
    db().table("reports").update(patch).eq("id", str(report_id)).execute()
    _audit(admin, report_id, "edit", row["status"], row["status"], changes)
    return {"report": _detail(report_id), "changed": True}


class StatusIn(BaseModel):
    status: Literal["pending", "approved", "rejected", "resolved", "archived"]
    reason: str | None = Field(None, max_length=300)
    checklist: dict[str, bool] | None = None


def _remove_group(admin: Admin, row: dict, action: str) -> int:
    """Deletes an incident with every report merged into it: photo objects first (no orphans), then the rows.
    The audit entry stays."""
    kids = _children(row["id"])
    remove_photos(photo_paths([row] + kids) + feedback_photo_paths([row["id"]] + [k["id"] for k in kids]), strict=True)
    if kids:
        db().table("reports").delete().in_("id", [k["id"] for k in kids]).execute()
    db().table("reports").delete().eq("id", row["id"]).execute()
    _audit(admin, row["id"], action, row["status"], None,
           {"label": label(row), "location_name": row.get("location_name"), "created_at": row["created_at"],
            "merged_reports": len(kids)})
    return 1 + len(kids)


@router.patch("/admin/reports/{report_id}/status")
def admin_status(report_id: uuid.UUID, body: StatusIn, background: BackgroundTasks, admin: Admin = Depends(require("review"))):
    row = _get_row(report_id)
    if row.get("duplicate_of"):
        raise ApiError(409, "is_duplicate", "This report is merged into another incident. Review that incident, or unmerge this report first.")
    if body.status == "resolved":  # the incident is over: remove it (and its merged reports) completely
        n = _remove_group(admin, row, "resolve")
        return {"report": None, "deleted": True, "removed": n}
    if row["status"] == body.status:
        raise ApiError(409, "unchanged", f"This report is already {body.status}.")
    now = now_utc().isoformat()
    patch = {"status": body.status, "reviewed_by": admin.id, "reviewed_at": now}
    changes = None
    if body.status == "rejected":
        patch["rejection_reason"] = clean_text(body.reason, "Rejection reason", 300, required=True)
        changes = {"reason": patch["rejection_reason"]}
    if body.status == "approved":
        missing = [k for k in CHECKLIST if not (body.checklist or {}).get(k)]
        if missing:
            raise ApiError(422, "checklist_incomplete", "Complete the review checklist before approving.", {"missing": missing})
        _validate_point(row["latitude"], row["longitude"])
        patch.update(approved_at=now, rejection_reason=None)  # publication starts the 48-hour window
        changes = {"checklist": "complete"}
    db().table("reports").update(patch).eq("id", str(report_id)).eq("status", row["status"]).execute()
    fresh = _get_row(report_id)
    if fresh["status"] != body.status:
        raise ApiError(409, "conflict", "Another administrator changed this report at the same time. Reload and try again.")
    db().table("reports").update(patch).eq("duplicate_of", str(report_id)).execute()  # merged reports follow
    _audit(admin, report_id, "status", row["status"], body.status, changes)
    if body.status == "approved":
        background.add_task(push.notify_approved, fresh)
    return {"report": _detail(report_id)}


@router.delete("/admin/reports/{report_id}", status_code=204)
def admin_delete(report_id: uuid.UUID, admin: Admin = Depends(require("delete"))):
    """Permanent: removes the incident, every report merged into it and their photos. The audit entry stays."""
    _remove_group(admin, _get_row(report_id), "delete")
    return Response(status_code=204)


class MergeIn(BaseModel):
    into: uuid.UUID


@router.post("/admin/reports/{report_id}/merge")
def admin_merge(report_id: uuid.UUID, body: MergeIn, admin: Admin = Depends(require("edit"))):
    """Marks a report (and anything merged into it) as a duplicate of another incident."""
    if report_id == body.into:
        raise ApiError(422, "validation_error", "A report cannot be merged into itself.")
    row, target = _get_row(report_id), _get_row(body.into)
    if target.get("duplicate_of"):
        target = _get_row(target["duplicate_of"])
    if target["id"] == row["id"]:
        raise ApiError(422, "validation_error", "These reports are already in the same incident.")
    db().table("reports").update({"duplicate_of": target["id"]}).eq("duplicate_of", row["id"]).execute()
    db().table("reports").update({"duplicate_of": target["id"]}).eq("id", row["id"]).execute()
    _audit(admin, row["id"], "merge", row["status"], row["status"], {"into": target["id"]})
    return {"report": _detail(target["id"])}


@router.post("/admin/reports/{report_id}/unmerge")
def admin_unmerge(report_id: uuid.UUID, admin: Admin = Depends(require("edit"))):
    """Splits a merged report back out as its own incident, waiting for review."""
    row = _get_row(report_id)
    if not row.get("duplicate_of"):
        raise ApiError(409, "not_merged", "This report is not merged into another incident.")
    db().table("reports").update({"duplicate_of": None, "status": "pending", "approved_at": None}).eq("id", row["id"]).execute()
    _audit(admin, row["id"], "unmerge", row["status"], "pending", {"from": row["duplicate_of"]})
    return {"report": _detail(row["id"])}


# ================================================================ admin: administrators (Settings page)
ADMIN_ROLES = ("viewer", "moderator", "admin")


def _gotrue(method: str, path: str, **kw):
    """Supabase Auth admin API with the service key (never changes the shared client's session)."""
    import httpx
    s = settings()
    try:
        return httpx.request(method, f"{s.supabase_url}/auth/v1{path}", timeout=15,
                             headers={"apikey": s.service_key, "Authorization": f"Bearer {s.service_key}"}, **kw)
    except httpx.HTTPError as exc:
        log.error("supabase auth admin unreachable: %s", exc)
        raise ApiError(502, "auth_unavailable", "The sign-in service is unavailable. Try again shortly.")


def _auth_users() -> dict[str, dict]:
    r = _gotrue("GET", "/admin/users", params={"page": 1, "per_page": 1000})
    if r.status_code != 200:
        return {}
    return {u["id"]: u for u in r.json().get("users", [])}


@router.get("/admin/admins")
def admin_admins(admin: Admin = Depends(require("read"))):
    rows = db().table("admins").select("user_id,email,full_name,role,created_at").order("created_at").execute().data
    auth = _auth_users()
    return {"admins": [{**r, "role": "admin" if r.get("role") in (None, "superadmin") else r["role"], "email": r.get("email") or auth.get(r["user_id"], {}).get("email"),
                        "last_sign_in_at": auth.get(r["user_id"], {}).get("last_sign_in_at"), "you": r["user_id"] == admin.id}
                       for r in rows],
            "roles": {"viewer": "Read only", "moderator": "Review and edit, cannot delete", "admin": "Everything, including accounts"}}


class AdminCreateIn(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)
    full_name: str | None = Field(None, max_length=80)
    password: str | None = Field(None, max_length=200)
    role: Literal["viewer", "moderator", "admin"] = "moderator"


@router.post("/admin/admins", status_code=201)
def admin_add(body: AdminCreateIn, admin: Admin = Depends(require("users"))):
    """Gives someone dashboard access. A new email gets a Supabase sign-in with the password given here;
    an existing Supabase user keeps their current password."""
    import re as _re
    email = body.email.strip().lower()
    if not _re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise ApiError(422, "validation_error", "Enter a valid email address.", [{"field": "email", "message": "format"}])
    name = clean_text(body.full_name, "Full name", 80) if body.full_name else None
    existing = next((u for u in _auth_users().values() if (u.get("email") or "").lower() == email), None)
    if existing:
        uid = existing["id"]
    else:
        pw = body.password or ""
        if len(pw) < 10 or not _re.search(r"[A-Za-z]", pw) or not _re.search(r"\d", pw):
            raise ApiError(422, "weak_password", "Give the new administrator a password of at least 10 characters with letters and a number.",
                           [{"field": "password", "message": "weak"}])
        r = _gotrue("POST", "/admin/users", json={"email": email, "password": pw, "email_confirm": True,
                                                 "user_metadata": {"full_name": name} if name else {}})
        if r.status_code not in (200, 201):
            log.warning("create auth user failed %s: %s", r.status_code, r.text[:200])
            raise ApiError(422, "auth_create_failed", "Supabase could not create this sign-in. Check the email and password.")
        uid = r.json()["id"]
    if db().table("admins").select("user_id").eq("user_id", uid).limit(1).execute().data:
        raise ApiError(409, "already_admin", "This person is already an administrator.")
    db().table("admins").insert({"user_id": uid, "email": email, "full_name": name, "role": body.role}).execute()
    _audit(admin, None, "admin_add", None, None, {"email": email, "role": body.role, "new_sign_in": not existing})
    return {"admin": {"user_id": uid, "email": email, "full_name": name, "role": body.role}, "new_sign_in": not existing}


class AdminRoleIn(BaseModel):
    role: Literal["viewer", "moderator", "admin"]


def _other_admin(user_id: uuid.UUID, admin: Admin) -> dict:
    if str(user_id) == admin.id:
        raise ApiError(409, "self", "You cannot change or remove your own administrator access.")
    rows = db().table("admins").select("user_id,email,role").eq("user_id", str(user_id)).limit(1).execute().data
    if not rows:
        raise ApiError(404, "not_found", "Administrator not found.")
    return rows[0]


@router.patch("/admin/admins/{user_id}")
def admin_role(user_id: uuid.UUID, body: AdminRoleIn, admin: Admin = Depends(require("users"))):
    row = _other_admin(user_id, admin)
    db().table("admins").update({"role": body.role}).eq("user_id", str(user_id)).execute()
    _audit(admin, None, "admin_role", None, None, {"email": row.get("email"), "from": row.get("role"), "to": body.role})
    return {"updated": True}


@router.delete("/admin/admins/{user_id}", status_code=204)
def admin_remove(user_id: uuid.UUID, admin: Admin = Depends(require("users"))):
    """Removes dashboard access only. The person's Supabase sign-in is kept (they lose access immediately)."""
    row = _other_admin(user_id, admin)
    db().table("admins").delete().eq("user_id", str(user_id)).execute()
    _audit(admin, None, "admin_remove", None, None, {"email": row.get("email"), "role": row.get("role")})
    return Response(status_code=204)


@router.get("/admin/audit")
def admin_audit(limit: int = Query(20, ge=1, le=100), admin: Admin = Depends(require("read"))):
    """Recent administrator actions across all reports (dashboard activity feed). Sign-ins are left out."""
    rows = (db().table("report_audit").select("id,report_id,action,admin_email,old_status,new_status,changes,created_at")
            .neq("action", "login").order("created_at", desc=True).limit(limit).execute().data)
    return {"audit": rows}


# ================================================================ admin: citizen accounts
@router.get("/admin/users")
def admin_users(admin: Admin = Depends(require("read"))):
    users = (db().table("users").select("id,full_name,nid_masked,phone,role,disabled,created_at,last_login_at")
             .order("created_at", desc=True).limit(2000).execute().data)
    counts: dict[str, int] = {}
    for r in db().table("reports").select("user_id").not_.is_("user_id", "null").limit(10000).execute().data:
        counts[r["user_id"]] = counts.get(r["user_id"], 0) + 1
    return {"users": [{**u, "reports": counts.get(u["id"], 0)} for u in users]}


class UserPatch(BaseModel):
    """Admins can only enable or disable an account. The role (citizen or police) is not editable here."""
    model_config = {"extra": "forbid"}
    disabled: bool | None = None


@router.patch("/admin/users/{user_id}")
def admin_user_update(user_id: uuid.UUID, body: UserPatch, admin: Admin = Depends(require("users"))):
    patch = body.model_dump(exclude_none=True)
    if not patch:
        raise ApiError(422, "validation_error", "Nothing to change.")
    rows = db().table("users").select("id,role,disabled").eq("id", str(user_id)).limit(1).execute().data
    if not rows:
        raise ApiError(404, "not_found", "Account not found.")
    db().table("users").update(patch).eq("id", str(user_id)).execute()
    _audit(admin, None, "user", None, None, {"user_id": str(user_id), **{k: {"from": rows[0].get(k), "to": v} for k, v in patch.items()}})
    return {"user": db().table("users").select("id,full_name,nid_masked,phone,role,disabled,created_at,last_login_at")
            .eq("id", str(user_id)).limit(1).execute().data[0]}
