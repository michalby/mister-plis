"""Notifications: what happened that someone may want to hear about — a job finished, a sync, a backup… (docs/ARCHITECTURE.md).

Every event is recorded once, in ``<data>/notifications.json`` (the newest :data:`KEEP` of the last :data:`MAX_AGE`
seconds), with its English text; it is translated when shown. Who sees it is decided when it is read:

- each **kind** (:data:`KINDS`) belongs to a role (the lab's server, a client) and has an audience — the person it is
  about (``owner``), the lab's admins (``admins``), or whoever uses this MISTER PLIS (``everyone``);
- each **viewer** (a signed-in account on the server, the one person of a client, the server's own screen) turns kinds
  on and off (Settings → You; the server's screen on Settings → Server & updates), and deletes what they have read.

How it reaches people: the pages list it (the bell in the sidebar, /notifications) and, on the lab's server, a browser
that allowed it shows it as the computer's own notification (``static/js/app.js``); the server's own screen shows it
through :mod:`mister_plis.desktop`; on a client the MISTER PLIS app asks ``/api/client/notifications`` and shows it as
the computer's notification (docs/CLIENT.md).
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .fileio import write_json_atomic

KEEP = 300  # notifications kept…
MAX_AGE = 30 * 86400  # …for at most 30 days
LONG = 120  # a tool run on a client for this many seconds is announced when it ends (job_here)
FRESH = 3600  # the app (or a browser) shows as the computer's notification only what is newer than this


@dataclass(frozen=True)
class Kind:
    id: str
    label: str  # Settings → You (English; translated when shown)
    hint: dict  # role → what it is about
    audience: str  # "owner", "admins" or "everyone"
    default: bool = True

    @property
    def roles(self) -> tuple[str, ...]:
        return tuple(self.hint)


KINDS: list[Kind] = [
    Kind("job_done", "Your jobs", {"server": "A job you ran finished, or failed."}, "owner"),
    Kind("lab_job_done", "Everyone's jobs", {"server": "Every job the server ran, whoever ran it (your own are under Your jobs)."}, "admins"),
    Kind("job_back", "Jobs back from the lab's server",
         {"client": "A job this computer sent to the lab's server has come back, finished or failed."},
         "everyone"),
    Kind("job_here", "Long jobs on this computer",
         {"client": "A tool that ran on this computer for more than 2 minutes finished or failed (a quick one you watch yourself).",
          "standalone": "A tool that ran on this computer for more than 2 minutes finished or failed (a quick one you watch yourself)."},
         "everyone"),
    Kind("sync_ok", "Syncs that worked",
         {"server": "The lab's data (reagents, notes…) synced with its repository and something changed, or syncing works again.",
          "client": "This computer synced with the lab's server and jobs were sent or received (those not announced already), or syncing works again.",
          "standalone": "The lab's data (the inventory…) synced with GitHub and something changed, or syncing works again."},
         "admins"),
    Kind("sync_failed", "Syncs that failed",
         {"server": "Syncing the lab's data with its repository stopped working.",
          "client": "Syncing with the lab's server stopped working (not while you are simply away from the lab's network).",
          "standalone": "Syncing the lab's data (the inventory…) with GitHub stopped working."},
         "admins"),
    Kind("conflicts", "Changes that need a look",
         {"client": "A change made here that the lab's server didn't take: it waits for your choice on the Lab server page."}, "everyone"),
    Kind("backup_ok", "Backups", {"server": "Results were copied to the backup folder, or backups work again."}, "admins"),
    Kind("backup_failed", "Backups that failed", {"server": "Results couldn't be copied to the backup folder."}, "admins"),
    Kind("update", "Updates", {"server": "The server updated itself at night, or the update failed."}, "admins"),
    Kind("device", "New computers", {"server": "A computer was connected to the lab's server with the MISTER PLIS app."}, "admins"),
    Kind("feedback", "New feedback", {"server": "Someone sent feedback with the glowing button."}, "admins"),
    Kind("disk", "Low disk space", {"server": "The storage or backup folder is almost full (checked every hour, said once a day)."}, "admins"),
]
BY_ID = {k.id: k for k in KINDS}
DESKTOP = "desktop"  # the viewer that is the server's own screen
SHELL = "shell"  # what the client app has been given already


def job_label(job, tool: bool = True) -> str:
    """What a job is, for a person: its title, else its first input file's name (with the tool's name if ``tool``)."""
    first = next((f.get("name") for fs in (getattr(job, "files", None) or {}).values() if isinstance(fs, list)
                  for f in fs if isinstance(f, dict) and f.get("name")), "")
    name = job.tool_name or job.tool_id
    if job.title:
        return f"{name}: {job.title}" if tool else job.title
    if first:
        return f"{name} ({first})" if tool else first
    return name if tool else ""


def job_took(job) -> str:
    """How long it ran ("36 min"), when that was a while: under a minute isn't worth saying."""
    if not (getattr(job, "started", None) and getattr(job, "finished", None)):
        return ""
    s = job.finished - job.started
    if s < 60:
        return ""
    if s < 3600:
        return f"{round(s / 60)} min"
    return f"{int(s // 3600)} h {round(s % 3600 / 60)} min"


@dataclass(frozen=True)
class Viewer:
    """Who reads: ``key`` keeps their choices and what they deleted."""

    key: str
    name: str = ""
    account: str = ""
    admin: bool = False


def kinds_for(role: str, admin: bool = True) -> list[Kind]:
    return [k for k in KINDS if role in k.roles and (admin or k.audience != "admins")]


@dataclass
class Notifications:
    path: Path  # <data>/notifications.json
    role: str = "server"
    canonical: Callable[[str], str] = lambda name: name  # a merged name read as the kept one (Settings → People)
    desktop: Callable[[str, str], object] | None = None  # shows one on the server's own screen (mister_plis/desktop.py)
    translate: Callable[[dict, str | None], tuple[str, str]] | None = None  # (title, body) in a language: set by the app
    language: Callable[[], str] = lambda: ""  # the lab's language: the server's own screen speaks it
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    failing: dict = field(default_factory=dict, repr=False)  # source → its last problem (a failure is said once)

    # ---- the file ----
    def _read(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        d = d if isinstance(d, dict) else {}
        d.setdefault("seq", 0)
        for k in ("prefs", "hidden", "cleared", "read", "delivered"):
            d[k] = d.get(k) if isinstance(d.get(k), dict) else {}
        d["items"] = [i for i in d.get("items") or [] if isinstance(i, dict) and isinstance(i.get("id"), int)]
        return d

    def _write(self, d: dict) -> None:
        now = time.time()
        d["items"] = [i for i in d["items"] if now - float(i.get("at") or 0) < MAX_AGE][-KEEP:]
        alive = {i["id"] for i in d["items"]}
        d["hidden"] = {k: [i for i in v if i in alive] for k, v in d["hidden"].items() if isinstance(v, list)}
        write_json_atomic(self.path, d, indent=None)

    # ---- adding one ----
    def add(self, kind: str, title: str, body: str = "", *, values: dict | None = None, translated: tuple[str, ...] = (),
            about: dict | None = None, level: str = "info", link: str = "", key: str = "", every: float = 0) -> dict | None:
        """Record one (English text; ``{name}`` placeholders filled from ``values`` when shown, the keys in
        ``translated`` translated first). ``about``: ``{"account", "name"}`` of the person it is about (kind
        ``owner``). ``key`` and ``every``: not again within ``every`` seconds of the last one with that key.
        Never raises: a notification must not break what it reports."""
        if kind not in BY_ID:
            raise ValueError(f"unknown notification kind {kind!r}")
        try:
            with self.lock:
                d = self._read()
                now = time.time()
                if key and every and any(i.get("key") == key and now - float(i.get("at") or 0) < every for i in d["items"]):
                    return None
                d["seq"] += 1
                item = {"id": d["seq"], "kind": kind, "at": now, "title": title, "body": body, "values": dict(values or {}),
                        "translated": list(translated), "level": "error" if level == "error" else "info", "link": link}
                if about:
                    item["about"] = {"account": str(about.get("account") or ""), "name": str(about.get("name") or "")}
                if key:
                    item["key"] = key
                d["items"].append(item)
                self._write(d)
        except Exception as e:  # noqa: BLE001
            print(f"a notification couldn't be saved: {e}", flush=True)
            return None
        self._to_desktop(item)
        return item

    def _to_desktop(self, item: dict) -> None:
        if self.desktop is None or not self.wanted(item, Viewer(DESKTOP, admin=True)):
            return
        try:
            title, body = self.texts(item, self.language() or None)
            self.desktop(title, body)
        except Exception as e:  # noqa: BLE001
            print(f"a notification couldn't be shown on this computer: {e}", flush=True)

    # ---- who sees what ----
    def prefs(self, viewer: Viewer, d: dict | None = None) -> dict[str, bool]:
        mine = (d or self._read())["prefs"].get(viewer.key) or {}
        return {k.id: bool(mine.get(k.id, k.default)) for k in kinds_for(self.role, viewer.admin)}

    def set_prefs(self, viewer: Viewer, changes: dict) -> dict[str, bool]:
        allowed = {k.id for k in kinds_for(self.role, viewer.admin)}
        with self.lock:
            d = self._read()
            mine = d["prefs"].setdefault(viewer.key, {})
            for k, v in (changes or {}).items():
                if k in allowed:
                    mine[k] = bool(v)
            self._write(d)
            return self.prefs(viewer, d)

    def _owns(self, item: dict, viewer: Viewer) -> bool:
        about = item.get("about") or {}
        if about.get("account") and viewer.account:
            return about["account"] == viewer.account
        return bool(about.get("name")) and self.canonical(about["name"]) == viewer.name

    def wanted(self, item: dict, viewer: Viewer, d: dict | None = None) -> bool:
        kind = BY_ID.get(item.get("kind"))
        if kind is None or self.role not in kind.roles or not self.prefs(viewer, d).get(kind.id):
            return False
        if kind.audience == "owner":
            return self._owns(item, viewer)
        if kind.audience == "admins" and not viewer.admin:
            return False
        if kind.id == "lab_job_done" and self._owns(item, viewer):
            return False  # the viewer's own job: under "Your jobs"
        return True

    def visible(self, viewer: Viewer, d: dict | None = None) -> list[dict]:
        """The viewer's notifications, newest first: wanted, not deleted."""
        d = d or self._read()
        hidden = set(d["hidden"].get(viewer.key) or [])
        cleared = int(d["cleared"].get(viewer.key) or 0)
        return [i for i in reversed(d["items"]) if i["id"] > cleared and i["id"] not in hidden and self.wanted(i, viewer, d)]

    def texts(self, item: dict, language: str | None = None) -> tuple[str, str]:
        """Its title and text, in ``language`` (else the current request's)."""
        if self.translate is not None:
            return self.translate(item, language)
        values = item.get("values") or {}
        return (item.get("title") or "").format_map(_Keep(values)), (item.get("body") or "").format_map(_Keep(values))

    def shown(self, item: dict) -> dict:
        title, body = self.texts(item)
        return {"id": item["id"], "kind": item["kind"], "at": item["at"], "title": title, "body": body,
                "level": item.get("level", "info"), "link": item.get("link", "")}

    def listing(self, viewer: Viewer, since: int = 0, limit: int = 100) -> dict:
        with self.lock:
            d = self._read()
            items = self.visible(viewer, d)
            read = int(d["read"].get(viewer.key) or 0)
        return {"items": [self.shown(i) for i in items if i["id"] > since][:limit], "seq": d["seq"],
                "unread": sum(1 for i in items if i["id"] > read), "read": read}

    def mark_read(self, viewer: Viewer) -> None:
        with self.lock:
            d = self._read()
            d["read"][viewer.key] = d["seq"]
            self._write(d)

    def delete(self, viewer: Viewer, ids: list | None = None, everything: bool = False) -> int:
        """Delete for this viewer only (the others still have theirs): some, or every one so far."""
        with self.lock:
            d = self._read()
            if everything:
                n = len(self.visible(viewer, d))
                d["cleared"][viewer.key] = d["seq"]
                d["hidden"].pop(viewer.key, None)
            else:
                mine = set(d["hidden"].get(viewer.key) or [])
                want = {int(i) for i in ids or [] if isinstance(i, int) or (isinstance(i, str) and i.isdigit())}
                n = len(want - mine)
                d["hidden"][viewer.key] = sorted(mine | want)
            self._write(d)
            return n

    def deliver(self, viewer: Viewer, to: str = SHELL) -> list[dict]:
        """What ``to`` (the client app) hasn't been given yet, from the last :data:`FRESH` seconds; then it has."""
        with self.lock:
            d = self._read()
            last = int(d["delivered"].get(to) or 0)
            now = time.time()
            out = [i for i in reversed(self.visible(viewer, d)) if i["id"] > last and now - float(i["at"]) < FRESH]
            if d["seq"] != last:
                d["delivered"][to] = d["seq"]
                self._write(d)
        return [self.shown(i) for i in out]

    # ---- what the base reports ----
    def job_finished(self, job, back: bool = False) -> None:
        """A job finished (on the lab's server, or a long one on a client), or came back to a client from it (``back``)."""
        if job.status not in ("done", "failed"):
            return  # cancelled: the person did it
        failed = job.status == "failed"
        what = job_label(job, tool=False)
        took = job_took(job)
        values = {"tool": job.tool_name or job.tool_id, "what": what, "who": job.user, "took": took,
                  "error": (job.error or "").strip().splitlines()[0][:200] if failed else ""}
        link, about = f"/tool/{job.tool_id}?job={job.id}", {"account": job.account, "name": job.user}
        tr_keys = ("tool", "error")
        level = "error" if failed else "info"
        if failed:
            body = "{error}"
        elif what:
            body = "{what} — the results are ready ({took})." if took else "{what} — the results are ready."
        else:
            body = "The results are ready ({took})." if took else "The results are ready."
        if back:
            self.add("job_back", "Back from the lab's server: {tool} failed" if failed else "Back from the lab's server: {tool}",
                     body, values=values, translated=tr_keys, level=level, link=link)
            return
        if self.role in ("client", "standalone"):  # the app on one person's computer: only its long jobs
            if job.started and job.finished and job.finished - job.started >= LONG:
                self.add("job_here", "{tool} failed" if failed else "{tool} finished", body, values=values,
                         translated=tr_keys, level=level, link=link)
            return
        self.add("job_done", "{tool} failed" if failed else "{tool} finished", body, values=values, translated=tr_keys,
                 about=about, level=level, link=link)
        lab = ("{who}: {tool} failed" if failed else "{who}: {tool} finished") if job.user else \
            ("{tool} failed" if failed else "{tool} finished")
        self.add("lab_job_done", lab,
                 "{error}" if failed else ("{what}" if what else ""), values=values, translated=tr_keys, about=about,
                 level="error" if failed else "info", link=link)

    def sync_result(self, source: str, ok: bool, error: str = "", changed: bool = False, detail: str = "",
                    values: dict | None = None, link: str = "") -> None:
        """A sync of ``source`` (English, e.g. "Reagents & consumables") ended: a failure is said when it starts (or
        changes), a success when something changed or it works again. ``detail``: what changed (English)."""
        with self.lock:
            before = self.failing.get(source)
            if ok:
                self.failing.pop(source, None)
            else:
                self.failing[source] = error
        vals = {"source": source, "error": (error or "").strip().splitlines()[0][:200] if error else "", **(values or {})}
        if not ok:
            if before != error:
                self.add("sync_failed", "{source}: sync failed", "{error}", values=vals, translated=("source",),
                         level="error", link=link)
        elif before is not None:
            self.add("sync_ok", "{source}: syncing works again", detail, values=vals, translated=("source",), link=link)
        elif changed:
            self.add("sync_ok", "{source}: synced", detail, values=vals, translated=("source",), link=link)

    def backup_result(self, status, before) -> None:
        """One run of the backups (mister_plis/backup.py): copies made, a problem that starts, or the end of one."""
        error = getattr(status, "last_error", "") or ""
        if error:
            if error != (getattr(before, "last_error", "") or ""):
                self.add("backup_failed", "The backup failed", "{error}", values={"error": error.splitlines()[0][:300]},
                         level="error", link="/settings#jobs")
            return
        if getattr(before, "last_error", ""):
            self.add("backup_ok", "Backups work again", "{n} jobs copied to the backup folder.", values={"n": status.copied},
                     link="/settings#jobs")
        elif status.copied:
            self.add("backup_ok", "Backed up", "{n} jobs copied to the backup folder.", values={"n": status.copied},
                     link="/settings#jobs")


class _Keep(dict):
    """``str.format_map`` that leaves an unknown ``{name}`` as it is."""

    def __missing__(self, key):
        return "{" + key + "}"
