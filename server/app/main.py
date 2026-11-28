"""FastAPI application: error format, CORS, security headers, request size guard, logging."""
from __future__ import annotations

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

load_dotenv()

from . import cleanup  # noqa: E402
from .core import ApiError, log, settings  # noqa: E402
from .routes import router  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
MAX_BODY = 12 * 1024 * 1024
# strict-origin-when-cross-origin: other sites (map tiles, address lookup) see only "morisafe's address", never the
# page path. "no-referrer" made map and geocoding services refuse the requests.
SECURITY_HEADERS = {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "strict-origin-when-cross-origin",
                    "X-Frame-Options": "DENY", "Cache-Control": "no-store"}


def error_response(status: int, code: str, message: str, details=None, headers=None) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message, "details": details}}, status_code=status, headers=headers)


@asynccontextmanager
async def lifespan(_: FastAPI):
    """While the server runs, reviewed reports older than AUTO_DELETE_HOURS (48) are deleted every few minutes."""
    task = asyncio.create_task(cleanup.run_forever()) if cleanup.retention_hours() > 0 else None
    if task is None:
        log.info("automatic deletion of old reports is off (AUTO_DELETE_HOURS=0)")
    try:
        yield
    finally:
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


def create_app() -> FastAPI:
    s = settings()  # fails fast with a clear message if the environment is incomplete
    app = FastAPI(title="MoriSafe API", version="1.0.0", lifespan=lifespan,
                  description="Hazard reporting for Mauritius. Public routes need no account; /api/admin/* need an admin session.")

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError):
        return error_response(exc.status, exc.code, exc.message, exc.details, exc.headers)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError):
        details = [{"field": ".".join(str(p) for p in e["loc"][1:]) or str(e["loc"][0]), "message": e["msg"]} for e in exc.errors()]
        return error_response(422, "validation_error", "Some fields are missing or invalid.", details)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException):
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, f"http_{exc.status_code}")
        return error_response(exc.status_code, code, str(exc.detail))

    @app.middleware("http")
    async def guard(request: Request, call_next):
        started = time.perf_counter()
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > MAX_BODY:
            response = error_response(413, "request_too_large", "The upload is too large.")
        else:
            try:
                response = await call_next(request)
            except Exception:  # never leak internals; details go to the server log only
                log.exception("unhandled error on %s %s", request.method, request.url.path)
                response = error_response(500, "internal_error", "Something went wrong on the server. Try again.")
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        log.info("%s %s -> %s (%.0f ms)", request.method, request.url.path, response.status_code,
                 (time.perf_counter() - started) * 1000)
        return response

    # Added last, so it wraps everything (errors included get CORS headers). Bearer tokens, no cookies.
    app.add_middleware(CORSMiddleware, allow_origins=list(s.allowed_origins), allow_credentials=False,
                       allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
                       allow_headers=["Authorization", "Content-Type", "X-Device-Id", "X-Human-Proof"], max_age=600)

    app.add_middleware(GZipMiddleware, minimum_size=1000)

    status = {"message": "Mauritius Safety Alert Server is running!", "status": "online", "docs": "/docs"}

    @app.get("/api")
    def api_home():
        return status

    app.include_router(router)

    # In the deployed image the built public app and admin dashboard live next to the server, so one
    # address serves all three (no cross-site setup). Locally, without builds, "/" stays the status JSON.
    site = Path(os.getenv("SITE_DIR", Path(__file__).resolve().parent.parent / "site"))
    app_dir, admin_dir = site / "app", site / "admin"

    def send(base: Path, rel: str):
        f = (base / rel).resolve()
        if rel and f.is_file() and f.is_relative_to(base.resolve()):
            # Vite puts a content hash in every file name under assets/, so they can be cached for a year.
            cache = "public, max-age=31536000, immutable" if rel.startswith("assets/") else "public, max-age=3600"
            return FileResponse(f, headers={"Cache-Control": cache})
        if rel.startswith("assets/") or rel.startswith("api/"):
            raise StarletteHTTPException(404, "Not found")
        return FileResponse(base / "index.html", headers={"Cache-Control": "no-cache"})  # single-page app routes

    if (admin_dir / "index.html").is_file():
        @app.get("/admin", include_in_schema=False)
        @app.get("/admin/{rel:path}", include_in_schema=False)
        def admin_site(rel: str = ""):
            return send(admin_dir, rel)

    if (app_dir / "index.html").is_file():
        @app.get("/{rel:path}", include_in_schema=False)
        def public_site(rel: str = ""):
            return send(app_dir, rel)
    else:
        @app.get("/")
        def home():
            return status

    return app


app = create_app()
