"""The sync client's tools (mister_plis/sync/client.py): the server's tool sources at its versions (§4.3), and their
own packages."""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

from ..errors import ToolError
from ..fileio import swap_folder

PIP_RETRY_SECONDS = 6 * 3600  # a tool source's packages that couldn't be installed: tried again after this


class ToolsSync:
    """Part of :class:`~mister_plis.sync.client.SyncClient`."""

    # ---- tools: the server's, at its versions (§4.3) ----
    def tool_folders(self) -> list[Path]:
        """In the server's order (a tool of the lab's own before one that comes with MISTER PLIS), the rest after."""
        have = sorted(p for p in self.tools_dir.iterdir() if p.is_dir() and not p.name.startswith(".")
                      and not p.name.endswith((".sync-partial", ".sync-old"))) if self.tools_dir.is_dir() else []
        order = self.state()["tool_order"]
        if not order:  # the server hasn't said (tools synced by an older version, not synced since): bundled ones last
            bundled = self.bundled_tools()
            return sorted(have, key=lambda p: (p.name in bundled, p.name))
        rank = {name: i for i, name in enumerate(order)}
        return sorted(have, key=lambda p: rank.get(p.name, len(rank)))

    def bundled_tools(self) -> set[str]:
        """The folders of the tool sources that come with MISTER PLIS, as the server says; until it has said, the ones
        this MISTER PLIS's own bundled-tools.toml lists (so the lab's tool of the same id still stands in for theirs)."""
        st = self.state()
        if st["tool_bundled"] or st["tool_order"]:
            return set(st["tool_bundled"])
        from ..toolsources import bundled_list

        return {b["name"] for b in bundled_list()}

    def packages_path(self, name: str) -> Path | None:
        """Where a synced tool source's own packages are imported from (as on the server: ToolSources.packages_path)."""
        import sysconfig

        prefix = self.packages_dir / name
        if not prefix.is_dir():
            return None
        return Path(sysconfig.get_path("purelib", vars={"base": str(prefix), "platbase": str(prefix)}))

    def _tools_step(self, phase: str, c, _client) -> None:
        if phase != "pull":
            return
        from .server import untar_into

        d = self._call(c, "GET", "/tools")
        st = self.state()
        versions, reqs = dict(st["tool_versions"]), dict(st["tool_requirements"])
        failed = dict(st["tool_pip_failed"])
        changed = False
        names = set()
        for s in d.get("sources", []):
            name = str(s.get("name") or "")
            if not name or "/" in name or "\\" in name or name.startswith("."):
                continue
            names.add(name)
            if versions.get(name) != s.get("version") or not (self.tools_dir / name).is_dir():
                archive, _ = self._archive(c, f"/tools/{name}.tar.gz")
                try:
                    self.tools_dir.mkdir(parents=True, exist_ok=True)
                    if archive is not None:
                        untar_into(archive, self.tools_dir / name)
                finally:
                    if archive is not None:
                        archive.unlink(missing_ok=True)
                versions[name] = s.get("version")
                changed = True
            if not s.get("requirements") or s["requirements"] == reqs.get(name):
                failed.pop(name, None)
                continue
            # its packages: a failure is noted and tried again after a while (not at every sync: pip may take long),
            # and the other sources and the modules' data still come
            f = failed.get(name) or {}
            if f.get("requirements") == s["requirements"] and time.time() - float(f.get("at") or 0) < PIP_RETRY_SECONDS:
                self.problems.append(str(f.get("error") or ""))
                continue
            try:
                self.install_packages(name)
            except (ToolError, OSError, subprocess.SubprocessError) as e:
                failed[name] = {"requirements": s["requirements"], "at": time.time(), "error": str(e)}
                self.problems.append(str(e))
                continue
            reqs[name] = s["requirements"]
            failed.pop(name, None)
            changed = True
        for gone in [p for p in self.tool_folders() if p.name not in names]:  # a source the lab removed
            shutil.rmtree(gone, ignore_errors=True)
            versions.pop(gone.name, None)
            changed = True
        # the server's order (its lab's sources, then the ones that come with MISTER PLIS) and which come with it
        order = [str(s.get("name") or "") for s in d.get("sources", []) if str(s.get("name") or "") in names]
        bundled = sorted(str(s.get("name")) for s in d.get("sources", []) if s.get("bundled") and s.get("name") in names)
        if order != st["tool_order"] or bundled != st["tool_bundled"]:
            changed = True
        self.update(tool_versions=versions, tool_requirements=reqs, tool_order=order, tool_bundled=bundled,
                    tool_pip_failed={k: v for k, v in failed.items() if k in names},
                    tool_where={t["id"]: t.get("where", "here") for t in d.get("tools", [])},
                    tool_server_ok={t["id"]: bool(t.get("available")) for t in d.get("tools", [])})
        if changed and self.on_tools is not None:
            self.on_tools()

    def install_packages(self, name: str) -> None:
        """A tool source's own packages, as on the server (mister_plis/toolsources.py): only ready-made ones, and only
        those that change none of MISTER PLIS's own."""
        import os
        import sys

        from ..pins import write_constraints
        from ..toolsources import read_manifest, requirements_file

        folder = self.tools_dir / name
        req = requirements_file(folder, read_manifest(folder))
        if not req.is_file():
            return
        dest = self.packages_dir / name
        part = dest.with_name(dest.name + ".partial")
        shutil.rmtree(part, ignore_errors=True)
        part.parent.mkdir(parents=True, exist_ok=True)
        pins = write_constraints(self.dir / "constraints.txt", everything=True)
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PIP_TARGET", "PIP_PREFIX", "PIP_USER")}
        r = subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-warn-script-location",
                            "--prefix", str(part), "-r", str(req), "-c", str(pins), "--only-binary", ":all:"],
                           capture_output=True, text=True, timeout=1800, encoding="utf-8", errors="replace", env=env)
        if r.returncode != 0:
            shutil.rmtree(part, ignore_errors=True)
            raise ToolError(f"The packages of the tool source {name} couldn't be installed: {(r.stdout + r.stderr)[-500:]}")
        part.mkdir(parents=True, exist_ok=True)  # pip makes none when MISTER PLIS already has every package (as on the server)
        # moved aside whole, not deleted under the running app: on Windows a loaded package's files can't be deleted,
        # and a half-deleted folder would break the tool; if it can't be moved now, the old packages stay as they are
        swap_folder(part, dest, dest.with_name(dest.name + ".old"))

    def runs_on_server(self, tool) -> bool:
        """Whether a job of ``tool`` goes to the server: the lab says so ([tools] on_server), or this client can't run
        it (a program, a GPU it doesn't have) and the server can."""
        st = self.state()
        if not self.paired:
            return False
        if st["tool_where"].get(tool.id) == "server":
            return True
        return bool(tool.unavailable_reason()) and bool(st["tool_server_ok"].get(tool.id))
