"""The lab's setup: a lab file applied once, whether this server is set up, and the way back.

A **lab file** (``labs/<name>.toml``, format 1) describes a lab: its name and language, tool sources, which modules
are on and each module's own settings, how long results are kept, the storage and backup folders, the label printer,
updates, and tools' own settings. It never holds a token or a password.

Applying it writes every value **where the Settings page keeps it** (``lab_settings.json``, ``tool_sources.json``,
``label_printer.json``, each module's own settings…); after that the pages are where things change. What isn't in the
file isn't changed. Before anything is written, :meth:`LabSetup.plan` lists each setting as old → new, so applying a
file again (to test it, or on a second computer) shows what it would do first. A setting given in config.toml (or as
a ``MISTER_PLIS_*`` variable) on this machine wins and is left alone.

A module's ``[module.<id>]`` table is handed to that module (``Module.configure``, mister_plis/modules.py), and a
tool's ``[tool.<tool id>]`` table goes through mister_plis/toolsettings.py, as if set on Settings → Tools. When the
module or the tool isn't loaded yet (turned on by this same file, say), its table waits in ``lab.json`` and is applied
when it is.

``<data>/lab.json`` (docs/FORMATS.md)::

    {"format": 1, "state": "set_up" | "skipped", "at": …, "by": "…", "from": "labs/x.toml" | "page" | "migrated",
     "modules": ["…"],                                  # only when the lab chose which modules are on
     "pending": {"module": {id: {...}}, "tool": {id: {...}}}}

No file: the server isn't set up yet, and the pages lead to the setup page (``/setup``).

This module plans and applies (:class:`LabSetup`); reading and writing a lab file is in mister_plis/labfile.py, the
state in mister_plis/labstate.py, the repositories' check in mister_plis/labreach.py. Their names are offered here too.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable

from .config import HOME, ROOT, settings  # noqa: F401  (offered here as before)
from .errors import ToolError
# the parts of the lab's setup, each in a module of its own; their names are still offered here
from .labfile import (BASE, BRANCH, FORMAT, ID, LABS_DIR, MAX_FILE, RETIRED, SECTIONS, SOURCE_KEYS,  # noqa: F401
                      SOURCE_NAME, LabFileError, _local_path, _read_logo, dumps, lab_files, normalize, parse, read_source)
from .labreach import _owner, check_access, reach, repositories  # noqa: F401
from .labstate import (EXISTING, LEGACY_LOGO, STATE_FILE, _read_json, ensure_instance, is_new, migrate,  # noqa: F401
                       old_logo, read_state, state_file, write_state)


# ---- planning and applying -----------------------------------------------------------------------------------------

def _shown(v) -> Any:
    return "" if v is None else v


def _update_settings() -> dict:
    from . import updates

    return updates.update_settings()


def _picture(data_url: str) -> str:
    """How a plan shows a picture (the labels' logo)."""
    return "a picture" if data_url else "none"


class LabSetup:
    """Plans and applies a lab on this server, and exports its settings as a lab file. The base's services are
    passed in (mister_plis/app.py), so this never names a module."""

    def __init__(self, data_path: Path, *, backups, printer, toolsources, modules, registry, jobs_count: Callable[[], int],
                 updater, storage, receipt_printer=None):
        self.data_path = data_path
        self.receipt_printer = receipt_printer
        self.backups, self.printer, self.toolsources = backups, printer, toolsources
        self.modules, self.registry, self.jobs_count = modules, registry, jobs_count
        self.updater, self.storage = updater, storage

    # ---- state ----
    def state(self) -> dict:
        d = read_state(self.data_path)
        status = d.get("state") if d.get("state") in ("set_up", "skipped") else "new"
        return {"status": status, "at": d.get("at"), "by": d.get("by", ""), "from": d.get("from", ""),
                "pending": d.get("pending") or {}, "instance": d.get("instance") or {}}

    def is_new(self) -> bool:
        return self.state()["status"] == "new"

    def skip(self, who: str = "") -> dict:
        d = read_state(self.data_path)
        if d.get("state") != "set_up":
            write_state({**{k: v for k, v in d.items() if k != "format"}, "state": "skipped", "at": time.time(), "by": who},
                        self.data_path)
        return self.state()

    def _pending(self, kind: str, ident: str, table: dict | None) -> None:
        d = read_state(self.data_path)
        p = d.get("pending") if isinstance(d.get("pending"), dict) else {}
        group = dict(p.get(kind) or {})
        if table is None:
            group.pop(ident, None)
        else:
            group[ident] = {**group.get(ident, {}), **table}
        p = {**p, kind: group}
        p = {k: v for k, v in p.items() if v}
        write_state({**{k: v for k, v in d.items() if k not in ("format", "pending")}, **({"pending": p} if p else {})},
                    self.data_path)

    # ---- the rows of a plan ----
    @staticmethod
    def _row(section: str, key: str, label: str, old, new, status: str = "", note: str = "", restart: bool = False) -> dict:
        status = status or ("same" if old == new else "change")
        return {"section": section, "key": key, "label": label, "old": _shown(old), "new": _shown(new), "status": status,
                "note": note, "restart": restart and status == "change"}

    def _base_items(self, lab: dict):
        """(row, apply) for each base setting the lab has; apply is None when there is nothing to do."""
        from dataclasses import asdict

        from .backup import DEFAULT_MAX_UPLOAD_MB

        cur = self.backups.settings()
        here = "set in config.toml on this machine, which wins"
        for key, new in lab.get("lab", {}).items():
            label = BASE["lab"][key][0]
            if key == "name":
                yield self._row("lab", key, label, cur.lab_name, new), lambda v=new: self.backups.set_lab_name(v)
            else:
                yield self._row("lab", key, label, cur.language, new), lambda v=new: self.backups.set_language(v)
        jobs = lab.get("jobs", {})
        for key, cfg in (("keep_days", "job_retention_days"), ("keep_uploads_days", "upload_retention_days")):
            if key in jobs:
                label, stored = BASE["jobs"][key][0], getattr(cur, key)
                old = stored or getattr(settings, cfg)
                if cfg in settings.explicit:
                    yield self._row("jobs", key, label, old, jobs[key], "skip" if old != jobs[key] else "same", here), None
                else:
                    yield (self._row("jobs", key, label, old, jobs[key]),
                           lambda k=key, v=jobs[key]: self.backups.set_keep_days(**{k: v}))
        if "max_upload_mb" in jobs:
            yield (self._row("jobs", "max_upload_mb", BASE["jobs"]["max_upload_mb"][0],
                             cur.max_upload_mb or DEFAULT_MAX_UPLOAD_MB, jobs["max_upload_mb"]),
                   lambda v=jobs["max_upload_mb"]: self.backups.set_max_upload_mb(v))
        if "storage_folder" in jobs:
            yield from self._storage_item(jobs["storage_folder"])
        backup = lab.get("backup", {})
        if "folder" in backup:
            new = backup["folder"]
            folder = str(Path(new).expanduser()) if new else ""
            row = self._row("backup", "folder", BASE["backup"]["folder"][0], cur.backup_dir, folder)
            if row["status"] == "change":
                try:
                    self.backups.check_folder(folder)
                except ToolError as e:
                    row.update(status="error", note=str(e))
            yield row, lambda f=folder: self.backups.update(f, self.backups.settings().backup_after_days)
        if "after_days" in backup:
            yield (self._row("backup", "after_days", BASE["backup"]["after_days"][0], cur.backup_after_days, backup["after_days"]),
                   lambda v=backup["after_days"]: self.backups.set_after_days(v))
        printer = asdict(self.printer.settings()) | {"logo": self.printer.logo_data()}
        for key, new in lab.get("label_printer", {}).items():
            row = self._row("label_printer", key, BASE["label_printer"][key][0], printer.get(key), new)
            if key == "logo":  # a picture: say so, rather than show its data
                row.update(old=_picture(printer["logo"]), new=_picture(new))
            yield row, lambda k=key, v=new: self.printer.update({k: v})
        if self.receipt_printer is not None:
            receipt = asdict(self.receipt_printer.settings())
            for key, new in lab.get("receipt_printer", {}).items():
                yield (self._row("receipt_printer", key, BASE["receipt_printer"][key][0], receipt.get(key), new),
                       lambda k=key, v=new: self.receipt_printer.update({k: v}))
        tools = lab.get("tools", {})
        if "bundled_off" in tools:
            yield (self._row("tools", "bundled_off", BASE["tools"]["bundled_off"][0], ", ".join(self.toolsources.bundled_off()),
                             ", ".join(tools["bundled_off"]), restart=True),
                   lambda v=tools["bundled_off"]: self.toolsources.set_bundled_off(v))
        if "catalogue" in tools:
            yield (self._row("tools", "catalogue", BASE["tools"]["catalogue"][0], self.toolsources.catalogue(), tools["catalogue"]),
                   lambda v=tools["catalogue"]: self.toolsources.set_catalogue(v))
        if "on_server" in tools:
            yield (self._row("tools", "on_server", BASE["tools"]["on_server"][0], ", ".join(self.toolsources.on_server()),
                             ", ".join(tools["on_server"])),
                   lambda v=tools["on_server"]: self.toolsources.set_on_server(v))
        if "auto" in lab.get("updates", {}):
            new = lab["updates"]["auto"]
            yield (self._row("updates", "auto", BASE["updates"]["auto"][0], self.updater.auto_settings()["mode"], new),
                   lambda v=new: self.updater.set_auto(v))
        from . import updates

        cfg = updates.update_settings()
        for key in ("channel", "feed"):
            if key in lab.get("updates", {}):
                new = lab["updates"][key]
                yield (self._row("updates", key, BASE["updates"][key][0], cfg[key], new),
                       lambda k=key, v=new: updates.set_update_settings(**{k: v}))
        if "modules" in lab:
            on = lab["modules"]["on"]
            current = settings.enabled_modules()
            old = "all" if current is None else current
            label = "Modules that are on"
            unknown = [m for m in (on if isinstance(on, list) else []) if m not in self.modules.available()]
            if unknown:
                yield self._row("modules", "on", label, old, on, "error", "no such module here: " + ", ".join(unknown)), None
            elif "modules" in settings.explicit:
                yield self._row("modules", "on", label, old, on, "skip" if old != on else "same", here), None
            else:
                yield (self._row("modules", "on", label, old, on, restart=True),
                       lambda v=on: self._set_modules(None if v == "all" else v))

    def _set_modules(self, on: list | None) -> None:
        d = {k: v for k, v in read_state(self.data_path).items() if k not in ("format", "modules")}
        write_state({**d, **({"modules": on} if on is not None else {})}, self.data_path)

    def _storage_item(self, new: str):
        label = BASE["jobs"]["storage_folder"][0]
        old = str(settings.storage_path)
        folder = str(Path(new).expanduser()) if new else str(settings.data_path)
        if Path(folder).resolve() == Path(old).resolve():
            yield self._row("jobs", "storage_folder", label, old, folder, "same"), None
            return
        if self.jobs_count():
            yield self._row("jobs", "storage_folder", label, old, folder, "skip",
                            "there are jobs here already: change it on Settings → Jobs & backup, which moves them"), None
            return
        row = self._row("jobs", "storage_folder", label, old, folder, restart=True)
        try:
            self.storage.check_folder(folder, self.backups.settings().backup_dir)
        except ToolError as e:
            row.update(status="error", note=str(e), restart=False)
        yield row, lambda: self.storage.choose(folder, False, False, self.backups.settings().backup_dir, "lab file")

    def _source_items(self, lab: dict):
        current = {s["name"]: s for s in self.toolsources.sources()}
        for s in lab.get("tool_sources", []):
            name = s["name"]
            label = f"Tool source “{name}”"
            new = f"{s['url']} ({s['branch']})" + (", trusted" if s["trusted"] else "")
            have = current.get(name)
            if have is None:
                note = "" if s["trusted"] else "not trusted: added turned off and pinned, to be reviewed on Settings → Tools"
                yield (self._row("tool_sources", name, label, None, new, "change", note, restart=True),
                       lambda s=s: self.toolsources.configure(s))
                continue
            old = f"{have['url']} ({have['branch']})" + (", trusted" if have.get("trusted") else "")
            if have["url"].rstrip("/").removesuffix(".git") != s["url"].rstrip("/").removesuffix(".git"):
                yield self._row("tool_sources", name, label, old, new, "error",
                                "another repository has this name here: remove it on Settings → Tools first"), None
            else:
                yield self._row("tool_sources", name, label, old, new, restart=True), lambda s=s: self.toolsources.configure(s)

    def _module_rows(self, lab: dict, apply: bool, who: str) -> list[dict]:
        rows = []
        for mid, table in lab.get("module", {}).items():
            section = f"module.{mid}"
            if mid not in self.modules.available():
                rows.append(self._row(section, "", f"Module “{mid}”", None, None, "error", "there is no such module here"))
                continue
            if self.modules.can_configure(mid):
                try:
                    rows += [{**self._row(section, r["key"], r.get("label") or r["key"], r.get("old"), r.get("new"),
                                          r.get("status", ""), r.get("note", ""), r.get("restart", False))}
                             for r in self.modules.configure(mid, table, apply, who)]
                except ToolError as e:
                    rows.append(self._row(section, "", f"Module “{mid}”", None, None, "error", str(e)))
                continue
            loaded_later = mid not in self.modules.loaded  # turned on by this file, say
            note = ("applied when the module is loaded (after a restart)" if loaded_later
                    else "this module takes no settings from a lab file")
            rows += [self._row(section, k, k, None, v, "later" if loaded_later else "error", note) for k, v in table.items()]
            if apply and loaded_later:
                self._pending("module", mid, table)
        return rows

    def _tool_rows(self, lab: dict, apply: bool, who: str) -> list[dict]:
        from . import toolsettings
        from .i18n import tr

        rows = []
        for tid, table in lab.get("tool", {}).items():
            section = f"tool.{tid}"
            tool = self.registry.get(tid) if self.registry else None
            if tool is None or not getattr(tool, "settings", None):
                rows += [self._row(section, k, k, None, v, "later", "applied when this tool is here (after the tool sources are fetched)")
                         for k, v in table.items()]
                if apply:
                    self._pending("tool", tid, table)
                continue
            known = {i.name: i for i in tool.settings}
            have = toolsettings.values(tool)
            for k, v in table.items():
                if k not in known:
                    rows.append(self._row(section, k, k, None, v, "error", f"{tr(tool.name)} has no such setting"))
                    continue
                label = f"{tr(tool.name)}: {tr(known[k].label)}"
                try:
                    v = known[k].parse(v, toolsettings._no_files)
                    rows.append(self._row(section, k, label, have.get(k), v))
                except (ToolError, ValueError, TypeError) as e:
                    rows.append(self._row(section, k, label, have.get(k), v, "error", str(e)))
            changes = {r["key"]: table[r["key"]] for r in rows if r["section"] == section and r["status"] == "change"}
            if apply and changes:
                try:
                    toolsettings.save(tool, {**toolsettings.saved(tid), **changes}, who)
                    for r in rows:
                        if r["section"] == section and r["status"] == "change":
                            r["status"] = "done"
                except ToolError as e:
                    for r in rows:
                        if r["section"] == section and r["status"] == "change":
                            r.update(status="error", note=str(e))
        return rows

    def plan(self, lab: dict) -> list[dict]:
        """What applying ``lab`` would change, setting by setting (status: change, same, skip, later or error)."""
        rows = [row for row, _ in self._base_items(lab)] + [row for row, _ in self._source_items(lab)]
        return rows + self._module_rows(lab, False, "") + self._tool_rows(lab, False, "")

    def apply(self, lab: dict, who: str = "", source: str = "page") -> dict:
        """Apply ``lab``: each setting on its own (one that can't be set is reported, the rest still are).
        Returns {"rows": [...], "restart": bool}; a row's status is done, same, skip, later or error."""
        rows = []
        for items in (self._base_items(lab), self._source_items(lab)):
            for row, fn in items:
                if row["status"] == "change" and fn is not None:
                    try:
                        fn()
                        row["status"] = "done"
                    except (ToolError, ValueError, OSError) as e:
                        row.update(status="error", note=str(e), restart=False)
                rows.append(row)
        rows += self._module_rows(lab, True, who)
        rows += self._tool_rows(lab, True, who)
        d = {k: v for k, v in read_state(self.data_path).items() if k != "format"}
        write_state({**d, "state": "set_up", "at": time.time(), "by": who, "from": source}, self.data_path)
        restart = any(r.get("restart") for r in rows) or any(r["status"] == "later" and r["section"].startswith("module.")
                                                              for r in rows)
        return {"rows": rows, "restart": restart}

    # ---- what waits for a module or a tool ----
    def apply_pending_modules(self) -> None:
        for mid, table in dict(self.state()["pending"].get("module") or {}).items():
            if mid in self.modules.loaded and self.modules.can_configure(mid):
                try:
                    rows = self.modules.configure(mid, table, True, "lab file")
                    bad = [r for r in rows if r.get("status") == "error"]
                    for r in bad:
                        print(f"lab file: [module.{mid}] {r.get('key')}: {r.get('note')}", flush=True)
                except ToolError as e:
                    print(f"lab file: [module.{mid}]: {e}", flush=True)
                self._pending("module", mid, None)

    def apply_pending_tools(self) -> None:
        for tid, table in dict(self.state()["pending"].get("tool") or {}).items():
            tool = self.registry.get(tid)
            if tool is not None and getattr(tool, "settings", None):
                for r in self._tool_rows({"tool": {tid: table}}, True, "lab file"):
                    if r["status"] == "error":
                        print(f"lab file: [tool.{tid}] {r['key']}: {r['note']}", flush=True)
                self._pending("tool", tid, None)

    # ---- the way back: this server's settings as a lab ----
    def current(self) -> dict:
        from dataclasses import asdict

        from .backup import DEFAULT_MAX_UPLOAD_MB

        from . import toolsettings

        cur = self.backups.settings()
        on = settings.enabled_modules()
        printer = asdict(self.printer.settings()) | {"logo": self.printer.logo_data()}
        lab = {
            # a lab file's name is 60 characters at most; a longer one in config.toml must not stop the setup page
            "lab": {"name": " ".join(str(cur.lab_name or self.backups.lab).split())[:60].rstrip(), "language": cur.language},
            "tool_sources": [{"name": s["name"], "url": s["url"], "branch": s["branch"], "trusted": bool(s.get("trusted"))}
                             for s in self.toolsources.sources()],
            "modules": {"on": "all" if on is None else on},
            "tools": {"bundled_off": self.toolsources.bundled_off(), "catalogue": self.toolsources.catalogue(),
                      "on_server": self.toolsources.on_server()},
            "module": {mid: t for mid, t in self.modules.lab_settings().items() if t},
            "jobs": {"keep_days": cur.keep_days or settings.job_retention_days,
                     "keep_uploads_days": cur.keep_uploads_days or settings.upload_retention_days,
                     "max_upload_mb": cur.max_upload_mb or DEFAULT_MAX_UPLOAD_MB,
                     "storage_folder": "" if settings.storage_path == settings.data_path else str(settings.storage_path)},
            "backup": {"folder": cur.backup_dir, "after_days": cur.backup_after_days},
            "label_printer": {k: printer[k] for k in BASE["label_printer"] if k in printer},
            **({"receipt_printer": asdict(self.receipt_printer.settings())} if self.receipt_printer is not None else {}),
            "updates": {"auto": self.updater.auto_settings()["mode"], **_update_settings()},
        }
        tools = {}
        for t in (self.registry.tools.values() if self.registry else []):
            if getattr(t, "settings", None) and toolsettings.saved(t.id):
                tools[t.id] = {k: v for k, v in toolsettings.values(t).items() if v not in (None, "")}
        if tools:
            lab["tool"] = tools
        return normalize(lab)[0]
