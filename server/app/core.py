"""Configuration, Supabase access, error format, admin sessions, device identity and rate limits."""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import re
import secrets
import smtplib
import ssl
import threading
import time
from dataclasses import dataclass
from datetime import date
from email.message import EmailMessage
from functools import lru_cache

import httpx
import jwt
from fastapi import Depends, Header, Request
from supabase import Client, create_client

log = logging.getLogger("morisafe")

DEFAULT_ORIGINS = [
    "https://localhost",      # Capacitor Android
    "capacitor://localhost",  # Capacitor iOS
    "http://localhost",
    "http://localhost:5173",  # admin dashboard (vite dev)
    "http://localhost:5174",  # public app (vite dev)
    "http://localhost:5175",  # admin dashboard (start-all.ps1)
]


@dataclass(frozen=True)
class Settings:
    supabase_url: str
    service_key: str
    app_secret: str
    allowed_origins: tuple[str, ...]
    photo_bucket: str
    session_hours: float
    remember_hours: float
    max_upload_bytes: int
    firebase_credentials: str | None
    rate_limits: bool
    human_check: bool
    audit_keep: int
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_password: str | None = None
    smtp_from: str | None = None
    proxy_key: str | None = None

    @classmethod
    def from_env(cls) -> "Settings":
        missing = [k for k in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "APP_SECRET") if not os.getenv(k)]
        if missing:
            raise RuntimeError(f"Missing required environment variables: {', '.join(missing)}. See .env.example.")
        secret = os.environ["APP_SECRET"]
        if len(secret) < 32:
            raise RuntimeError("APP_SECRET must be at least 32 characters (python -c \"import secrets; print(secrets.token_urlsafe(48))\").")
        origins = [o.strip().rstrip("/") for o in os.getenv("ALLOWED_ORIGINS", "").split(",") if o.strip()]
        return cls(
            supabase_url=os.environ["SUPABASE_URL"].rstrip("/"),
            service_key=os.environ["SUPABASE_SERVICE_ROLE_KEY"],
            app_secret=secret,
            allowed_origins=tuple(origins or DEFAULT_ORIGINS),
            photo_bucket=os.getenv("PHOTO_BUCKET", "report-photos"),
            session_hours=float(os.getenv("ADMIN_SESSION_HOURS", "8")),
            remember_hours=float(os.getenv("ADMIN_REMEMBER_DAYS", "30")) * 24,
            max_upload_bytes=int(os.getenv("MAX_UPLOAD_MB", "10")) * 1024 * 1024,
            firebase_credentials=os.getenv("FIREBASE_SERVICE_ACCOUNT") or None,
            rate_limits=os.getenv("RATE_LIMITS", "on").lower() != "off",
            human_check=os.getenv("HUMAN_CHECK", "on").lower() != "off",
            audit_keep=int(os.getenv("AUDIT_KEEP", "100")),
            smtp_host=os.getenv("SMTP_HOST") or None,
            smtp_port=int(os.getenv("SMTP_PORT", "587")),
            smtp_user=os.getenv("SMTP_USER") or None,
            smtp_password=os.getenv("SMTP_PASSWORD") or None,
            smtp_from=os.getenv("SMTP_FROM") or os.getenv("SMTP_USER") or None,
            proxy_key=(os.getenv("PROXY_KEY") or "").strip() or None,
        )


@lru_cache
def settings() -> Settings:
    return Settings.from_env()


@lru_cache
def db() -> Client:
    """Service-role client. Server-side only; never call auth.sign_in* on it
    (supabase-py would then reuse the signed-in user's token for every query)."""
    s = settings()
    return create_client(s.supabase_url, s.service_key)


def prune_audit() -> int:
    """Keeps only the newest AUDIT_KEEP rows of the admin audit log (default 100; 0 keeps everything) and deletes the
    older ones for good. Called after every audit write. Never raises: the action being logged already happened.
    Returns how many rows were deleted."""
    try:
        keep = settings().audit_keep
        if keep <= 0:
            return 0
        # The id of the keep-th newest row; everything with a smaller id is older. (ids only ever increase)
        edge = db().table("report_audit").select("id").order("id", desc=True).range(keep - 1, keep - 1).execute().data
        if not edge:
            return 0  # fewer rows than the limit
        return len(db().table("report_audit").delete().lt("id", edge[0]["id"]).execute().data or [])
    except Exception as exc:
        log.error("audit log trim failed: %s", exc)
        return 0


# ---------------------------------------------------------------- errors
class ApiError(Exception):
    """Every error response has the shape {"error": {"code", "message", "details"}}."""

    def __init__(self, status: int, code: str, message: str, details=None, headers: dict | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.details, self.headers = status, code, message, details, headers


# ---------------------------------------------------------------- devices
_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def device_hash(device_id: str | None) -> str | None:
    """The app sends a random UUID it generated (X-Device-Id). Only an HMAC of it is stored,
    so reports can be grouped and rate-limited per device without identifying anyone."""
    if not device_id or not _UUID.match(device_id):
        return None
    return hmac.new(settings().app_secret.encode(), b"device:" + device_id.lower().encode(), hashlib.sha256).hexdigest()


_IP_TEXT = re.compile(r"^[0-9a-fA-F:.]{3,45}$")


def client_ip(request: Request) -> str:
    # Behind a proxy (Render, Railway...), run uvicorn with --proxy-headers so this is the real client.
    # Behind the MoriSafe edge Worker, every request arrives from the Worker, so the Worker passes the visitor's address
    # in X-MoriSafe-Client-IP. It is believed only when X-MoriSafe-Proxy-Key matches PROXY_KEY, so nobody else can fake it.
    key = settings().proxy_key
    if key:
        sent = request.headers.get("x-morisafe-proxy-key", "")
        ip = request.headers.get("x-morisafe-client-ip", "").strip()
        if sent and hmac.compare_digest(sent.encode(), key.encode()) and _IP_TEXT.match(ip):
            return ip
    return request.client.host if request.client else "unknown"


# ---------------------------------------------------------------- rate limits
class RateLimiter:
    """In-memory sliding window. Per process: fine for one server instance."""

    def __init__(self):
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, window_s: int) -> None:
        if not settings().rate_limits:
            return
        now = time.monotonic()
        with self._lock:
            if len(self._hits) > 20000:
                self._hits = {k: v for k, v in self._hits.items() if v and now - v[-1] < 3600}
            q = [t for t in self._hits.get(key, []) if now - t < window_s]
            if len(q) >= limit:
                retry = int(window_s - (now - q[0])) + 1
                self._hits[key] = q
                raise ApiError(429, "rate_limited", f"Too many requests. Try again in {retry} seconds.",
                               {"retry_after": retry}, {"Retry-After": str(retry)})
            q.append(now)
            self._hits[key] = q

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = RateLimiter()


# ---------------------------------------------------------------- admin sessions
@dataclass(frozen=True)
class Admin:
    id: str
    email: str | None
    full_name: str | None
    role: str

    @property
    def perms(self) -> set[str]:
        return ROLE_PERMS.get(self.role, {"read"})

    def public(self) -> dict:
        return {"id": self.id, "email": self.email, "full_name": self.full_name, "role": self.role,
                "permissions": sorted(self.perms)}


# admins.role defaults to 'admin' in the existing schema. Unknown roles are read-only.
ROLE_PERMS = {
    "viewer": {"read"},
    "moderator": {"read", "review", "edit"},
    "admin": {"read", "review", "edit", "delete", "users"},
    "superadmin": {"read", "review", "edit", "delete", "users"},
}
_revoked: dict[str, float] = {}  # jti -> expiry (per process; tokens also expire)


def load_admin(user_id: str) -> Admin | None:
    rows = db().table("admins").select("user_id,email,full_name,role").eq("user_id", user_id).limit(1).execute().data
    if not rows:
        return None
    r = rows[0]
    role = r.get("role") or "admin"
    if role == "superadmin":  # the role was removed: it had the same powers as admin
        role = "admin"
    return Admin(id=r["user_id"], email=r.get("email"), full_name=r.get("full_name"), role=role)


def supabase_password_login(email: str, password: str) -> str | None:
    """Checks the password with Supabase Auth (bcrypt hashes in auth.users).
    Calls GoTrue directly instead of db().auth so the shared client never switches identity."""
    s = settings()
    try:
        r = httpx.post(f"{s.supabase_url}/auth/v1/token", params={"grant_type": "password"},
                       json={"email": email, "password": password},
                       headers={"apikey": s.service_key, "Authorization": f"Bearer {s.service_key}"}, timeout=10)
    except httpx.HTTPError as exc:
        log.error("supabase auth unreachable: %s", exc)
        raise ApiError(502, "auth_unavailable", "The sign-in service is unavailable. Try again shortly.")
    if r.status_code == 200:
        return r.json()["user"]["id"]
    if r.status_code == 429:
        raise ApiError(429, "rate_limited", "Too many sign-in attempts. Wait a few minutes and try again.")
    if r.status_code in (400, 401, 403, 422):
        return None
    log.error("supabase auth error %s: %s", r.status_code, r.text[:300])
    raise ApiError(502, "auth_unavailable", "The sign-in service is unavailable. Try again shortly.")


def issue_admin_token(admin: Admin, remember: bool = False) -> dict:
    """remember=True is what the Android admin app asks for: it keeps the sign-in for ADMIN_REMEMBER_DAYS so
    reviewers do not retype the password. The browser dashboard keeps the short ADMIN_SESSION_HOURS session."""
    s = settings()
    now = int(time.time())
    exp = now + int((s.remember_hours if remember else s.session_hours) * 3600)
    token = jwt.encode({"sub": admin.id, "role": admin.role, "typ": "morisafe-admin", "iat": now, "exp": exp,
                        "jti": secrets.token_hex(16)}, s.app_secret, algorithm="HS256")
    return {"token": token, "expires_at": exp, "admin": admin.public()}


def _claims(authorization: str | None) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise ApiError(401, "not_authenticated", "Sign in as an administrator to continue.")
    try:
        claims = jwt.decode(authorization[7:].strip(), settings().app_secret, algorithms=["HS256"],
                            options={"require": ["exp", "sub", "jti"]})
    except jwt.ExpiredSignatureError:
        raise ApiError(401, "session_expired", "Your session has expired. Sign in again.")
    except jwt.PyJWTError:
        raise ApiError(401, "invalid_token", "Your session is not valid. Sign in again.")
    if claims.get("typ") != "morisafe-admin" or claims["jti"] in _revoked:
        raise ApiError(401, "invalid_token", "Your session is not valid. Sign in again.")
    return claims


def revoke(authorization: str | None) -> None:
    claims = _claims(authorization)
    now = time.time()
    for k in [k for k, v in _revoked.items() if v < now]:
        _revoked.pop(k, None)
    _revoked[claims["jti"]] = claims["exp"]


def current_admin(authorization: str | None = Header(default=None)) -> Admin:
    """Every admin request re-reads public.admins, so removing someone takes effect immediately.
    The admin identity always comes from the verified token, never from the request body."""
    claims = _claims(authorization)
    admin = load_admin(claims["sub"])
    if admin is None:
        raise ApiError(401, "not_admin", "This account no longer has administrator access.")
    return admin


def require(perm: str):
    def dep(admin: Admin = Depends(current_admin)) -> Admin:
        if perm not in admin.perms:
            raise ApiError(403, "forbidden", f"Your role ({admin.role}) cannot do this.")
        return admin
    return dep


# ================================================================ citizen accounts (NID sign-in)
# The National Identity Card number is 14 characters: the surname's first letter, the date of birth
# as DDMMYY, then 7 letters/digits. It is only ever stored as an HMAC (lookup) and a masked copy.
_NID = re.compile(r"^[A-Z]\d{6}[0-9A-Z]{7}$")
NID_HELP = "Enter your 14-character National Identity Card number, for example A0101901234567."
COMMON_PASSWORDS = {"password", "password1", "password123", "12345678", "123456789", "1234567890", "qwerty123",
                    "azerty123", "morisafe", "morisafe1", "mauritius", "mauritius1", "iloveyou1", "abc12345", "admin123"}


def normalise_nid(raw: str | None) -> str:
    return re.sub(r"[\s\-]", "", raw or "").upper()


def validate_nid(raw: str | None) -> str:
    n = normalise_nid(raw)
    if not _NID.fullmatch(n):
        raise ApiError(422, "invalid_nid", NID_HELP, [{"field": "nid", "message": "format"}])
    dd, mm, yy = int(n[1:3]), int(n[3:5]), int(n[5:7])
    ok = False
    for century in (1900, 2000):
        try:
            if date(century + yy, mm, dd) <= date.today():
                ok = True
        except ValueError:
            pass
    if not ok:
        raise ApiError(422, "invalid_nid", "That NID number is not valid: characters 2 to 7 must be a date of birth (DDMMYY).",
                       [{"field": "nid", "message": "date of birth"}])
    return n


def nid_hash(nid: str) -> str:
    return hmac.new(settings().app_secret.encode(), b"nid:" + nid.encode(), hashlib.sha256).hexdigest()


def nid_masked(nid: str) -> str:
    return nid[0] + "*" * 9 + nid[-4:]


def check_password(password: str, nid: str | None = None) -> None:
    def bad(msg):
        raise ApiError(422, "weak_password", msg, [{"field": "password", "message": msg}])
    if len(password) < 8:
        bad("Use at least 8 characters for your password.")
    if len(password) > 128:
        bad("Use 128 characters or fewer for your password.")
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        bad("Use at least one letter and one number in your password.")
    if password.lower() in COMMON_PASSWORDS or len(set(password)) < 4:
        bad("That password is too easy to guess. Choose another one.")
    if nid and (nid.lower() in password.lower() or nid[1:7] in password):
        bad("Your password must not contain your NID number or date of birth.")


# Salted scrypt (memory-hard, from the standard library). Stored as scrypt$N$r$p$salt$hash: the
# password itself is never stored or logged.
_SCRYPT = (2 ** 15, 8, 1)
_SCRYPT_MEM = 128 * 1024 * 1024


def hash_password(password: str) -> str:
    n, r, p = _SCRYPT
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=_SCRYPT_MEM, dklen=32)
    return f"scrypt${n}${r}${p}${base64.b64encode(salt).decode()}${base64.b64encode(h).decode()}"


def verify_password(password: str, stored: str | None) -> bool:
    try:
        _, n, r, p, salt, h = (stored or "").split("$")
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                             maxmem=_SCRYPT_MEM, dklen=32)
        return hmac.compare_digest(got, base64.b64decode(h))
    except (ValueError, TypeError):
        return False


_DUMMY_HASH: list[str] = []


def burn_password_time(password: str) -> None:
    """Same work as a real check, so the response time does not reveal whether an NID is registered."""
    if not _DUMMY_HASH:
        _DUMMY_HASH.append(hash_password("not-a-real-password-1"))
    verify_password(password, _DUMMY_HASH[0])


@dataclass(frozen=True)
class User:
    id: str
    full_name: str
    role: str
    nid_masked: str
    phone: str | None = None
    email: str | None = None

    def public(self) -> dict:
        # The address itself is never sent back to the phone, only a hint such as j***@gmail.com.
        return {"id": self.id, "full_name": self.full_name, "role": self.role, "nid_masked": self.nid_masked,
                "phone": self.phone, "email": email_hint(self.email), "has_email": bool(self.email)}


USER_COLS = "id,full_name,role,nid_masked,phone,email,disabled"
USER_TOKEN_DAYS = 30


def user_from_row(r: dict) -> User:
    return User(id=r["id"], full_name=r["full_name"], role=r.get("role") or "citizen", nid_masked=r["nid_masked"],
                phone=r.get("phone"), email=r.get("email"))


def issue_user_token(user: User) -> dict:
    now = int(time.time())
    exp = now + USER_TOKEN_DAYS * 86400
    token = jwt.encode({"sub": user.id, "typ": "morisafe-user", "iat": now, "exp": exp, "jti": secrets.token_hex(12)},
                       settings().app_secret, algorithm="HS256")
    return {"token": token, "expires_at": exp, "user": user.public()}


def optional_user(authorization: str | None = Header(default=None)) -> User | None:
    """The signed-in citizen, or None. A token that is present but invalid is an error, not "anonymous"."""
    if not authorization:
        return None
    if not authorization.lower().startswith("bearer "):
        raise ApiError(401, "invalid_token", "Your sign-in is not valid. Sign in again.")
    try:
        claims = jwt.decode(authorization[7:].strip(), settings().app_secret, algorithms=["HS256"],
                            options={"require": ["exp", "sub"]})
    except jwt.ExpiredSignatureError:
        raise ApiError(401, "session_expired", "Your sign-in has expired. Sign in again.")
    except jwt.PyJWTError:
        raise ApiError(401, "invalid_token", "Your sign-in is not valid. Sign in again.")
    if claims.get("typ") != "morisafe-user":
        raise ApiError(401, "invalid_token", "Your sign-in is not valid. Sign in again.")
    rows = db().table("users").select(USER_COLS).eq("id", claims["sub"]).limit(1).execute().data
    if not rows:
        raise ApiError(401, "invalid_token", "This account no longer exists. Create a new account.")
    if rows[0].get("disabled"):
        raise ApiError(403, "account_disabled", "This account has been disabled. Contact MoriSafe support.")
    return user_from_row(rows[0])


def current_user(user: User | None = Depends(optional_user)) -> User:
    if user is None:
        raise ApiError(401, "sign_in_required", "Sign in with your NID to continue.")
    return user


# ================================================================ e-mail (password reset)
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")
RESET_MINUTES = 15   # how long an e-mailed code works
RESET_TRIES = 5      # wrong guesses allowed before the code is thrown away


def clean_email(raw: str | None) -> str:
    email = (raw or "").strip().lower()
    if len(email) > 254 or not _EMAIL.match(email) or ".." in email:
        raise ApiError(422, "validation_error", "Enter a valid email address.", [{"field": "email", "message": "format"}])
    return email


def email_hint(email: str | None) -> str | None:
    """j***@gmail.com: enough for a person to recognise their own address."""
    if not email or "@" not in email:
        return None
    name, _, domain = email.partition("@")
    return f"{name[:1]}***@{domain}"


def email_ready() -> bool:
    s = settings()
    return bool(s.smtp_host and s.smtp_from)


def send_email(to: str, subject: str, body: str) -> None:
    """Plain-text mail through the SMTP account in .env. Runs in the background after the reply was sent, so it
    never raises: a failure is logged (without the address or the message text)."""
    s = settings()
    if not email_ready():
        log.warning("e-mail not sent: SMTP_HOST / SMTP_FROM are not set")
        return
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = s.smtp_from, to, subject
    msg.set_content(body)
    try:
        if s.smtp_port == 465:
            smtp = smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, timeout=20, context=ssl.create_default_context())
        else:
            smtp = smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=20)
            smtp.starttls(context=ssl.create_default_context())
        with smtp:
            if s.smtp_user:
                smtp.login(s.smtp_user, s.smtp_password or "")
            smtp.send_message(msg)
    except Exception as exc:  # noqa: BLE001
        log.error("e-mail could not be sent: %s", type(exc).__name__)


def reset_code_hash(user_id: str, code: str) -> str:
    return hmac.new(settings().app_secret.encode(), f"reset:{user_id}:{code}".encode(), hashlib.sha256).hexdigest()


# ================================================================ human verification (anti-spam)
# Proof of work: the server hands out a signed, single-use challenge and the app must find a nonce whose
# SHA-256 starts with N zero bits. About a second for one person; very expensive for a bot sending thousands.
POW_BITS = {"register": 16, "report": 15, "login": 12, "reset": 14}
POW_TTL = 600
_pow_used: dict[str, float] = {}
_pow_lock = threading.Lock()


def _pow_sig(payload: str) -> str:
    return hmac.new(settings().app_secret.encode(), b"pow:" + payload.encode(), hashlib.sha256).hexdigest()[:32]


def issue_challenge(purpose: str) -> dict:
    bits = POW_BITS[purpose]
    exp = int(time.time()) + POW_TTL
    payload = f"{purpose}.{bits}.{exp}.{secrets.token_hex(12)}"
    return {"challenge": f"{payload}.{_pow_sig(payload)}", "bits": bits, "expires_at": exp,
            "enabled": settings().human_check}


def zero_bits(digest: bytes) -> int:
    n = 0
    for byte in digest:
        if byte == 0:
            n += 8
            continue
        return n + 8 - byte.bit_length()
    return n


def verify_human(proof: str | None, purpose: str) -> None:
    """proof = "<challenge>:<nonce>", sent in the X-Human-Proof header."""
    if not settings().human_check:
        return
    fail = ApiError(400, "verification_failed", "Human verification failed. Try again.")
    if not proof or ":" not in proof or len(proof) > 300:
        raise ApiError(400, "verification_required", "Human verification is required. Update the app and try again.")
    challenge, nonce = proof.rsplit(":", 1)
    parts = challenge.split(".")
    if len(parts) != 5 or not nonce.isdigit() or len(nonce) > 20:
        raise fail
    p, bits, exp, _rand, sig = parts
    if p != purpose or not bits.isdigit() or not exp.isdigit() or not hmac.compare_digest(sig, _pow_sig(".".join(parts[:4]))):
        raise fail
    now = time.time()
    if int(exp) < now:
        raise ApiError(400, "verification_expired", "Human verification expired. Try again.")
    if zero_bits(hashlib.sha256(f"{challenge}:{nonce}".encode()).digest()) < int(bits):
        raise fail
    with _pow_lock:
        for k in [k for k, v in _pow_used.items() if v < now]:
            _pow_used.pop(k, None)
        if challenge in _pow_used:
            raise ApiError(400, "verification_reused", "Human verification was already used. Try again.")
        _pow_used[challenge] = float(exp)
