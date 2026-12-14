"""Receipts (a thermal receipt printer): the protocol on a strip of paper, with where each reagent is kept. A client
prints through the lab's server, on the lab's printer (while it can reach it); the printer's settings are the
server's."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse, Response

from .. import receipt, role
from ..errors import ToolError
from ..i18n import tr
from ..services import svc
from . import SETTINGS, WORK

router = APIRouter()


def _error(e: ToolError) -> JSONResponse:
    return JSONResponse({"error": tr(str(e))}, status_code=422)


@router.post("/api/receipt/reagents", dependencies=WORK)
async def api_receipt_reagents(body: dict = Body(default={})):
    """Where each protocol item's reagent is: ``{items: [{tool_id, params, reagent}]}`` → ``{items: [{query, places}]}``
    (``reagent``: a number or name typed in the window instead of the one the tool's label names)."""
    items = [it if isinstance(it, dict) else {} for it in (body.get("items") or [])[:100]]

    def look() -> list:
        queries = [receipt.reagent_queries(it, svc.registry) for it in items]
        found = svc.modules.find_reagents(sorted({q for qs in queries for q in qs})) if svc.modules else {}
        return [{"query": ", ".join(qs), "places": [p for q in qs for p in found.get(q, [])][:4]} for qs in queries]

    return {"items": await asyncio.to_thread(look),
            "inventory": bool(svc.modules and any(m.module.hooks.find_reagents for m in svc.modules.loaded.values()))}


@router.post("/api/receipt/preview.png", dependencies=WORK)
async def api_receipt_preview(body: dict = Body(default={})):
    """The receipt as it will print, enlarged so each dot shows."""
    def draw() -> bytes:
        return receipt.preview_png(receipt.render(receipt.build(body, svc.registry, tr), svc.receipt_printer.settings().dots))

    try:
        png = await asyncio.to_thread(draw)
    except ToolError as e:
        return _error(e)
    return Response(png, media_type="image/png", headers={"Cache-Control": "no-store"})


@router.post("/api/receipt/print", dependencies=WORK)
async def api_receipt_print(body: dict = Body(default={})):
    try:
        if not role.can("printer"):  # a client: the lab's server prints, on the lab's printer
            message = await asyncio.to_thread(svc.sync_client.print_receipt, body)
        else:
            message = await asyncio.to_thread(svc.print_receipt, body)
    except ToolError as e:
        return _error(e)
    return {"message": tr(message)}


@router.get("/api/receipt/printer")
def api_receipt_printer():
    return svc.receipt_printer.info()


@router.post("/api/receipt/printer", dependencies=SETTINGS)
def api_receipt_printer_save(body: dict = Body(default={})):
    try:
        svc.receipt_printer.update(body)
    except ToolError as e:
        return _error(e)
    return svc.receipt_printer.info()


@router.post("/api/receipt/printer/check", dependencies=SETTINGS)
async def api_receipt_printer_check():
    try:
        return {"message": tr(await asyncio.to_thread(svc.receipt_printer.check))}
    except ToolError as e:
        return _error(e)


@router.post("/api/receipt/printer/ports", dependencies=SETTINGS)
async def api_receipt_printer_ports():
    """The USB serial ports of this computer (Settings → Exports & printing offers them)."""
    return {"ports": await asyncio.to_thread(receipt.usb_ports)}
