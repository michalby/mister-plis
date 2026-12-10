"""The lab's own settings (its name, upload limit, the backup folder), the backup folder's jobs and bringing them back,
and clearing the job history (Settings → Jobs & backup). The lab's server's only."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import JSONResponse

from .. import access
from ..errors import ToolError
from ..i18n import tr
from ..jobs import ACTIVE
from ..prefs import from_cookies
from ..services import svc
from . import SETTINGS, WORK

router = APIRouter()


@router.get("/api/lab")
def api_lab():
    return svc.backups.info()


@router.post("/api/lab/name", dependencies=SETTINGS)
def api_lab_name(body: dict = Body(default={})):
    """The lab's name (sidebar, PDF reports, backups), for everyone; empty = the one in config.toml."""
    try:
        svc.backups.set_lab_name(str(body.get("lab_name") or ""))
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return {"lab_name": svc.backups.lab_name(), "saved": svc.backups.settings().lab_name, "default": svc.backups.lab}


@router.post("/api/lab/uploads", dependencies=SETTINGS)
def api_lab_uploads(body: dict = Body(default={})):
    """The largest file one may upload, in MB (0 = the default)."""
    try:
        svc.backups.set_max_upload_mb(body.get("max_upload_mb", 0))
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return svc.backups.info()


@router.post("/api/lab", dependencies=SETTINGS)
def api_lab_save(body: dict = Body(default={})):
    try:
        after = int(body.get("backup_after_days", 1))
        svc.backups.update(str(body.get("backup_dir") or ""), after)
    except (ToolError, ValueError, TypeError) as e:
        return JSONResponse({"error": tr(str(e)) if isinstance(e, ToolError) else tr("Invalid number of days.")}, status_code=422)
    return svc.backups.info()


@router.post("/api/lab/backup", dependencies=SETTINGS)
async def api_backup_now():
    """Copy every finished result that hasn't been backed up yet, without waiting for the delay."""
    if not svc.backups.settings().backup_dir:
        return JSONResponse({"error": tr("Set a backup folder first.")}, status_code=422)
    await asyncio.to_thread(svc.backups.run, True)
    return svc.backups.info()


@router.post("/api/lab/verify", dependencies=SETTINGS)
async def api_backup_verify():
    """Check every backed-up job's copy file by file (size and SHA-256); a copy that doesn't check out is made again."""
    if not svc.backups.settings().backup_dir:
        return JSONResponse({"error": tr("Set a backup folder first.")}, status_code=422)
    return await asyncio.to_thread(svc.backups.verify_all)


@router.post("/api/lab/upgrade", dependencies=SETTINGS)
async def api_backup_upgrade():
    """Rewrite older backups (job-info.txt + files) in today's readable form; the old folders are kept beside them."""
    try:
        return await asyncio.to_thread(svc.backups.upgrade_old)
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)


# --- the backup folder's jobs, and bringing them back -----------------------------------------------------------------

@router.get("/api/backup/catalogue")
async def api_backup_catalogue(q: str = "", rescan: bool = False, limit: int = 300):
    """Jobs in the backup folder (newest first), filtered by words (job number, tool, person, title, keyword)."""
    from ..text import fold

    if not svc.backups.settings().backup_dir:
        return {"available": False, "rows": [], "total": 0}
    rows = await asyncio.to_thread(svc.backups.catalogue.rows, rescan)
    words = fold(q).split()
    hits = [r for r in rows if all(w in fold(" ".join(str(r.get(k) or "") for k in ("id", "tool_name", "user", "person", "title", "keyword")))
                                   for w in words)]
    hits.sort(key=lambda r: r.get("created") or 0, reverse=True)
    out = [r | svc.modules.job_flags(SimpleNamespace(id=r["id"]), False) | {"in_jobs": svc.jobs.get(r["id"]) is not None,
                                                                             "tool_name": tr(r.get("tool_name") or "")}
           for r in hits[:max(1, min(limit, 2000))]]
    return {"available": svc.backups.catalogue.root() is not None, "rows": out, "total": len(hits), "all": len(rows)}


@router.post("/api/jobs/import", dependencies=SETTINGS)
async def api_jobs_import(body: dict = Body(default={})):
    """Bring jobs back from the backup folder into Jobs & results (``folders``: their backup folders)."""
    folders = [str(f) for f in body.get("folders") or [] if f][:500]
    if not folders:
        return JSONResponse({"error": tr("Tick the jobs to bring back first.")}, status_code=422)
    r = await asyncio.to_thread(svc.backups.import_jobs, folders)
    r["errors"] = [tr(e) for e in r["errors"]]
    return r


# --- clearing the job history (Settings → Jobs & backup) ---------------------------------------------------------------

def _history_scope(request: Request, scope: str) -> tuple[list, int]:
    """Finished jobs in the history — the viewer's own (by their name in Settings) or everyone's — and how
    many of theirs are still running (those are never cleared)."""
    if scope not in ("mine", "all"):
        raise HTTPException(422, tr("Choose whose jobs to clear."))
    name = from_cookies(request.cookies)["name"]
    if scope == "mine" and not name:
        raise HTTPException(422, tr("Set your name in Settings first — your jobs are the ones run under it."))
    picked = [j for j in svc.jobs.recent(10**9) if scope == "all" or svc.is_mine(j, request, name)]
    return [j for j in picked if j.status not in ACTIVE], sum(j.status in ACTIVE for j in picked)


@router.get("/api/history/clear")
def api_clear_preview(request: Request, scope: str = "mine"):
    """What clearing would delete, and which results aren't backed up yet (to offer copying them first)."""
    doomed, running = _history_scope(request, scope)
    return {"at": time.time(), "count": len(doomed), "running": running, "backups_on": bool(svc.backups.settings().backup_dir),
            "unbacked": [{"id": j.id, "tool": svc.tool_name(j), "user": j.user, "keyword": j.keyword, "finished": j.finished or j.created}
                         for j in doomed if svc.backups.pending(j)]}


@router.post("/api/history/clear", dependencies=WORK)
async def api_clear(request: Request, body: dict = Body(default={})):
    """Delete the jobs (and their result files); ``backup`` lists job ids to copy to the backup folder first. Clearing
    one's own is everyday work; clearing everyone's is the lab's settings."""
    if str(body.get("scope") or "") == "all":
        access.settings_access(request)
    doomed, _ = _history_scope(request, str(body.get("scope") or ""))
    try:  # only what the person was shown: a job that finished after the preview wasn't offered a copy, so it stays
        shown_at = float(body.get("before") or 0)
    except (TypeError, ValueError):
        shown_at = 0.0
    if shown_at:
        doomed = [j for j in doomed if (j.finished or j.created or 0) <= shown_at]
    backup = {str(i) for i in body.get("backup") or []}
    return await asyncio.to_thread(svc.backups.clear, doomed, backup)
