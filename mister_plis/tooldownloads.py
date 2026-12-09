"""Tool sources on MISTER PLIS on its own (``role = "standalone"``: the MISTER PLIS app without a lab server), where
there is no git and no lab server to bring them: each is **downloaded from GitHub as the archive of one commit**
(mister_plis/github.py) into ``<data>/tool-downloads/<name>/``, and loaded like a ``tool_folders`` folder.

- The sources that come with MISTER PLIS (bundled-tools.toml: the basic tools) are downloaded at their pinned commit,
  at the first start and whenever the pin changes; each can be switched off.
- Other sources (the lab's own tools: a private repository needs a token, Settings → Tools & GitHub) are added by
  address and branch (or tag), downloaded at its newest commit, and **updated only when the person asks** (Update).
- A source's own packages (its requirements.txt) aren't installed: a tool that needs one MISTER PLIS hasn't got says
  so on the home page, as any tool that can't run here.

The list is ``<data>/tool-downloads.json`` (docs/FORMATS.md §20).
"""

from __future__ import annotations

import json
import re
import shutil
import threading
import time
from pathlib import Path

from . import github
from .errors import ToolError
from .fileio import write_json_atomic

FORMAT = 1
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")
REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,100}$")


def _name_for(repo: str) -> str:
    return re.sub(r"[^a-z0-9_-]+", "-", repo.lower()).strip("-_")[:40] or "tools"


class ToolDownloads:
    def __init__(self, data_path: Path, http=None):
        self.file = data_path / "tool-downloads.json"
        self.root = data_path / "tool-downloads"
        self.lock = threading.RLock()
        self.http = http  # tests: a fake GitHub
        self.busy = False
        self.on_tools = lambda: None  # set by the app: which folders to load, after a change

    # ---- the list ----
    def _read(self) -> dict:
        try:
            d = json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        d = d if isinstance(d, dict) else {}
        sources = [s for s in d.get("sources") or [] if isinstance(s, dict) and NAME.match(str(s.get("name") or ""))]
        bundled = {k: v for k, v in (d.get("bundled") or {}).items() if isinstance(v, dict)} if isinstance(d.get("bundled"), dict) else {}
        return {"format": FORMAT, "sources": sources, "bundled": bundled}

    def _write(self, d: dict) -> None:
        write_json_atomic(self.file, d)

    def bundled(self) -> list[dict]:
        """bundled-tools.toml's sources, with what is known of each here: {name, url, tag, commit, on, have, error}."""
        from .toolsources import bundled_list

        d = self._read()["bundled"]
        return [{**b, "on": d.get(b["name"], {}).get("on", True), "have": d.get(b["name"], {}).get("commit", ""),
                 "error": d.get(b["name"], {}).get("error", ""), "bundled": True} for b in bundled_list()]

    def sources(self) -> list[dict]:
        return self._read()["sources"]

    def folder(self, name: str) -> Path:
        return self.root / name

    def folders(self) -> list[Path]:
        """The folders to load, the lab's own first (a tool of theirs stands in for a basic one of the same id)."""
        out = [self.folder(s["name"]) for s in self.sources() if s.get("on", True) and s.get("commit")]
        out += [self.folder(b["name"]) for b in self.bundled() if b["on"] and b["have"]]
        return [p for p in out if p.is_dir()]

    def bundled_folders(self) -> set[Path]:
        return {self.folder(b["name"]) for b in self.bundled()}

    def status(self) -> list[dict]:
        out = []
        for s in self.sources():
            out.append({"name": s["name"], "url": s.get("url", ""), "ref": s.get("ref", ""), "commit": s.get("commit", ""),
                        "on": s.get("on", True), "error": s.get("error", ""), "at": s.get("at"), "bundled": False})
        for b in self.bundled():
            out.append({"name": b["name"], "url": b["url"], "ref": b["tag"], "commit": b["have"], "on": b["on"],
                        "error": b["error"], "at": None, "bundled": True, "pinned": b["commit"]})
        return out

    # ---- changing it ----
    def add(self, url: str, ref: str = "main") -> dict:
        host, owner, repo = github.parse(url)
        ref = str(ref or "").strip() or "main"
        if not REF.match(ref) or ".." in ref:
            raise ToolError("Not a branch or tag name.")
        with self.lock:
            d = self._read()
            taken = {s["name"] for s in d["sources"]} | {b["name"] for b in self.bundled()}
            name, n = _name_for(repo), 2
            if any(s.get("url") == github.address(host, owner, repo) for s in d["sources"]):
                raise ToolError("This repository is in the list already.")
            while name in taken:
                name, n = f"{_name_for(repo)[:36]}-{n}", n + 1
            entry = {"name": name, "url": github.address(host, owner, repo), "ref": ref, "commit": "", "on": True}
        entry.update(self._download(entry["url"], ref, name))  # outside the lock: it may take a while
        if entry.get("error"):
            raise ToolError(entry["error"])
        with self.lock:
            d = self._read()
            d["sources"].append(entry)
            self._write(d)
        return entry

    def update(self, name: str) -> dict:
        """A source again, at its branch's newest commit (a basic tool source: at its pin)."""
        b = next((x for x in self.bundled() if x["name"] == name), None)
        if b is not None:
            got = self._download(b["url"], b["commit"] or b["tag"], name)
            self._set_bundled(name, commit=got.get("commit") or b["have"], error=got.get("error", ""))
            if got.get("error"):
                raise ToolError(got["error"])
            return got
        s = self._get(name)
        got = self._download(s["url"], s.get("ref") or "main", name)
        with self.lock:
            d = self._read()
            for x in d["sources"]:
                if x["name"] == name:
                    x.update(error=got.get("error", ""), **({"commit": got["commit"], "at": got["at"]} if got.get("commit") else {}))
            self._write(d)
        if got.get("error"):
            raise ToolError(got["error"])
        return got

    def set_on(self, name: str, on: bool) -> None:
        if any(b["name"] == name for b in self.bundled()):
            self._set_bundled(name, on=bool(on))
            return
        self._get(name)
        with self.lock:
            d = self._read()
            for x in d["sources"]:
                if x["name"] == name:
                    x["on"] = bool(on)
            self._write(d)

    def remove(self, name: str) -> None:
        self._get(name)
        with self.lock:
            d = self._read()
            d["sources"] = [x for x in d["sources"] if x["name"] != name]
            self._write(d)
            shutil.rmtree(self.folder(name), ignore_errors=True)  # code from GitHub: downloaded again if added again

    def _get(self, name: str) -> dict:
        s = next((x for x in self.sources() if x["name"] == name), None)
        if s is None:
            raise ToolError("There is no such tool source.")
        return s

    def _set_bundled(self, name: str, **changes) -> None:
        with self.lock:
            d = self._read()
            d["bundled"].setdefault(name, {}).update(changes)
            self._write(d)

    def _download(self, url: str, ref: str, name: str) -> dict:
        try:
            gh = github.GitHub(url, http=self.http)
            commit = gh.archive(ref, self.folder(name))
        except ToolError as e:
            return {"error": str(e)}
        return {"commit": commit, "at": time.time(), "error": ""}

    def ensure(self) -> bool:
        """Download what is missing: the basic tools at their pin (again when the pin moved), and any source not here.
        Returns whether something new came (the tools are then loaded again)."""
        if self.busy:
            return False
        self.busy = True
        try:
            changed = False
            for b in self.bundled():
                want = b["commit"] or b["tag"]
                if b["on"] and (b["have"] != b["commit"] or not self.folder(b["name"]).is_dir()) and want:
                    got = self._download(b["url"], want, b["name"])
                    self._set_bundled(b["name"], **({"commit": got["commit"]} if got.get("commit") else {}), error=got.get("error", ""))
                    changed |= bool(got.get("commit"))
            for s in self.sources():
                if s.get("on", True) and s.get("commit") and not self.folder(s["name"]).is_dir():
                    got = self._download(s["url"], s["commit"], s["name"])  # the commit it had, not a newer one
                    changed |= bool(got.get("commit"))
            return changed
        finally:
            self.busy = False
