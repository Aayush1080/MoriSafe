"""Automatic deletion of reviewed reports, 48 hours after the decision.

A published report leaves the public Alerts 48 hours after it was approved (rules.CURRENT_HOURS). This module also deletes
it for good at that moment: the report, every report merged into it, their photos in storage and (through the database)
their feedback. A rejected report is deleted 48 hours after it was rejected. Pending and archived reports are never touched.
The admin audit log gets one line per run ("deleted ... by system (auto-delete)").

  AUTO_DELETE_HOURS   how long a reviewed report is kept (default 48; 0 turns automatic deletion off)

Preview without deleting anything:   python -m app.cleanup --dry-run
Run once, right now:                 python -m app.cleanup
"""
from __future__ import annotations

import argparse
import asyncio
import os
from datetime import timedelta

from dotenv import load_dotenv

load_dotenv()

from .core import ApiError, db, log, prune_audit  # noqa: E402
from .rules import feedback_photo_paths, label, now_utc, photo_paths, remove_photos  # noqa: E402

COLS = "id,status,category,custom_category,created_at,approved_at,reviewed_at,duplicate_of,report_photos(id,storage_path)"
# (status, the column that records when the decision was made)
RULES = (("approved", "approved_at"), ("rejected", "reviewed_at"))
BATCH = 100            # incidents fetched per query
MAX_ROUNDS = 50        # safety limit for one run
EVERY_SECONDS = 600    # how often the server checks
FIRST_RUN_DELAY = 30   # seconds after the server starts


def retention_hours() -> float:
    raw = (os.getenv("AUTO_DELETE_HOURS") or "48").strip()
    try:
        hours = float(raw)
    except ValueError:
        log.error("AUTO_DELETE_HOURS=%r is not a number: automatic deletion is OFF", raw)
        return 0.0
    return max(hours, 0.0)


def _due(cutoff: str, limit: int) -> list[dict]:
    """Incidents (not merged duplicates) whose decision is older than the cutoff. Merged reports go with their incident."""
    found: dict[str, dict] = {}
    for status, col in RULES:
        base = db().table("reports").select(COLS).eq("status", status).is_("duplicate_of", "null")
        for r in base.lt(col, cutoff).limit(limit).execute().data:
            found[r["id"]] = r
        # rows with no decision time recorded (very old data): age them from when they were sent
        base = db().table("reports").select(COLS).eq("status", status).is_("duplicate_of", "null")
        for r in base.is_(col, "null").lt("created_at", cutoff).limit(limit).execute().data:
            found[r["id"]] = r
    return list(found.values())


def _kids(row: dict) -> list[dict]:
    return db().table("reports").select(COLS).eq("duplicate_of", row["id"]).execute().data


def _delete_group(row: dict, kids: list[dict]) -> None:
    # Photo files first, so no file is left behind; if storage fails nothing is deleted and the next run retries.
    remove_photos(photo_paths([row] + kids) + feedback_photo_paths([row["id"]] + [k["id"] for k in kids]), strict=True)
    if kids:
        db().table("reports").delete().in_("id", [k["id"] for k in kids]).execute()
    db().table("reports").delete().eq("id", row["id"]).execute()


def _audit(reports: int, photos: int, hours: float) -> None:
    what = f"{reports} report{'s' if reports != 1 else ''} older than {hours:g} h"
    try:
        db().table("report_audit").insert({"report_id": None, "admin_id": None, "admin_email": "system (auto-delete)",
                                           "action": "delete", "changes": {"label": what, "reports": reports, "photos": photos}}).execute()
    except Exception as exc:  # the deletion itself already happened; never fail it over the log
        log.error("audit write failed (auto-delete): %s", exc)
        return
    prune_audit()  # only the newest AUDIT_KEEP entries are kept


def purge_expired(dry_run: bool = False, hours: float | None = None) -> dict:
    """Deletes every reviewed report older than `hours` (default: AUTO_DELETE_HOURS). Returns what was (or would be) removed."""
    hours = retention_hours() if hours is None else hours
    result = {"incidents": 0, "reports": 0, "photos": 0, "failed": 0, "items": []}
    if hours <= 0:
        return result
    cutoff = (now_utc() - timedelta(hours=hours)).isoformat()
    seen: set[str] = set()
    for _ in range(MAX_ROUNDS):
        due = [r for r in _due(cutoff, BATCH) if r["id"] not in seen]
        if not due:
            break
        for row in due:
            seen.add(row["id"])
            kids = _kids(row)
            n_photos = len(photo_paths([row] + kids))
            decided = row.get("approved_at") if row["status"] == "approved" else row.get("reviewed_at")
            result["items"].append({"id": row["id"], "status": row["status"], "label": label(row),
                                    "decided_at": decided or row["created_at"], "reports": 1 + len(kids), "photos": n_photos})
            if dry_run:
                continue
            try:
                _delete_group(row, kids)
            except ApiError as exc:
                result["failed"] += 1
                log.error("auto-delete skipped %s (%s); will retry", row["id"], exc.message)
                continue
            except Exception:
                result["failed"] += 1
                log.exception("auto-delete failed for %s; will retry", row["id"])
                continue
            result["incidents"] += 1
            result["reports"] += 1 + len(kids)
            result["photos"] += n_photos
    if not dry_run and result["reports"]:
        _audit(result["reports"], result["photos"], hours)
    return result


async def run_forever() -> None:
    log.info("automatic deletion is on: reviewed reports are deleted %g h after approval or rejection", retention_hours())
    await asyncio.sleep(FIRST_RUN_DELAY)
    while True:
        try:
            r = await asyncio.to_thread(purge_expired)
            if r["reports"] or r["failed"]:
                log.info("auto-delete: removed %d report(s) and %d photo(s); %d to retry", r["reports"], r["photos"], r["failed"])
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("auto-delete run failed; will retry")
        await asyncio.sleep(EVERY_SECONDS)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Delete reviewed reports older than the retention time.")
    ap.add_argument("--dry-run", action="store_true", help="only list what would be deleted")
    ap.add_argument("--hours", type=float, help="override AUTO_DELETE_HOURS for this run")
    args = ap.parse_args()
    hrs = args.hours if args.hours is not None else retention_hours()
    if hrs <= 0:
        print("Automatic deletion is off (AUTO_DELETE_HOURS is 0). Nothing to do.")
        raise SystemExit(0)
    out = purge_expired(dry_run=args.dry_run, hours=hrs)
    for it in out["items"]:
        print(f"  {it['status']:9} {it['label']:22} decided {it['decided_at']}  ({it['reports']} report(s), {it['photos']} photo(s))")
    verb = "Would delete" if args.dry_run else "Deleted"
    n_rep = sum(i["reports"] for i in out["items"]) if args.dry_run else out["reports"]
    n_pho = sum(i["photos"] for i in out["items"]) if args.dry_run else out["photos"]
    print(f"{verb} {n_rep} report(s) and {n_pho} photo(s) older than {hrs:g} h." + (f" {out['failed']} failed (will retry)." if out["failed"] else ""))
