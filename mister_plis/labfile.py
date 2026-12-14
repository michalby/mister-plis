"""A lab file (``labs/<name>.toml``, format 1): reading one (:func:`parse`, :func:`normalize`, :func:`read_source`,
:func:`lab_files`) and writing one (:func:`dumps`). What it holds and how it is applied: mister_plis/labsetup.py, which
still offers these names."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from typing import Any, Callable

from .config import HOME, ROOT
from .errors import ToolError

FORMAT = 1
LABS_DIR = ROOT / "labs"
MAX_FILE = 1_000_000
ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")



class LabFileError(ToolError):
    """What is wrong with a lab file (every problem, one per line)."""


# ---- reading a lab file ------------------------------------------------------------------------------------------

def _text(limit: int):
    def check(v):
        if not isinstance(v, str):
            raise ValueError("should be text in quotes")
        v = " ".join(v.split()) if limit <= 200 else v.strip()
        if len(v) > limit:
            raise ValueError(f"{limit} characters at most")
        return v
    return check


def _folder(v):
    if not isinstance(v, str):
        raise ValueError("should be a folder's path in quotes")
    v = v.strip()
    if v and not (v.startswith("/") or v.startswith("~") or re.match(r"^[A-Za-z]:[\\/]", v)):
        raise ValueError("give the full path (it may start with ~)")
    return v


def _int(lo: int, hi: int):
    def check(v):
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
            raise ValueError(f"should be a whole number from {lo} to {hi}")
        return v
    return check


def _choice(*options):
    def check(v):
        if isinstance(v, float) and v.is_integer():
            v = int(v)
        if v not in options or isinstance(v, bool) and not any(isinstance(o, bool) for o in options):
            raise ValueError("should be one of " + ", ".join(json.dumps(o) for o in options))
        return v
    return check


def _bool(v):
    if not isinstance(v, bool):
        raise ValueError("should be true or false")
    return v


def _names(v) -> list[str]:
    if not isinstance(v, list) or not all(isinstance(x, str) and SOURCE_NAME.match(x) for x in v):
        raise ValueError('should be a list of tool source names, e.g. ["basic"]')
    return sorted(set(v))


def _tool_ids(v) -> list[str]:
    from .toolsources import TOOL_ID

    if not isinstance(v, list) or not all(isinstance(x, str) and TOOL_ID.match(x) for x in v):
        raise ValueError('should be a list of tool ids, e.g. ["blender-render"]')
    return sorted(set(v))


def _feed(v) -> str:
    if not isinstance(v, str) or (v.strip() and not v.strip().startswith(("https://", "file://"))):  # as Settings takes
        raise ValueError("should be an https:// or file:// address, or empty")
    return v.strip()


def _logo(v) -> str:
    """The labels' logo: "" (none) or the picture itself as a data: address (a file next to the lab file is read into
    one by :func:`parse`)."""
    from .labels import logo_data_url, logo_from_data_url

    if not isinstance(v, str):
        raise ValueError("should be a picture's file name, or empty for none")
    if not v.strip():
        return ""
    if not v.strip().startswith("data:"):
        raise ValueError(f"couldn't read the picture {v!r} (a file next to the lab file, or an https:// address)")
    try:
        return logo_data_url(logo_from_data_url(v))
    except ToolError as e:
        raise ValueError(str(e)) from None


# section → key → (label shown on the page, check)
BASE: dict[str, dict[str, tuple[str, Callable]]] = {
    "lab": {
        "name": ("The lab's name", _text(60)),
        "language": ("Language for new browsers", _choice("", "en", "pl")),
    },
    "jobs": {
        "keep_days": ("Keep results for (days)", _int(1, 3650)),
        "keep_uploads_days": ("Keep uploads for (days)", _int(1, 3650)),
        "max_upload_mb": ("Largest upload (MB)", _int(1, 1024 * 1024)),
        "storage_folder": ("Storage folder", _folder),
    },
    "backup": {
        "folder": ("Backup folder", _folder),
        "after_days": ("Back up after (days)", _choice(0, 1, 3, 7)),
    },
    "label_printer": {
        "address": ("Label printer's address", _text(200)),
        "tape_mm": ("Label tape (mm)", _choice(9, 12, 18, 24)),
        "hires": ("Label printer: high resolution", _bool),
        "half_cut": ("Label printer: half cut", _bool),
        "auto_cut": ("Label printer: auto cut", _bool),
        "chain": ("Label printer: chain printing", _bool),
        "logo": ("Logo on the labels", _logo),
    },
    "receipt_printer": {
        "connection": ("Receipt printer: connection", _choice("", "network", "usb")),
        "address": ("Receipt printer's address", _text(200)),
        "usb_port": ("Receipt printer: USB port", _text(200)),
        "paper_mm": ("Receipt paper (mm)", _choice(58, 80)),
        "darkness": ("Receipt printer: darkness", _int(-50, 50)),
        "speed": ("Receipt printer: speed", _choice(0, 1, 2, 3)),
    },
    "updates": {
        "auto": ("Update by itself", _choice("off", "night")),
        "channel": ("Release channel", _choice("beta", "stable")),
        "feed": ("Release feed", lambda v: _feed(v)),
    },
    "tools": {
        "bundled_off": ("Tool sources that come with MISTER PLIS, switched off", lambda v: _names(v)),
        "catalogue": ("Tool catalogue", lambda v: _feed(v)),
        "on_server": ("Tools clients send to the server", lambda v: _tool_ids(v)),
    },
}
# Settings lab files once had that this version no longer takes: an older lab file still loads, with a note
RETIRED = {
    "server": "[server] names is no longer a lab setting (0.19.0) — ignored. The server answers to its IP addresses "
              "and its own names by itself; a name only a proxy gives it goes into server_names in config.toml "
              "(or MISTER_PLIS_SERVER_NAMES).",
    "services": "[services] is no longer a lab setting (0.19.0) — ignored. Set the local model's address in the "
                "inventory's own settings (Settings → Reagents & consumables) if it uses one.",
}
SECTIONS = ("lab_file", *BASE, "tool_sources", "modules", "module", "tool")
SOURCE_KEYS = {"name", "url", "branch", "trusted"}
SOURCE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,30}$")
BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")


def parse(text: str, where: str = "") -> tuple[dict, list[str]]:
    """A lab file's text → (the lab, warnings). The lab has the file's shape, checked and tidied; a section or key
    the file leaves out is left out. Raises :class:`LabFileError` listing every problem. ``where``: where the file
    was read (:func:`read_source`), so the files it names (the labels' logo) are found next to it."""
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise LabFileError(f"This isn't a valid lab file (TOML): {e}") from None
    extra = _read_logo(raw, where)
    lab, warnings = normalize(raw)
    return lab, extra + warnings


def _read_logo(raw: dict, where: str) -> list[str]:
    """``[label_printer] logo = "<file>"`` → the picture itself (a data: address), read next to the lab file or from an
    https:// address. A picture that can't be found is left out, with a warning (the rest of the file still applies)."""
    from .labels import LOGO_MAX, check_logo, logo_data_url

    lp = raw.get("label_printer")
    ref = lp.get("logo") if isinstance(lp, dict) else None
    if not isinstance(ref, str) or not ref.strip() or ref.strip().startswith("data:"):
        return []
    ref = ref.strip()
    try:
        if ref.startswith("https://") or where.startswith("https://"):
            import urllib.parse
            import urllib.request

            url = ref if ref.startswith("https://") else urllib.parse.urljoin(
                re.sub(r"^https://github\.com/([^/]+)/([^/]+)/blob/", r"https://raw.githubusercontent.com/\1/\2/", where), ref)
            if not url.startswith("https://"):
                raise ToolError("not an https:// address")
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "MISTER PLIS"}), timeout=30) as r:
                data = r.read(LOGO_MAX + 1)
        else:
            p = Path(ref).expanduser()
            if not p.is_absolute():
                if not where or re.match(r"^[a-z]+://", where):
                    raise ToolError("the lab file was given without its folder")
                p = _local_path(where).parent / p
            data = p.read_bytes()
        lp["logo"] = logo_data_url(check_logo(data))
        return []
    except (OSError, ToolError) as e:
        del lp["logo"]
        why = e.strerror if isinstance(e, OSError) and e.strerror else str(e)
        return [f"[label_printer] logo: couldn't read the picture {ref!r} ({why}) — left out; choose it on "
                "Settings → Exports & printing."]


def _local_path(where: str) -> Path:
    """A lab file's path as :func:`read_source` finds it: relative ones in the code folder, then the instance's."""
    p = Path(where).expanduser()
    if not p.is_absolute():
        p = ROOT / p if (ROOT / p).exists() or not (HOME / p).exists() else HOME / p
    return p


def normalize(raw: dict) -> tuple[dict, list[str]]:
    """The same checks for a lab already read (from TOML, or as JSON from the setup page)."""
    problems: list[str] = []
    warnings: list[str] = []
    lab: dict[str, Any] = {}
    if not isinstance(raw, dict):
        raise LabFileError("This isn't a lab file.")
    head = raw.get("lab_file", {})
    fmt = head.get("format", FORMAT) if isinstance(head, dict) else FORMAT
    if not isinstance(fmt, int) or fmt < 1:
        problems.append("[lab_file] format: should be 1")
    elif fmt > FORMAT:
        raise LabFileError(f"This lab file is format {fmt}; this MISTER PLIS reads format {FORMAT}. Update MISTER PLIS first.")
    for section, value in raw.items():
        if section in RETIRED:
            if value:
                warnings.append(RETIRED[section])
        elif section not in SECTIONS:
            warnings.append(f"[{section}] is not a part of a lab file — ignored.")
        elif section in BASE:
            if not isinstance(value, dict):
                problems.append(f"[{section}] should be a table")
                continue
            out = {}
            for key, v in value.items():
                spec = BASE[section].get(key)
                if spec is None:
                    warnings.append(f"[{section}] {key} is not a setting — ignored.")
                    continue
                try:
                    out[key] = spec[1](v)
                except ValueError as e:
                    problems.append(f"[{section}] {key}: {e}")
            lab[section] = out
    if "tool_sources" in raw:
        items = raw["tool_sources"]
        if not isinstance(items, list):
            problems.append("[[tool_sources]] should be a list of tables")
        else:
            out, names = [], set()
            for n, s in enumerate(items, 1):
                if not isinstance(s, dict):
                    problems.append(f"tool source {n}: should be a table")
                    continue
                for k in set(s) - SOURCE_KEYS:
                    warnings.append(f"tool source {n}: {k} is not a setting — ignored.")
                url, name = str(s.get("url") or "").strip(), str(s.get("name") or "").strip()
                branch = str(s.get("branch") or "main").strip()
                if not re.match(r"^(https://|file://|git@|/|~)", url):
                    problems.append(f"tool source {n}: url should be a repository's address (https://…)")
                if not SOURCE_NAME.match(name):
                    problems.append(f"tool source {n}: name should be small letters, digits and _ (e.g. lab)")
                elif name in names:
                    problems.append(f"tool source {n}: there is another source named {name}")
                if not BRANCH.match(branch) or ".." in branch:
                    problems.append(f"tool source {n}: {branch!r} is not a branch name")
                if "trusted" in s and not isinstance(s["trusted"], bool):
                    problems.append(f"tool source {n}: trusted should be true or false")
                names.add(name)
                out.append({"name": name, "url": url, "branch": branch, "trusted": s.get("trusted") is True})
            lab["tool_sources"] = out
    if "modules" in raw:
        m = raw["modules"]
        on = m.get("on") if isinstance(m, dict) else None
        if not isinstance(m, dict) or "on" not in m:
            problems.append('[modules] on: should be "all" or a list of module names, e.g. ["one", "two"]')
        elif on == "all":
            lab["modules"] = {"on": "all"}
        elif isinstance(on, list) and all(isinstance(x, str) and ID.match(x) for x in on):
            lab["modules"] = {"on": list(dict.fromkeys(on))}
        else:
            problems.append('[modules] on: should be "all" or a list of module names')
    for section in ("module", "tool"):
        if section in raw:
            tables = raw[section]
            if not isinstance(tables, dict) or not all(isinstance(v, dict) for v in tables.values()):
                problems.append(f"[{section}.<id>] should be tables")
                continue
            bad = [k for k in tables if not ID.match(k)]
            problems += [f"[{section}.{k}]: not a name" for k in bad]
            lab[section] = {k: dict(v) for k, v in tables.items() if k not in bad}
    if problems:
        raise LabFileError("\n".join(problems))
    return lab, warnings


def read_source(where: str) -> tuple[str, str]:
    """A lab file's text from a path or an https:// address → (text, what it was). A relative path is looked for in
    the code folder (the lab files that come with it, ``labs/``), then in the instance's folder. A github.com page of
    a file is read as the raw file."""
    where = (where or "").strip()
    if not where:
        raise ToolError("Give a lab file: a path or an https:// address.")
    if where.startswith("https://"):
        import urllib.request

        url = re.sub(r"^https://github\.com/([^/]+)/([^/]+)/blob/", r"https://raw.githubusercontent.com/\1/\2/", where)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "MISTER PLIS"}), timeout=30) as r:
                data = r.read(MAX_FILE + 1)
        except OSError as e:
            raise ToolError(f"Couldn't read {where}: {e}") from None
        if len(data) > MAX_FILE:
            raise ToolError("That file is too large to be a lab file.")
        return data.decode("utf-8", "replace"), where
    if re.match(r"^[a-z]+://", where):
        raise ToolError("A lab file's address must start with https://.")
    p = _local_path(where)
    try:
        if p.stat().st_size > MAX_FILE:
            raise ToolError("That file is too large to be a lab file.")
        return p.read_text(encoding="utf-8"), where
    except OSError as e:
        raise ToolError(f"Couldn't read {where}: {e.strerror or e}") from None


def lab_files() -> list[dict]:
    """The lab files for the setup page's list: those that come with the code (``labs/*.toml``, ``"where": "code"``),
    then the instance's own (``<home>/labs/*.toml``, ``"where": "instance"``; given by their full path) when the
    instance lives apart from the code."""
    out = []
    folders = [(LABS_DIR, "code")]
    if HOME != ROOT.resolve():
        folders.append((HOME / "labs", "instance"))
    for folder, where in folders:
        for p in sorted(folder.glob("*.toml")) if folder.is_dir() else []:
            try:
                lab, _ = parse(p.read_text(encoding="utf-8"))
                name = lab.get("lab", {}).get("name", "")
            except (OSError, ToolError):
                name = ""
            path = p.relative_to(ROOT).as_posix() if where == "code" else str(p)
            out.append({"path": path, "name": name, "where": where})
    return out


# ---- writing a lab file -------------------------------------------------------------------------------------------

def _key(k: str) -> str:
    return k if re.fullmatch(r"[A-Za-z0-9_-]+", k) else json.dumps(k, ensure_ascii=False)


def _value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_value(x) for x in v) + "]"
    if v is None:
        return '""'
    return json.dumps(str(v), ensure_ascii=False)


def dumps(lab: dict, header: str = "") -> str:
    """A lab (as :func:`normalize` returns it) as the text of a lab file."""
    lines = [f"# {line}" if line else "#" for line in header.splitlines()]
    if lines:
        lines.append("")

    def table(name: str, d: dict) -> None:
        simple = {k: v for k, v in d.items() if not isinstance(v, dict)}
        lines.append(f"[{name}]")
        lines.extend(f"{_key(k)} = {_value(v)}" for k, v in simple.items())
        lines.append("")

    table("lab_file", {"format": FORMAT})
    for section in ("lab",):
        if section in lab:
            table(section, lab[section])
    for s in lab.get("tool_sources", []):
        lines.append("[[tool_sources]]")
        lines.extend(f"{k} = {_value(s[k])}" for k in ("name", "url", "branch", "trusted") if k in s)
        lines.append("")
    if "modules" in lab:
        table("modules", lab["modules"])
    for mid, t in lab.get("module", {}).items():
        table(f"module.{_key(mid)}", t)
    for section in ("tools", "jobs", "backup", "label_printer", "receipt_printer", "updates"):
        if section in lab:
            table(section, lab[section])
    for tid, t in lab.get("tool", {}).items():
        table(f"tool.{_key(tid)}", t)
    return "\n".join(lines).rstrip() + "\n"
