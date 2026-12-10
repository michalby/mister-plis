"""The lab's setup (/setup: a lab file read, checked and applied; mister_plis/labsetup.py) and moving a whole server
(mister_plis/transfer.py). The lab's server's only: a client is set up from its lab's server."""

from __future__ import annotations

import asyncio
import time
from urllib.parse import quote

from fastapi import APIRouter, Body, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from .. import __version__, labsetup, setupcode, updater
from ..config import settings
from ..errors import ToolError
from ..i18n import LANGS, tr
from ..prefs import from_cookies
from ..services import svc
from ..toolkit import safe_filename
from ..web.render import page
from . import SETTINGS

router = APIRouter()


def _lab_from(body: dict) -> tuple[dict, list[str]]:
    """The lab the page sends (the same shape as a lab file), checked."""
    return labsetup.normalize(body.get("lab") if isinstance(body.get("lab"), dict) else {})


def _rows_tr(rows: list[dict]) -> list[dict]:
    pictures = lambda r: {"old": tr(r["old"]), "new": tr(r["new"])} if r.get("key") == "logo" else {}  # noqa: E731
    return [{**r, "label": tr(r["label"]), "note": tr(r["note"]) if r.get("note") else "", **pictures(r)} for r in rows]


@router.get("/setup", response_class=HTMLResponse)
def setup_page(request: Request):
    return page(request, "setup.html", setup_state=svc.lab.state(), hide_side_panels=True)


@router.get("/api/setup", dependencies=SETTINGS)
async def api_setup(request: Request):
    """What the setup page starts from: this server's settings, the lab files that come with the code, the modules.
    An admin's (the lab file names the lab's repositories and folders); a server without
    accounts yet is everyone's."""
    def form(m):
        return {**m, "name": tr(m["name"]), "intro": tr(m["intro"]) if m["intro"] else "",
                "groups": [{**g, "title": tr(g["title"]), "help": tr(g["help"]) if g["help"] else ""} for g in m["groups"]],
                "fields": [{**f, "label": tr(f["label"]), "help": tr(f["help"]) if f["help"] else "",
                            "choices": [[v, tr(t)] for v, t in f["choices"]]} for f in m["fields"]]}

    tools = sorted(({"id": t.id, "name": tr(t.name)} for t in svc.registry.tools.values()), key=lambda t: t["name"].casefold())
    return {"state": svc.lab.state(), "current": await asyncio.to_thread(svc.lab.current), "files": labsetup.lab_files(),
            "modules": [form(m) for m in svc.modules.setup_forms()], "tools": tools, "langs": LANGS,
            "code_needed": setupcode.needed(request)}


@router.post("/api/setup/code", dependencies=SETTINGS)
async def api_setup_code(request: Request, body: dict = Body(default={})):
    """The setup code, checked: kept in a cookie for this browser until the server is set up (setupcode.py)."""
    if not setupcode.matches(str(body.get("code") or "")):
        await asyncio.sleep(1)  # one guess a second
        return JSONResponse({"error": tr("That isn't this server's setup code.")}, status_code=403)
    r = JSONResponse({"ok": True})
    r.set_cookie(setupcode.COOKIE, setupcode.current(), max_age=86400, httponly=True, samesite="strict",
                 secure=request.url.scheme == "https")
    return r


@router.post("/api/setup/read", dependencies=SETTINGS)
async def api_setup_read(body: dict = Body(default={})):
    """A lab file to start from: one that comes with the code (path), from an https:// address (url), or its text."""
    try:
        if body.get("text") is not None:
            text, where = str(body["text"]), str(body.get("name") or "file")
            if len(text) > labsetup.MAX_FILE:
                raise ToolError("That file is too large to be a lab file.")
        else:
            where = str(body.get("url") or body.get("path") or "")
            if body.get("path") and where not in {f["path"] for f in labsetup.lab_files()}:
                raise ToolError("There is no such lab file.")
            text, where = await asyncio.to_thread(labsetup.read_source, where)
        found, warnings = labsetup.parse(text, "" if body.get("text") is not None else where)
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return {"lab": found, "warnings": warnings, "source": where}


@router.post("/api/setup/plan", dependencies=SETTINGS)
async def api_setup_plan(body: dict = Body(default={})):
    """What setting the lab up this way would change (nothing is written), and whether its repositories can be read."""
    try:
        found, warnings = _lab_from(body)
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    rows = await asyncio.to_thread(svc.lab.plan, found)
    access = await asyncio.to_thread(labsetup.check_access, found, svc.modules.setup_forms()) if body.get("access", True) else []
    return {"rows": _rows_tr(rows), "access": [{**a, "what": tr(a["what"]), "note": a["note"]} for a in access], "warnings": warnings}


@router.post("/api/setup/apply", dependencies=SETTINGS)
async def api_setup_apply(request: Request, body: dict = Body(default={})):
    try:
        found, _ = _lab_from(body)
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    source = str(body.get("source") or "page")[:300]
    r = await asyncio.to_thread(svc.lab.apply, found, from_cookies(request.cookies)["name"], source)
    return {**r, "rows": _rows_tr(r["rows"]), "state": svc.lab.state()}


@router.post("/api/setup/skip", dependencies=SETTINGS)
def api_setup_skip(request: Request):
    return {"state": svc.lab.skip(from_cookies(request.cookies)["name"])}


def _lab_file_response(found: dict, note: str) -> Response:
    name = safe_filename(found.get("lab", {}).get("name") or "lab").lower().replace(" ", "-") or "lab"
    text = labsetup.dumps(found, note)
    return Response(text, media_type="application/toml; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename=\"{_ascii(name)}.toml\"; filename*=UTF-8''{quote(name)}.toml"})


def _ascii(name: str) -> str:
    """A header is Latin-1: "pracownia-łódź" → "pracownia-lodz" (filename* keeps the real name)."""
    import unicodedata

    plain = unicodedata.normalize("NFKD", name.replace("ł", "l").replace("Ł", "L")).encode("ascii", "ignore").decode()
    return plain.replace('"', "") or "lab"


@router.get("/api/setup/export", dependencies=SETTINGS)
async def api_setup_export():
    """This server's settings as a lab file (Settings → Server & updates → Download this lab's file)."""
    found = await asyncio.to_thread(svc.lab.current)
    return _lab_file_response(found, f"MISTER PLIS lab file: this server's settings on {time.strftime('%Y-%m-%d')}.\n"
                                     "Set a computer up with it: python -m mister_plis setup <this file>, or on the setup page.")


@router.post("/api/setup/file", dependencies=SETTINGS)
def api_setup_file(body: dict = Body(default={})):
    """What is on the setup page, as a lab file to keep."""
    try:
        found, _ = _lab_from(body)
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return _lab_file_response(found, "MISTER PLIS lab file, from the setup page.")


# --- moving a whole server (mister_plis/transfer.py): Settings → Server & updates, and the setup page ------------------

@router.post("/api/transfer/export", dependencies=SETTINGS)
async def api_transfer_export(request: Request, body: dict = Body(default={})):
    """Copy this server (jobs, Time Machine, settings, the modules' data) into a new folder inside ``dir``."""
    from .. import transfer

    if any(j.record for j in svc.jobs.active()):
        return JSONResponse({"error": tr("Jobs are running — wait until they finish, then copy the server.")}, status_code=409)
    try:
        return await asyncio.to_thread(transfer.export, str(body.get("dir") or ""), settings.data_path, settings.storage_path,
                                       svc.modules.storage_folders(settings.storage_path), lab_name=svc.backups.lab_name(),
                                       by=from_cookies(request.cookies)["name"], version=__version__,
                                       commit=updater.RUNNING.get("commit", ""), jobs=len(svc.jobs.recent(10**9)))
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)


@router.post("/api/transfer/check", dependencies=SETTINGS)
async def api_transfer_check(body: dict = Body(default={})):
    """What a copied server holds, every file checked — before bringing it in."""
    from .. import transfer

    try:
        s = await asyncio.to_thread(transfer.summary, str(body.get("dir") or ""), True)
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return {**s, "here_has_jobs": transfer._has_jobs(settings.storage_path)}


@router.post("/api/transfer/import", dependencies=SETTINGS)
async def api_transfer_import(request: Request, body: dict = Body(default={})):
    """Bring a copied server into this one (only while it has no jobs); the server must restart to load it."""
    from .. import transfer

    try:
        r = await asyncio.to_thread(transfer.bring_in, str(body.get("dir") or ""), settings.data_path, settings.storage_path,
                                    from_cookies(request.cookies)["name"])
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return {**r, "restarting": updater.schedule_restart(delay=1.0)}
