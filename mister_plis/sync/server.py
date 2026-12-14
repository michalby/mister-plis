"""The sync API on the lab's server: ``/api/sync/v1/``.

A client pairs once (``pair``: its person's name and password → a device token), then asks what changed (``changes``),
downloads its person's jobs (``jobs/<id>``, ``jobs/<id>/files/…``), sends its own (``uploads`` in pieces, then
``jobs/<id>/commit``), sends jobs for the server to run (``remote-jobs``), gets the tool sources (``tools``) and the
modules' data (``modules/<id>/…``). Every route but ``hello`` and ``pair`` needs the device's token
(``access.sync_access``); a device may do its person's everyday work, never change the lab's settings.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import secrets
import shutil
import tarfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

from fastapi import Body, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from .. import access
from ..errors import ToolError
from ..fileio import swap_folder
from ..i18n import tr
from ..jobformat import to_v1
from ..jobs import ACTIVE, _valid_id
from ..jobstore import write_json
from . import SYNC_API, manifest
from .devices import Devices
from .journal import Journal

PREFIX = "/api/sync/v1"
SYNC = [Depends(access.sync_access)]
PUBLIC = [Depends(access.public_access)]
CHUNK_MAX = 64 * 1024 * 1024  # the largest piece of an upload one request may carry
INCOMING_DAYS = 7  # an upload never used is removed after this
OPEN_MAX = 5  # unfinished uploads one device may have at once…
OPEN_BYTES = 20 * 1024**3  # …and how much they may add up to


class Incoming:
    """Files a client is sending, in pieces: ``<data>/sync/incoming/<id>/`` holds ``meta.json`` and ``data``."""

    def __init__(self, root: Path):
        self.root = root
        self.lock = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}

    def _dir(self, uid: str) -> Path:
        if not re.fullmatch(r"[a-f0-9]{24}", uid or ""):
            raise HTTPException(404, tr("No such upload."))
        return self.root / uid

    def meta(self, uid: str) -> dict:
        try:
            return json.loads((self._dir(uid) / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise HTTPException(404, tr("No such upload.")) from None

    def open_uploads(self, device: dict) -> list[dict]:
        """The device's uploads that haven't arrived whole yet."""
        out = []
        for d in self.root.iterdir() if self.root.is_dir() else []:
            try:
                meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if meta.get("device") == device["id"] and not meta.get("done"):
                out.append(meta)
        return out

    def start(self, device: dict, name: str, size: int, sha256: str, limit: int) -> dict:
        if not isinstance(size, int) or size < 0 or not re.fullmatch(r"[0-9a-f]{64}", sha256 or ""):
            raise HTTPException(422, tr("An upload needs its size and SHA-256."))
        if size > limit:
            raise HTTPException(413, tr("This file is larger than the lab allows ({mb} MB).", mb=limit // (1024 * 1024)))
        with self.lock:  # checked and made together: two starts at once can't both slip under the limits
            waiting = self.open_uploads(device)
            if len(waiting) >= OPEN_MAX or sum(int(m.get("size") or 0) for m in waiting) + size > OPEN_BYTES:
                raise HTTPException(429, tr("This computer has too many files on their way already: they are sent first."))
            uid = secrets.token_hex(12)
            d = self.root / uid
            d.mkdir(parents=True)
            (d / "data").touch()
            meta = {"id": uid, "device": device["id"], "name": str(name or "")[:200], "size": size, "sha256": sha256,
                    "started": time.time(), "done": size == 0 and sha256 == manifest.sha256(d / "data")}
            write_json(d / "meta.json", meta)
        return self.state(uid, device)

    def state(self, uid: str, device: dict) -> dict:
        meta = self.meta(uid)
        if meta.get("device") != device["id"]:
            raise HTTPException(404, tr("No such upload."))
        offset = (self._dir(uid) / "data").stat().st_size
        return {"id": uid, "offset": offset, "size": meta["size"], "done": bool(meta.get("done"))}

    def _lock_of(self, uid: str) -> threading.Lock:
        """One lock per upload: a large piece being copied or checked holds up only its own upload."""
        with self.lock:
            return self._locks.setdefault(uid, threading.Lock())

    def append_file(self, uid: str, device: dict, offset: int, piece: Path) -> dict:
        """Add a piece already on disk (streamed there: nothing held in memory) at ``offset``."""
        with self._lock_of(uid):
            st = self.state(uid, device)
            if st["done"]:
                return st
            if offset != st["offset"]:
                return JSONResponse({**st, "error": "offset"}, status_code=409)
            if offset + piece.stat().st_size > st["size"]:
                raise HTTPException(422, tr("More data than the upload said."))
            d = self._dir(uid)
            with (d / "data").open("ab") as f, piece.open("rb") as src:
                shutil.copyfileobj(src, f, 1024 * 1024)
            st = self.state(uid, device)
            if st["offset"] == st["size"]:
                meta = self.meta(uid)
                if manifest.sha256(d / "data") != meta["sha256"]:
                    (d / "data").write_bytes(b"")  # start this file again
                    raise HTTPException(422, tr("The file arrived damaged; it is sent again."))
                meta["done"] = True
                write_json(d / "meta.json", meta)
                st["done"] = True
            return st

    def take(self, uid: str, device: dict, size: int, sha256: str) -> Path:
        """The finished upload's file, if it is the one described."""
        st = self.state(uid, device)
        meta = self.meta(uid)
        if not st["done"] or meta["size"] != size or meta["sha256"] != sha256:
            raise HTTPException(422, tr("A file of this job hasn't arrived whole yet."))
        return self._dir(uid) / "data"

    def remove(self, uid: str) -> None:
        shutil.rmtree(self._dir(uid), ignore_errors=True)
        with self.lock:
            self._locks.pop(uid, None)

    def cleanup(self) -> None:
        cutoff = time.time() - INCOMING_DAYS * 86400
        for d in self.root.iterdir() if self.root.is_dir() else []:
            try:
                if d.stat().st_mtime < cutoff:
                    shutil.rmtree(d, ignore_errors=True)
            except OSError:
                pass


class Printed:
    """The ids of the label prints clients sent (``<data>/sync/labels-printed.json``, the newest :attr:`KEEP`), so a
    print sent again after a lost answer isn't printed twice."""

    KEEP = 2000

    def __init__(self, file: Path):
        self.file = file
        self.lock = threading.Lock()

    def _ids(self) -> list[str]:
        try:
            ids = json.loads(self.file.read_text(encoding="utf-8")).get("ids")
        except (OSError, ValueError, AttributeError):
            return []
        return [str(i) for i in ids] if isinstance(ids, list) else []

    def has(self, lid: str) -> bool:
        return lid in self._ids()

    def add(self, lid: str) -> None:
        ids = [i for i in self._ids() if i != lid] + [lid]
        self.file.parent.mkdir(parents=True, exist_ok=True)
        write_json(self.file, {"format": 1, "ids": ids[-self.KEEP:]})


def person_of(request: Request) -> access.Person:
    return access.current(request)


def setup(svc: SimpleNamespace) -> SimpleNamespace:
    """The server's sync parts: ``svc`` holds the app's services (jobs, accounts, backups, registry, toolsources,
    modules, settings…). Returns them with ``devices``, ``journal`` and ``incoming`` added."""
    svc.devices = Devices(svc.settings.secrets_path)
    svc.journal = Journal(svc.settings.data_path)
    svc.incoming = Incoming(svc.settings.data_path / "sync" / "incoming")
    svc.printed = Printed(svc.settings.data_path / "sync" / "labels-printed.json")
    svc.jobs.store.on_save = lambda rec: svc.journal.add("job", str(rec.get("id") or ""), str(rec.get("account") or ""),
                                                        str(rec.get("user") or ""))
    access.lookup_device = svc.devices.lookup
    access.account_of = lambda account_id: svc.accounts.by_id(account_id) if svc.accounts.any() else None
    return svc


def is_mine(job, person: access.Person) -> bool:
    """A job of the device's person: by account (with accounts), else by name."""
    if person.account:
        return job.account == person.account
    return bool(person.name) and job.user == person.name


def register(app, svc: SimpleNamespace) -> None:
    """The sync API's routes, on ``app`` (the lab's server's app, or a router of it)."""
    jobs = svc.jobs
    commit_lock = threading.Lock()  # a job sent by a client is put in place one at a time

    def mine_entry(person):
        def mine(e: dict) -> bool:
            if e["kind"] != "job":
                return True
            return e.get("account") == person.account if person.account else e.get("user") == person.name
        return mine

    def job_or_404(job_id: str, person: access.Person | None = None):
        """A job the device may read: its person's own (an admin's device: any), as on the web's job list."""
        job = jobs.get(job_id)
        if job is None or not job.record or (person is not None and person.role != "admin" and not is_mine(job, person)):
            raise HTTPException(404, tr("Job not found (it may have been cleaned up)"))
        return job

    @app.get(f"{PREFIX}/hello")
    def hello():
        from .. import __version__, labsetup, updater
        from ..formats import READS, WRITES

        profile = svc.lab_profile() if getattr(svc, "lab_profile", None) else {"lab_name": svc.backups.lab_name()}
        return {"sync_api": SYNC_API, "version": __version__, "commit": updater.running_commit(),
                "instance_id": labsetup.read_state().get("instance", {}).get("id", ""), "lab_name": profile["lab_name"],
                "lab": profile,  # the lab's profile: its name, language and the modules it has on (a client follows it)
                "set_up": not labsetup.is_new(), "accounts": svc.accounts.any(), "formats": WRITES, "reads": READS, "seq": svc.journal.seq,
                "names": [*svc.backups.settings().server_names, *svc.settings.server_name_list()]}

    @app.post(f"{PREFIX}/pair", dependencies=PUBLIC)
    async def pair(request: Request, body: dict = Body(default={})):
        """A client asks to sync: its person's name and password (with accounts), and its own name. Not before the
        server is set up: its accounts and tools aren't there yet."""
        from .. import labsetup

        if labsetup.is_new():
            return JSONResponse({"error": tr("The lab's server isn't set up yet. Its admin sets it up first (open its address in a browser); then connect.")}, status_code=409)
        name, password = str(body.get("name") or ""), str(body.get("password") or "")
        ip = access.where(request)
        if svc.accounts.any():
            from ..accounts import checked_sign_in

            outcome, acct = await checked_sign_in(svc.throttle, svc.accounts, ip, name, password)
            if outcome == "refused":
                return JSONResponse({"error": tr("Too many wrong passwords. Try again in {minutes} min, or ask an admin to reset the password.",
                                    minutes=max(1, int(-(-acct // 60))))},
                                    status_code=429)
            if acct is None:
                svc.accounts.audit(name, "pairing a computer failed", ip)
                return JSONResponse({"error": tr("Wrong name or password.")}, status_code=401)
            if acct.get("must_change"):  # a temporary password (an admin's reset): chosen on the server first
                return JSONResponse({"error": tr("Choose your own password first: sign in on the lab's server in a browser, "
                                                 "then connect this computer."), "change_password": True}, status_code=403)
            person, account, role = acct["name"], acct.get("id", ""), acct["role"]
        else:  # no accounts: only where a server may be open (never a lab's server: access.first_account_needed)
            person, account, role = " ".join(name.split())[:60], "", "member"
            if not person:
                return JSONResponse({"error": tr("Give your name, as it appears on your results.")}, status_code=422)
        try:
            token, device = svc.devices.add(str(body.get("device") or ""), person, account, role, str(body.get("platform") or ""))
        except ToolError as e:
            return JSONResponse({"error": tr(str(e))}, status_code=422)
        svc.accounts.audit(person, f"paired the computer {device['name']}", ip)
        if getattr(svc, "notifications", None) is not None:
            svc.notifications.add("device", "A computer was connected", "{who}: {device}",
                                  values={"who": person, "device": device.get("name", "")}, link="/settings#people")
        return {"token": token, "device": device, "person": {"name": person, "account": account, "role": role},
                "instance_id": labsetup.read_state().get("instance", {}).get("id", ""), "seq": svc.journal.seq}

    @app.get(f"{PREFIX}/me", dependencies=SYNC)
    def me(request: Request):
        return {"device": request.scope.get("mp_device"), "person": vars(person_of(request))}

    @app.post(f"{PREFIX}/unpair", dependencies=SYNC)
    def unpair(request: Request):
        dev = request.scope.get("mp_device") or {}
        svc.devices.remove(dev.get("id", ""))
        svc.accounts.audit(dev.get("person", ""), f"removed the computer {dev.get('name', '')}", access.where(request))
        return {"ok": True}

    @app.get(f"{PREFIX}/changes", dependencies=SYNC)
    def changes(request: Request, since: int = 0, limit: int = 500):
        return svc.journal.since(since, mine_entry(person_of(request)), max(1, min(limit, 2000)))

    @app.get(f"{PREFIX}/jobs", dependencies=SYNC)
    def job_list(request: Request, scope: str = "mine", limit: int = 100):
        """The person's jobs (``mine``), or the lab's (``lab``: the list only), newest first."""
        person = person_of(request)
        rows = [j.summary_dict() | {"account": j.account, "device": j.device}
                for j in jobs.recent(10**9) if j.status != "waiting" and (scope == "lab" or is_mine(j, person))]
        return {"jobs": rows[:max(1, min(limit, 5000))], "seq": svc.journal.seq}

    @app.get(f"{PREFIX}/jobs/{{job_id}}", dependencies=SYNC)
    def job_detail(request: Request, job_id: str):
        person = person_of(request)
        job = job_or_404(job_id, person)
        rec = svc.jobs.store.read(job_id) or {}
        if person.role != "admin" and rec.get("traceback"):
            rec = {**rec, "traceback": ""}  # the server's paths and code: an admin's only
        out = {"record": rec, "active": job.status in ACTIVE}
        if job.status not in ACTIVE:
            out["manifest"] = manifest.build(job.workdir, job_id)
        return out

    def _not_while_moving() -> None:
        """While the storage folder is copied, a job written into the old one would be left behind: come back later."""
        from .. import storage
        if storage.moving.is_set():
            raise HTTPException(503, tr("The storage folder is being moved — run it again in a few minutes."))

    @app.post(f"{PREFIX}/jobs/{{job_id}}/title", dependencies=SYNC)
    def job_title(request: Request, job_id: str, body: dict = Body(default={})):
        """A job renamed on a client: its person's own (an admin's device: any)."""
        job = job_or_404(job_id, person_of(request))
        jobs.set_title(job, str(body.get("title") or ""))
        return {"title": job.title}

    @app.get(f"{PREFIX}/jobs/{{job_id}}/files/{{rel:path}}", dependencies=SYNC)
    def job_file(request: Request, job_id: str, rel: str):
        job = job_or_404(job_id, person_of(request))
        rel = manifest.safe_path(rel)
        p = jobs.file_path(job, rel) if rel else None
        if p is None:
            raise HTTPException(404, tr("File not found"))
        return FileResponse(p, media_type="application/octet-stream")  # answers Range: a broken download resumes

    @app.post(f"{PREFIX}/uploads", dependencies=SYNC)
    def upload_start(request: Request, body: dict = Body(default={})):
        dev = request.scope["mp_device"]
        return svc.incoming.start(dev, str(body.get("name") or ""), body.get("size"), str(body.get("sha256") or ""),
                                  svc.backups.max_upload_bytes())

    @app.get(f"{PREFIX}/uploads/{{uid}}", dependencies=SYNC)
    def upload_state(request: Request, uid: str):
        return svc.incoming.state(uid, request.scope["mp_device"])

    @app.put(f"{PREFIX}/uploads/{{uid}}", dependencies=SYNC)
    async def upload_piece(request: Request, uid: str, offset: int = 0):
        """One piece of an upload, written to disk as it arrives (never held in memory), then added."""
        dev = request.scope["mp_device"]
        st = svc.incoming.state(uid, dev)  # it is this device's (404 otherwise)
        piece = svc.incoming._dir(uid) / f"piece-{secrets.token_hex(6)}"
        try:
            n = 0
            with piece.open("wb") as f:
                async for part in request.stream():
                    n += len(part)
                    if n > CHUNK_MAX or offset + n > st["size"]:
                        raise HTTPException(413 if n > CHUNK_MAX else 422,
                                            tr("Send the file in smaller pieces.") if n > CHUNK_MAX else tr("More data than the upload said."))
                    f.write(part)
            return await asyncio.to_thread(svc.incoming.append_file, uid, dev, offset, piece)
        finally:
            piece.unlink(missing_ok=True)

    @app.post(f"{PREFIX}/jobs/{{job_id}}/commit", dependencies=SYNC)
    def commit(request: Request, job_id: str, body: dict = Body(default={})):
        """A client's finished job: its record and its files (already uploaded). Checked, then put in place whole."""
        _not_while_moving()
        dev, person = request.scope["mp_device"], person_of(request)
        if not _valid_id(job_id) or job_id.startswith("."):
            raise HTTPException(422, tr("That isn't a job's id."))
        have = jobs.get(job_id)
        if have is not None:
            if is_mine(have, person):
                return {"received": True, "already": True}
            raise HTTPException(409, tr("A job with that id is here already."))
        rec = body.get("record") if isinstance(body.get("record"), dict) else {}
        if rec.get("id") != job_id or rec.get("status") in (*ACTIVE, "waiting"):
            raise HTTPException(422, tr("Only a finished job can be sent."))
        files = body.get("files") if isinstance(body.get("files"), list) else []
        listed = []
        for f in files:
            rel = manifest.safe_path(f.get("path") if isinstance(f, dict) else "")
            if rel is None:
                raise HTTPException(422, tr("A file of this job has a path it may not have."))
            listed.append({"path": rel, "size": f.get("size"), "sha256": f.get("sha256"), "upload": str(f.get("upload") or "")})
        # its own folder: a client sending the same job again (after a lost answer) doesn't spoil this one
        part = jobs.root / f".{job_id}.{secrets.token_hex(4)}.sync-partial"
        try:
            for f in listed:
                src = svc.incoming.take(f["upload"], dev, f["size"], f["sha256"])
                dest = part / f["path"]
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dest)
            part.mkdir(parents=True, exist_ok=True)
            problem = manifest.check(part, listed)
            if problem:
                raise HTTPException(422, tr("A file of this job arrived damaged: {what}", what=problem))
            # what it shows is made again here (no raw HTML, its own files only, no date to come, its own uploads)
            from .clean import clean_record

            kept: set[str] | None = None

            def foreign_upload(uid: str) -> bool:
                nonlocal kept
                if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", uid) and (svc.uploads.root / uid).exists():
                    return True
                if kept is None:  # every job's kept uploads, gathered once for this job's ids (not once per id)
                    kept = {u for j in jobs.recent(10**9) if j.record for u in j._kept_upload_ids()}
                return uid in kept

            rec = clean_record(rec, job_id, {f["path"] for f in listed}, foreign_upload)
            # who ran it is the device's person, whatever the record says; its backup is this server's own business
            rec = to_v1({**rec, "account": person.account, "user": person.name or rec.get("user") or "",
                         "device": dev["name"], "backed_up": None})
            write_json(part / "job.json", rec)
            with commit_lock:
                if (jobs.root / job_id).exists():  # the same job, sent twice at once: the first one is kept
                    shutil.rmtree(part, ignore_errors=True)
                    have = jobs.get(job_id)
                    if have is not None and is_mine(have, person):
                        return {"received": True, "already": True}
                    raise HTTPException(409, tr("A job with that id is here already."))
                part.rename(jobs.root / job_id)
        except BaseException:
            shutil.rmtree(part, ignore_errors=True)
            raise
        jobs.adopt(job_id)
        for f in listed:
            svc.incoming.remove(f["upload"])
        return {"received": True}

    # ---- tools: the client runs the server's tool sources, at the server's versions (§4.3) ----
    def source_entries() -> list[dict]:
        out = []
        for f in svc.registry.folders:
            path = Path(f["path"])
            out.append({"name": f["name"], "version": folder_version(path, f.get("commit") or ""),
                        "requirements": requirements_of(path, f.get("manifest") or {}),
                        # one that comes with MISTER PLIS: the lab's own tool of the same id stands in for its (registry)
                        "bundled": bool(f.get("bundled"))})
        return out

    @app.get(f"{PREFIX}/tools", dependencies=SYNC)
    def tools():
        """The tool sources (name, version) and where each tool runs: "here" (on the client, the default), "server"
        (the lab's choice, Settings → Tools) or by what the tool needs (a client without Blender: the server)."""
        where = svc.tool_where()
        return {"sources": source_entries(),
                "tools": [{"id": t.id, "source": t.source, "needs": list(t.needs), "where": where.get(t.id, "here"),
                           "available": not t.unavailable_reason()} for t in svc.registry.sorted()]}

    @app.get(f"{PREFIX}/tools/{{name}}.tar.gz", dependencies=SYNC)
    def tool_archive(name: str):
        f = next((f for f in svc.registry.folders if f["name"] == name), None)
        if f is None:
            raise HTTPException(404, tr("No such tool source."))
        if not Path(f["path"]).is_dir():  # being swapped for a newer copy this very moment: the client asks again
            raise HTTPException(503, tr("This tool source is being updated: try again in a moment."))
        return file_response(tar_file(Path(f["path"])))

    # ---- jobs a client sends for the server to run (a Blender render, say: §4.3) ----
    @app.post(f"{PREFIX}/remote-jobs", dependencies=SYNC)
    def remote_job(request: Request, body: dict = Body(default={})):
        _not_while_moving()
        dev, person = request.scope["mp_device"], person_of(request)
        job_id = str(body.get("id") or "")
        if not _valid_id(job_id) or job_id.startswith("."):
            raise HTTPException(422, tr("That isn't a job's id."))
        have = jobs.get(job_id)
        if have is not None:
            if is_mine(have, person):
                return {"accepted": True, "already": True, "status": have.status}
            raise HTTPException(409, tr("A job with that id is here already."))
        tool = svc.registry.get(str(body.get("tool_id") or ""))
        if tool is None:
            raise HTTPException(409, tr("The lab's server doesn't have this tool."))
        reason = tool.unavailable_reason()
        if reason:
            raise HTTPException(409, tr(reason))
        params = dict(body.get("params") or {})
        files = body.get("files") if isinstance(body.get("files"), dict) else {}
        renamed: dict[str, str] = {}  # the client's upload id → this server's (a sample table names its files by id)
        for name, entries in files.items():
            ids = []
            for e in entries if isinstance(entries, list) else []:
                src = svc.incoming.take(str(e.get("upload") or ""), dev, e.get("size"), str(e.get("sha256") or ""))
                with src.open("rb") as fh:
                    up = svc.uploads.save(str(e.get("name") or "file"), fh)
                ids.append(up.id)
                if e.get("id"):
                    renamed[str(e["id"])] = up.id
            params[name] = ids
        params = _swap_ids(params, renamed)
        prefs = {k: v for k, v in (body.get("prefs") or {}).items() if isinstance(v, str)}
        prefs["name"] = person.name
        job = jobs.submit(tool, params, prefs=prefs, keyword=str(body.get("keyword") or ""), title=str(body.get("title") or ""),
                          job_id=job_id, account=person.account, device=dev["name"])
        for entries in files.values():
            for e in entries if isinstance(entries, list) else []:
                svc.incoming.remove(str(e.get("upload") or ""))
        return {"accepted": True, "status": job.status}

    # ---- labels a client asks the lab's printer for ----
    @app.post(f"{PREFIX}/labels", dependencies=SYNC)
    def labels(body: dict = Body(default={})):
        # a print the client kept in its queue carries an id: sent again (the answer was lost), it isn't printed twice
        lid = str(body.get("id") or "")[:64]
        with svc.printed.lock:
            if lid and svc.printed.has(lid):
                return {"message": tr("Printed already."), "duplicate": True}
            try:
                message = svc.print_labels(body)
            except ToolError as e:
                raise HTTPException(422, tr(str(e))) from None
            if lid:
                svc.printed.add(lid)
        return {"message": message}

    # ---- a protocol's receipt a client asks the lab's receipt printer for (only while it reaches the server) ----
    @app.post(f"{PREFIX}/receipt", dependencies=SYNC)
    def receipt(body: dict = Body(default={})):
        if getattr(svc, "print_receipt", None) is None:
            raise HTTPException(404, tr("No receipt printer here."))
        try:
            return {"message": svc.print_receipt(body)}
        except ToolError as e:
            raise HTTPException(422, tr(str(e))) from None

    # ---- feedback written on a client: onto the lab's Feedback list ----
    @app.post(f"{PREFIX}/feedback", dependencies=SYNC)
    def feedback(request: Request, body: dict = Body(default={})):
        if getattr(svc, "feedback", None) is None:
            raise HTTPException(404, tr("No feedback list here."))
        person = person_of(request)
        try:
            item = svc.feedback.add(str(body.get("kind") or ""), str(body.get("text") or ""),
                                    user=person.name or str(body.get("user") or ""), page=str(body.get("page") or ""),
                                    where=str(body.get("where") or ""), account=person.account,
                                    item_id=str(body.get("id") or ""), created=body.get("created"),
                                    device=str(body.get("device") or ""))
        except ToolError as e:
            raise HTTPException(422, tr(str(e))) from None
        return {"id": item["id"]}

    # ---- the modules' data (Module.sync, §4.5) ----
    def spec_of(mid: str):
        for m, spec, service in svc.modules.sync_specs():
            if m == mid:
                return spec, service
        raise HTTPException(404, tr("No such module."))

    @app.get(f"{PREFIX}/modules", dependencies=SYNC)
    def module_list():
        out = {}
        for mid, spec, service in svc.modules.sync_specs():
            try:
                out[mid] = {"revision": spec.revision(service) if spec.revision else ""}
            except Exception as e:  # one module's trouble doesn't stop the others' sync
                out[mid] = {"revision": "", "error": str(e)}
        return {"modules": out}

    @app.get(f"{PREFIX}/modules/{{mid}}/snapshot", dependencies=SYNC)
    def module_snapshot(mid: str, have: str = ""):
        spec, service = spec_of(mid)
        if spec.revision and have and spec.revision(service) == have:
            return {"same": True}
        snap = spec.snapshot(service) if spec.snapshot else None
        if snap is None:
            return {"none": True}
        rev, data = snap
        # a header is Latin-1 only, and a revision may name the lab's folders ("Protokoły/Metody"): percent-encoded
        headers = {"X-Revision": quote(rev, safe=":,/@;=+")}
        if isinstance(data, Path):  # a temporary file the module made: sent from disk, then removed
            return file_response(data, headers)
        return Response(data, media_type="application/gzip", headers=headers)

    @app.get(f"{PREFIX}/modules/{{mid}}/files/{{rel:path}}", dependencies=SYNC)
    def module_file(mid: str, rel: str):
        """A file of a module's data that a client fetches when it needs it (SyncSpec.file), e.g. a note's photo."""
        spec, service = spec_of(mid)
        path = spec.file(service, rel) if spec.file is not None else None
        if path is None or not Path(path).is_file():
            raise HTTPException(404, tr("That file isn't on the lab's server any more."))
        return FileResponse(path, headers={"X-Content-Type-Options": "nosniff"})

    @app.post(f"{PREFIX}/modules/{{mid}}/call/{{name}}", dependencies=SYNC)
    async def module_call(request: Request, mid: str, name: str):
        """Something a client does while it reaches the server (SyncSpec.call): fields and files as a form."""
        spec, service = spec_of(mid)
        if spec.call is None:
            raise HTTPException(404, tr("No such module."))
        form = await request.form()
        fields, files = {}, []
        for k, v in form.multi_items():
            if hasattr(v, "read"):
                if v.filename:
                    files.append((v.filename, await v.read()))
            else:
                fields[k] = str(v)
        try:
            return await asyncio.to_thread(spec.call, service, name, fields, files, person_of(request))
        except ToolError as e:
            return JSONResponse({"error": tr(str(e))}, status_code=422)

    @app.post(f"{PREFIX}/modules/{{mid}}/ops", dependencies=SYNC)
    def module_ops(request: Request, mid: str, body: dict = Body(default={})):
        spec, service = spec_of(mid)
        if spec.apply_ops is None:
            raise HTTPException(409, tr("This module takes no changes from clients."))
        ops = [o for o in body.get("ops") or [] if isinstance(o, dict) and o.get("id")][:500]
        return {"results": spec.apply_ops(service, ops, person_of(request))}

    # ---- Settings → People → Devices: the person's own computers (an admin sees everyone's) ----
    @app.get("/api/devices")
    def device_list(request: Request):
        person = access.current(request)
        if person.role == "admin":
            return {"devices": svc.devices.list()}
        return {"devices": svc.devices.list(account=person.account) if person.account else svc.devices.list(person=person.name)}

    @app.delete("/api/devices/{device_id}", dependencies=[Depends(access.work_access)])
    def device_remove(request: Request, device_id: str):
        person = access.current(request)
        dev = next((d for d in svc.devices.list() if d["id"] == device_id), None)
        if dev is None:
            raise HTTPException(404, tr("No such computer."))
        own = dev.get("account") == person.account if person.account else dev.get("person") == person.name
        if not own and person.role != "admin":
            raise HTTPException(403, tr("Only someone who may change the lab's settings can do this."))
        svc.devices.remove(device_id)
        svc.accounts.audit(person.name, f"removed the computer {dev['name']} of {dev['person']}", access.where(request))
        return {"ok": True}


def _swap_ids(value, renamed: dict):
    """``value`` (a job's settings) with each of the client's upload ids replaced by this server's, also inside a
    longer string (a sample table's row keys are "<upload id>:<row>"). The ids are 16 random hex digits."""
    if isinstance(value, str):
        for old, new in renamed.items():
            if old in value:
                value = value.replace(old, new)
        return value
    if isinstance(value, list):
        return [_swap_ids(v, renamed) for v in value]
    if isinstance(value, dict):
        return {k: _swap_ids(v, renamed) for k, v in value.items()}
    return value


def requirements_of(folder: Path, man: dict) -> str:
    """The SHA-256 of a tool source's requirements file ("" for none): a client installs its packages when it changes."""
    from ..toolsources import requirements_file

    req = requirements_file(folder, man)
    try:
        text = req.read_text(encoding="utf-8")
    except OSError:
        return ""
    if not [x for x in text.splitlines() if x.strip() and not x.strip().startswith("#")]:
        return ""
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# what a tool source's copy for a client never carries: git's files, caches, a local environment
TAR_SKIP = frozenset({".git", "__pycache__", ".venv", "venv", ".pytest_cache", ".mypy_cache", ".ruff_cache",
                      "node_modules", ".DS_Store"})


def _skipped(rel: Path, skip=TAR_SKIP) -> bool:
    return any(part in skip for part in rel.parts)


def folder_version(folder: Path, commit: str) -> str:
    """What identifies a tool source's contents: its commit, else (a folder without git) its files' sizes and times."""
    if commit:
        return commit
    import hashlib

    h = hashlib.sha256()
    for p in sorted(folder.rglob("*")):
        rel = p.relative_to(folder)
        if p.is_file() and not _skipped(rel):
            st = p.stat()
            h.update(f"{rel.as_posix()}|{st.st_size}|{int(st.st_mtime)}\n".encode())
    return "folder-" + h.hexdigest()[:16]


def write_tar(out, folder: Path | None, skip=TAR_SKIP, extra: dict | None = None,
              files: list[str] | None = None) -> None:
    """Write a .tar.gz into the open binary file ``out``: ``extra`` (name → bytes) first, then ``folder``'s files
    (only ``files``, relative paths, when given), never a link or a skipped folder."""
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, data in (extra or {}).items():
            info = tarfile.TarInfo(name)
            info.size, info.mtime = len(data), int(time.time())
            tar.addfile(info, io.BytesIO(data))
        if folder is None:
            return
        paths = [folder / f for f in files] if files is not None else sorted(folder.rglob("*"))
        for p in paths:
            rel = p.relative_to(folder)
            if _skipped(rel, skip) or p.is_symlink():
                continue
            if p.is_file():
                tar.add(p, arcname=rel.as_posix(), recursive=False)


def tar_folder(folder: Path, skip=TAR_SKIP, extra: dict | None = None) -> bytes:
    """A folder as a .tar.gz in memory (small folders, tests); :func:`tar_file` for anything larger."""
    buf = io.BytesIO()
    write_tar(buf, folder, skip, extra)
    return buf.getvalue()


def tar_file(folder: Path | None, skip=TAR_SKIP, extra: dict | None = None, files: list[str] | None = None) -> Path:
    """:func:`write_tar` into a temporary file (the caller removes it): a large folder is never held in memory."""
    import tempfile

    fd, name = tempfile.mkstemp(prefix="mp-sync-", suffix=".tar.gz")
    try:
        with os.fdopen(fd, "wb") as out:
            write_tar(out, folder, skip, extra, files)
    except BaseException:
        os.unlink(name)
        raise
    return Path(name)


def file_response(path: Path, headers: dict | None = None):
    """Send a temporary archive and remove it once sent."""
    from starlette.background import BackgroundTask

    return FileResponse(path, media_type="application/gzip", headers=headers,
                        background=BackgroundTask(lambda: path.unlink(missing_ok=True)))


def untar_into(data: bytes | Path, dest: Path) -> None:
    """Unpack a snapshot (the .tar.gz's bytes, or its file) into a new folder beside ``dest``, then switch: the old
    copy is replaced only once the new one is whole. Paths that would leave the folder are refused."""
    part = dest.with_name(dest.name + ".sync-partial")
    old = dest.with_name(dest.name + ".sync-old")
    if not dest.exists() and old.is_dir():  # a switch cut short last time: the old copy is the only one, keep it
        os.replace(old, dest)
    shutil.rmtree(part, ignore_errors=True)
    part.mkdir(parents=True)
    source = {"name": str(data)} if isinstance(data, Path) else {"fileobj": io.BytesIO(data)}
    with tarfile.open(mode="r:gz", **source) as tar:
        for m in tar:
            rel = Path(m.name)
            if rel.is_absolute() or ".." in rel.parts or not (m.isfile() or m.isdir()):
                continue
            target = part / rel
            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tar.extractfile(m)
            if src is not None:
                with target.open("wb") as f:
                    shutil.copyfileobj(src, f)
    swap_folder(part, dest, old)
