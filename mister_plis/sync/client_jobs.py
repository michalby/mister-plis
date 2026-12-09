"""The sync client's jobs (mister_plis/sync/client.py): sending the jobs this computer ran, taking in its person's
jobs from the server, keeping the client's share small, and a job renamed here."""

from __future__ import annotations

import shutil
import time

from ..errors import ToolError
from ..fileio import swap_folder
from ..jobs import ACTIVE, WAITING, _valid_id
from ..jobstore import folder_size, write_json
from . import manifest
from .client_transfer import Offline, Refused


class JobsSync:
    """Part of :class:`~mister_plis.sync.client.SyncClient`."""

    # ---- sending this client's jobs ----
    def _push_jobs(self, c) -> int:
        from ..notify import LONG, job_label

        n = 0
        for job in sorted(self.pending(), key=lambda j: j.created):
            rec = self.jobs.store.read(job.id)
            if rec is None:
                continue
            man = manifest.build(job.workdir, job.id)
            files = []
            for f in man["files"]:
                uid = self.upload_file(c, f"{job.id}/{f['path']}", job.workdir / f["path"], f["size"], f["sha256"])
                files.append({**f, "upload": uid})
            self._call(c, "POST", f"/jobs/{job.id}/commit", json={"record": rec, "files": files})
            with self.state_lock:
                st = self.state()
                st["sent"][job.id] = time.time()
                st["uploads"] = {k: v for k, v in st["uploads"].items() if not k.startswith(job.id + "/")}
                self.save(st)
            if not (job.started and job.finished and job.finished - job.started >= LONG):  # else announced when it ended
                self.moved["sent"].append(job_label(job))
            n += 1
        return n

    # ---- taking in the person's jobs from the server ----
    def _fetch_or_retry(self, c, job_id: str, force: bool = False) -> int:
        """fetch_job, but a job whose files can't be taken in now (damaged on the way) doesn't stop the sync: it is
        noted, fetched again at the next sync, and the jobs after it still come."""
        try:
            got = self.fetch_job(c, job_id, force)
        except Refused:
            raise
        except ToolError as e:
            self.problems.append(str(e))
            with self.state_lock:
                st = self.state()
                if job_id not in st["retry_jobs"]:
                    st["retry_jobs"].append(job_id)
                    self.save(st)
            return 0
        with self.state_lock:
            st = self.state()
            if job_id in st["retry_jobs"]:
                st["retry_jobs"].remove(job_id)
                self.save(st)
        return got

    def _pull(self, c) -> int:
        got = 0
        st = self.state()
        self.changed = set()
        for job_id in list(st["retry_jobs"]):  # left by an earlier sync
            got += self._fetch_or_retry(c, job_id, force=True)
        if st["cursor"] is None:  # the first sync (or the server's journal was cut): the newest jobs, then from now
            listing = self._call(c, "GET", "/jobs", params={"scope": "mine", "limit": st["keep_jobs"]})
            for row in listing.get("jobs", []):
                got += self._fetch_or_retry(c, row["id"])
            self.update(cursor=listing.get("seq", 0))
            self.changed = {"tools", "lab", "*"}
            return got
        cursor = st["cursor"]
        while True:
            ch = self._call(c, "GET", "/changes", params={"since": cursor})
            if ch.get("reset"):
                self.update(cursor=None)
                return got + self._pull(c)
            for e in ch.get("entries", []):
                if e.get("kind") == "job":
                    got += self._fetch_or_retry(c, str(e.get("id") or ""))
                else:
                    self.changed.add(str(e.get("kind") or ""))
            cursor = ch.get("seq", cursor)
            self.update(cursor=cursor)
            if not ch.get("more"):
                return got

    def _wanted(self, created: float) -> bool:
        """Whether a job made at ``created`` is among the newest :attr:`keep_jobs` this client keeps."""
        keep = self.state()["keep_jobs"]
        mine = sorted((j.created for j in self.jobs.recent(10**9) if j.record), reverse=True)
        return len(mine) < keep or created >= mine[keep - 1]

    def fetch_job(self, c, job_id: str, force: bool = False) -> int:
        """Bring one job from the server (its record and every file, checked), replacing this client's copy whole.
        Returns 1 when something was taken in."""
        if not _valid_id(job_id):
            return 0
        st = self.state()
        local = self.jobs.get(job_id)
        if local is not None and local.device and local.device == self.device_name and job_id in st["sent"] \
                and local.status != WAITING:
            self._take_title(c, local)  # this client's own job, which it sent: the same here, but for a new title
            return 0
        try:
            d = self._call(c, "GET", f"/jobs/{job_id}")
        except ToolError:
            return 0  # gone from the server meanwhile
        rec = d.get("record") or {}
        if d.get("active"):
            if local is not None and local.status == WAITING:
                self._note_remote(local, rec)
            return 0
        man = d.get("manifest") or {"files": []}
        key = [rec.get("status"), rec.get("finished"), len(man["files"]), sum(f["size"] for f in man["files"])]
        if local is not None and st["pulled"].get(job_id, {}).get("key") == key and local.status != WAITING:
            if (rec.get("title") or "") != local.title and job_id not in self.state()["titles"]:  # only renamed
                self.jobs.set_title(local, rec.get("title") or "")
            return 0
        if local is None and not force and not self._wanted(float(rec.get("created") or 0)):
            return 0
        back = local is not None and local.status == WAITING  # a job this computer sent to the server to run
        part = self.jobs.root / f".{job_id}.sync-partial"
        part.mkdir(parents=True, exist_ok=True)
        for f in man["files"]:
            rel = manifest.safe_path(f.get("path"))
            if rel is None:
                continue
            self._download(c, job_id, rel, part / rel, f["size"])
        problem = manifest.check(part, [f for f in man["files"] if manifest.safe_path(f.get("path"))])
        if problem:
            shutil.rmtree(part, ignore_errors=True)
            raise ToolError(f"A file of a job from the server arrived damaged ({problem}); it is fetched again at the next sync.")
        write_json(part / "job.json", rec)
        dest = self.jobs.root / job_id
        old = self.jobs.root / f".{job_id}.sync-old"
        if local is not None or dest.exists():
            self.jobs.forget(job_id)
        swap_folder(part, dest, old)
        self.jobs.adopt(job_id)
        with self.state_lock:
            st = self.state()
            st["pulled"][job_id] = {"key": key, "at": time.time()}
            if rec.get("device") and rec.get("device") == self.device_name:
                st["sent"][job_id] = st["sent"].get(job_id) or time.time()
            st["remote"].pop(job_id, None)
            self.save(st)
        if back:
            self._notify_back(job_id)  # announced on its own
        elif (job := self.jobs.get(job_id)) is not None:
            from ..notify import job_label

            self.moved["got"].append(job_label(job))
        return 1

    def _note_remote(self, local, rec: dict) -> None:
        """A job this client sent to the server is running there: say so on the client."""
        msg = "Running on the lab's server." if rec.get("status") == "running" else "Queued on the lab's server."
        if local.saved_message != msg:
            local.saved_message = msg
            local.save_meta()

    # ---- keeping the client's share small ----
    def retention(self) -> int:
        """Keep the newest ``keep_jobs`` jobs and at most ``keep_gb``; never a job the server hasn't received, one
        waiting for the server, one running, or one the person pinned."""
        st = self.state()
        sent, pinned, name = st["sent"], set(st["pinned"]), self.device_name

        def protected(j) -> bool:
            return (j.status in ACTIVE or j.status == WAITING or j.id in pinned
                    or (j.device == name and name and j.id not in sent))

        jobs = sorted((j for j in self.jobs.recent(10**9) if j.record), key=lambda j: j.created, reverse=True)
        doomed, kept, size = [], 0, 0
        cap = float(st["keep_gb"]) * 1024 ** 3
        for j in jobs:
            if protected(j):
                continue
            s = folder_size(j.workdir)
            if kept >= st["keep_jobs"] or size + s > cap:
                doomed.append(j)
            else:
                kept += 1
                size += s
        if doomed:
            self.jobs.delete(doomed)
            with self.state_lock:
                st = self.state()
                for j in doomed:
                    st["pulled"].pop(j.id, None)
                self.save(st)
        return len(doomed)

    # ---- a job renamed here: the new title goes to the server with the sync ----
    def rename(self, job_id: str, title: str) -> None:
        """A job's title changed on this client: the server's copy follows at the next sync (the newest title wins)."""
        if not _valid_id(job_id):
            return
        with self.state_lock:
            st = self.state()
            st["titles"][job_id] = title
            self.save(st)
        self.wake()

    def _titles_step(self, phase: str, c, _client) -> None:
        if phase != "push":
            return
        for job_id, title in list(self.state()["titles"].items()):
            try:
                self._call(c, "POST", f"/jobs/{job_id}/title", json={"title": title})
            except Offline:
                raise
            except Refused:
                raise
            except ToolError:
                pass  # not on the server (yet: when it is sent, it has this title), or not this person's
            with self.state_lock:
                st = self.state()
                if st["titles"].get(job_id) == title:  # not renamed again meanwhile
                    st["titles"].pop(job_id, None)
                    self.save(st)

    def _take_title(self, c, local) -> None:
        """One of this client's own jobs renamed on the server: only its title comes back."""
        if local.id in self.state()["titles"]:
            return
        try:
            rec = self._call(c, "GET", f"/jobs/{local.id}").get("record") or {}
        except ToolError:
            return
        if "title" in rec and (rec.get("title") or "") != local.title:
            self.jobs.set_title(local, rec.get("title") or "")
