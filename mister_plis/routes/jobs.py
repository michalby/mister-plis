"""The tools and their jobs: the tool list, running one, a job's record and files, its PDFs, the protocol, and the
files people upload for a run. On a server and a client alike (on a client, a tool the lab's server runs is kept and
sent there)."""

from __future__ import annotations

import asyncio
import json
import time

from fastapi import APIRouter, Body, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse

from .. import serving
from ..errors import ToolError
from ..i18n import tr
from ..jobs import TooLarge
from ..prefs import from_cookies
from ..services import svc
from ..toolkit import TABLE_SUFFIXES, excel_sheets, read_table, safe_filename
from ..web.middleware import too_large
from . import WORK

router = APIRouter()


@router.get("/api/tools")
def api_tools():
    return {"tools": [svc.tool_spec(tool) for tool in svc.registry.sorted()], "broken": [b.__dict__ for b in svc.registry.broken]}


@router.post("/api/tools/{tool_id}/run", dependencies=WORK)
async def api_run(request: Request, tool_id: str, body: dict = Body(default={})):
    tool = svc.registry.get(tool_id)
    if not tool:
        raise HTTPException(404, tr("No tool {id}", id=repr(tool_id)))
    if svc.runs_on_server(tool):  # a client: kept, and sent to the lab's server
        job = await asyncio.to_thread(svc.jobs.submit, tool, body.get("params") or {}, prefs=from_cookies(request.cookies),
                                      keyword=str(body.get("keyword") or ""), parent=str(body.get("parent") or ""),
                                      title=str(body.get("title") or ""), start=False)
        svc.sync_client.wake()
        return svc.job_dict(job, request)
    reason = tool.unavailable_reason()
    if reason:
        raise HTTPException(409, tr(reason))
    job = await asyncio.to_thread(svc.jobs.submit, tool, body.get("params") or {}, prefs=from_cookies(request.cookies),  # copies its inputs
                                  keyword=str(body.get("keyword") or ""), parent=str(body.get("parent") or ""),
                                  title=str(body.get("title") or ""))
    try:  # the job is in already: an odd "wait" only means not waiting for it
        wait = 0.0 if tool.background else max(0.0, min(float(body.get("wait", 25)), 120.0))
    except (TypeError, ValueError):
        wait = 0.0
    if wait != wait:  # NaN
        wait = 0.0
    await asyncio.to_thread(svc.jobs.wait, job, wait)
    return svc.job_dict(job, request)


@router.post("/api/tools/{tool_id}/suggest/{input_name}", dependencies=WORK)
async def api_suggest(tool_id: str, input_name: str, body: dict = Body(default={})):
    """Pre-fill a SampleTable / PlateLayout / ImageSpots from the uploaded files."""
    tool = svc.registry.get(tool_id)
    fn = tool.suggesters.get(input_name) if tool else None
    if not fn:
        raise HTTPException(404, tr("Nothing to suggest for this input"))
    try:
        files = [svc.uploads.get(i) for i in body.get("files") or []]
        result = await asyncio.to_thread(fn, files, body.get("params") or {})  # to_thread keeps the settings
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    except Exception as e:  # show the problem in the form instead of failing silently
        return JSONResponse({"error": f"{type(e).__name__}: {e}"}, status_code=500)
    return {"result": result}


@router.post("/api/tools/{tool_id}/action/{input_name}", dependencies=WORK)
async def api_action(tool_id: str, input_name: str, body: dict = Body(default={})):
    """Run a form Button's server-side action."""
    from ..inputs import Button

    tool = svc.registry.get(tool_id)
    btn = tool.input_map().get(input_name) if tool else None
    if not isinstance(btn, Button) or not btn.action:
        raise HTTPException(404, tr("No such button"))
    try:
        message = await asyncio.to_thread(btn.action, body.get("params") or {})
    except ToolError as e:
        return JSONResponse({"error": tr(str(e))}, status_code=422)
    return {"message": tr(message or "Done."), "reload": btn.reload}


@router.get("/api/jobs")
def api_jobs(limit: int = 100, tool: str | None = None):
    return {"jobs": [j.summary_dict() | svc.modules.job_flags(j, False) | {"tool_name": svc.tool_name(j),
                                                  "result_files": j.result_names()} for j in svc.jobs.recent(limit, tool)]}


@router.get("/api/jobs/{job_id}")
def api_job(request: Request, job_id: str):
    return svc.job_dict(svc.job_or_404(job_id), request)


def _theirs(request: Request, job, what: str) -> None:
    """Someone else's job changed: anyone may (the lab's choice), and the activity log says who did it to whose."""
    from .. import role

    name = from_cookies(request.cookies)["name"]
    if role.can("accounts") and not svc.is_mine(job, request, name):
        svc.log_activity(request, f"{what} the job {job.id} of {job.user or 'someone'}")


@router.post("/api/jobs/{job_id}/title", dependencies=WORK)
def api_job_title(request: Request, job_id: str, body: dict = Body(default={})):
    """Give a job a title (shown after the tool's name), or change it; "" removes it."""
    job = svc.job_or_404(job_id)
    old = job.title
    svc.jobs.set_title(job, str(body.get("title") or ""))
    if job.title != old:
        _theirs(request, job, f"renamed ({old!r} → {job.title!r})")
        if svc.sync_client is not None:  # a client: the server's copy follows
            svc.sync_client.rename(job.id, job.title)
    return {"title": job.title}


@router.post("/api/jobs/{job_id}/cancel", dependencies=WORK)
def api_cancel(request: Request, job_id: str):
    job = svc.job_or_404(job_id)
    _theirs(request, job, "cancelled")
    svc.jobs.cancel(job)
    return job.to_dict()


@router.get("/api/jobs/{job_id}/files/{rel:path}")
def api_job_file(job_id: str, rel: str, download: bool = False):
    job = svc.job_or_404(job_id)
    p = svc.jobs.file_path(job, rel)
    if not p:
        raise HTTPException(404, tr("File not found"))
    return serving.stored_file(p, download)  # shown only when nothing in it can run (serving.py)


@router.get("/api/jobs/{job_id}/outputs/{index}/report.pdf")
def api_table_pdf(request: Request, job_id: str, index: int, sort: int | None = None, desc: bool = False):
    """A result table as a printable PDF: who ran it, when, from which files, with which settings."""
    from .. import report

    job = svc.job_or_404(job_id)
    out = job.outputs[index] if 0 <= index < len(job.outputs) else None
    if not out or out.get("kind") != "table":
        raise HTTPException(404, tr("No such table"))
    title = out.get("title") or tr("Table")
    pdf = report.table_pdf(out, svc.report_info(request, title, job), sort=sort, descending=desc)
    return svc.pdf_response(pdf, job.file_name(f"{safe_filename(title)}.pdf"))


@router.api_route("/api/jobs/{job_id}/report.pdf", dependencies=WORK, methods=["GET", "POST"])
async def api_results_pdf(request: Request, job_id: str):
    """Everything a job showed — metrics, tables, text, warnings, charts, pictures — as one printable PDF.

    POSTed with a form field ``charts`` (the result page's charts as PNGs, drawn by the browser) so they are
    on paper too; a plain GET prints the rest and says where the charts are."""
    return await svc.results_pdf(request, svc.job_or_404(job_id))


@router.post("/api/protocol.pdf", dependencies=WORK)
async def api_protocol_pdf(request: Request):
    """Results collected with "Add to protocol" (kept in the browser), printed together.

    Posted as a form field ``data`` (JSON) so the PDF opens in a new tab like any link."""
    from .. import printout, report

    form = await request.form()
    try:
        data = json.loads(str(form.get("data") or "{}"))
    except ValueError:
        raise HTTPException(422, tr("Bad protocol data")) from None
    raw_items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(raw_items, list) or not raw_items:
        raise HTTPException(422, tr("The protocol is empty"))
    title = " ".join(str(data.get("title") or "").split())[:120] or tr("Protocol")
    info = svc.report_info(request, title)
    info.tool = tr("Protocol")
    items = []
    for it in raw_items[:200]:
        if not isinstance(it, dict):
            continue
        outputs = [o for o in it.get("outputs") or [] if isinstance(o, dict) and o.get("kind") in printout.PRINTABLE]
        tool = svc.registry.get(str(it.get("tool_id") or ""))
        params = it.get("params") if isinstance(it.get("params"), dict) else {}
        # the heading is what was made (the compound), worked out again here; the calculator goes under it
        heading = tr(tool.heading(params)) if tool else str(it.get("heading") or tr("Result"))
        items.append({"heading": " ".join(heading.split())[:160],
                      "tool": tr(tool.name) if tool and tr(tool.name) != heading else "",
                      "settings": report.describe_settings(tool, params, info.decimal) if tool else [],
                      "outputs": outputs})
    pdf = await asyncio.to_thread(printout.protocol_pdf, items, info)
    return svc.pdf_response(pdf, f"{time.strftime('%Y-%m-%d')}_{safe_filename(title)}.pdf")


# --- uploads ---------------------------------------------------------------------------------------------------------

@router.post("/api/uploads", dependencies=WORK)
async def api_upload(file: UploadFile):
    try:
        up = await asyncio.to_thread(svc.uploads.save, file.filename or "upload", file.file, svc.backups.max_upload_bytes())
    except TooLarge as e:
        return too_large(e.limit)
    return {"id": up.id, "name": up.name, "size": up.size}


@router.get("/api/uploads/{upload_id}")
def api_upload_info(upload_id: str):
    try:
        up = svc.uploads.get(upload_id)
    except ToolError as e:
        raise HTTPException(404, tr(str(e))) from None
    return {"id": up.id, "name": up.name, "size": up.size}


@router.get("/api/uploads/{upload_id}/table")
def api_upload_table(upload_id: str):
    """Column names of an uploaded table — fills Column() dropdowns."""
    try:
        up = svc.uploads.get(upload_id)
        if up.suffix not in TABLE_SUFFIXES:
            return {"columns": [], "sheets": []}
        df = read_table(up.path)
    except ToolError as e:
        return JSONResponse({"error": tr(str(e)), "columns": []}, status_code=422)
    import pandas as pd

    cols = [{"name": str(c), "numeric": bool(pd.api.types.is_numeric_dtype(df[c]))} for c in df.columns]
    return {"columns": cols, "rows": int(len(df)), "sheets": excel_sheets(up.path)}
