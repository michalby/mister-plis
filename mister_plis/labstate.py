"""Whether this server is set up: ``<data>/lab.json`` (the docstring of mister_plis/labsetup.py, which still offers
these names), the instance's id, and what a server from before lab files had."""

from __future__ import annotations

import json
import time
from pathlib import Path

from .config import settings
from .errors import ToolError
from .fileio import write_json_atomic
from .labfile import FORMAT, LABS_DIR, parse, read_source

STATE_FILE = "lab.json"

# What a server that was running before lab files existed has in its data folder (any of these: it counts as set up)
EXISTING = ("tool_sources.json", "tool-sources", "lab_settings.json", "label_printer.json", "storage.json", "people.json",
            "feedback.json", "jobs", "modules", "reagents", "notes", "auto_update.json", "git_branch.json", "tool-settings")


# ---- whether the server is set up ----------------------------------------------------------------------------------

def state_file(data_path: Path | None = None) -> Path:
    return (data_path or settings.data_path) / STATE_FILE


def _read_json(f: Path) -> dict | None:
    """The file's dict; {} when there is no file; None when it is there but can't be read (damaged)."""
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def read_state(data_path: Path | None = None) -> dict:
    """lab.json. A damaged one (a full disk, a copy cut short) never makes a set-up server look new — that would lead
    to the setup page and apply the lab file over the lab's settings: the copy kept before the last change is read
    instead, and without one the server counts as set up (and says so in its log)."""
    f = state_file(data_path)
    d = _read_json(f)
    if d is not None:
        return d
    kept = _read_json(f.with_name(f.name + ".previous"))
    if kept:
        print(f"lab setup: {f} can't be read; using the copy kept before its last change", flush=True)
        return kept
    print(f"lab setup: {f} can't be read; the server stays set up (fix or restore the file)", flush=True)
    return {"state": "set_up", "damaged": True}


def write_state(d: dict, data_path: Path | None = None) -> dict:
    f = state_file(data_path)
    have = _read_json(f)
    if have:  # the last good one is kept beside it (read if this one is ever damaged)
        write_json_atomic(f.with_name(f.name + ".previous"), have)
    write_json_atomic(f, {"format": FORMAT, **d})
    return read_state(data_path)


def is_new(data_path: Path | None = None) -> bool:
    return read_state(data_path).get("state") not in ("set_up", "skipped")


# Before labs chose their own label logo (November 2026), every label carried the picture that came with the code — our
# lab's, since only our lab's servers existed before lab files. Kept only for those servers (old_logo).
LEGACY_LOGO = LABS_DIR / "legacy-label-logo.png"


def old_logo(data_path: Path | None = None) -> bytes | None:
    """The logo a server printed before labs chose their own (labels.Printer.keep_old_logo): the one the lab file it
    was set up from names; for a server older than lab files, the picture that came with the code; else none."""
    source = str(read_state(data_path).get("from") or "")
    if source == "migrated":
        return LEGACY_LOGO.read_bytes() if LEGACY_LOGO.is_file() else None
    if not source or source.startswith("https://") or not source.endswith(".toml"):
        return None
    try:
        text, where = read_source(source)
        lab, _ = parse(text, where)
    except ToolError:
        return None
    logo = lab.get("label_printer", {}).get("logo")
    if not logo:
        return None
    from .labels import logo_from_data_url

    return logo_from_data_url(logo)


def migrate(data_path: Path | None = None) -> bool:
    """Called first thing at every start. A server that was running before lab files existed (no lab.json, but data)
    counts as set up (``"from": "migrated"``), so it carries on as it was; a new one is marked ``"new"`` at once, so the
    folders it makes itself never pass it off as an old one later. Every server gets its id (:func:`ensure_instance`).
    Returns True when it migrated."""
    data = data_path or settings.data_path
    migrated = False
    if not state_file(data).exists():
        if any((data / name).exists() for name in EXISTING):
            write_state({"state": "set_up", "at": time.time(), "by": "", "from": "migrated"}, data)
            migrated = True
        else:
            write_state({"state": "new"}, data)
    ensure_instance(data)
    return migrated


def ensure_instance(data_path: Path | None = None) -> dict:
    """This instance's identity — ``{"id", "created_at"}`` in lab.json, made once. It stays when the instance moves
    (a transfer carries lab.json); a lab file never holds it (a lab file sets a lab up, it isn't an instance)."""
    import uuid

    d = read_state(data_path)
    inst = d.get("instance")
    if isinstance(inst, dict) and isinstance(inst.get("id"), str) and inst["id"]:
        return inst
    inst = {"id": uuid.uuid4().hex, "created_at": time.time()}
    write_state({**{k: v for k, v in d.items() if k != "format"}, "instance": inst}, data_path)
    return inst
