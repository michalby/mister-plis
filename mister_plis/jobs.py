"""Runs tools in worker threads, keeps their results on disk, and stores uploads.

Each job kept in the history is a folder ``<storage>/jobs/<job id>/`` (``job.json``, ``inputs/``, ``out/``,
``tables/``), listed in ``index.json`` (mister_plis/jobstore.py). Finished jobs are held in memory as their index row;
their results, settings and log are read from ``job.json`` the first time they are needed, and only the most recently
used ones stay loaded.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import shutil
import sys
import threading
import time
from collections import OrderedDict
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .errors import ToolError
from .i18n import phrases, tr
from .inputs import File as FileInput
from .jobformat import JOB_FILE, V0_FILE, read_job, record_file
from .jobstore import JobStore, folder_size, result_names, write_json
from .joboutputs import XLSX_COLS, XLSX_ROWS, _json_safe, _keep_table, render_outputs  # noqa: F401  (their old home)
from .outputs import printable, translate_output
from .prefs import DEFAULTS as DEFAULT_PREFS
from .prefs import signed_in_account
from .toolkit import RunContext, Tool, safe_filename
from .uploads import ORIGINAL_NAME, TooLarge, UploadStore, _shown_name, _valid_id  # noqa: F401  (their old home)

ACTIVE = ("queued", "running")
WAITING = "waiting"  # a client's job for the server, not sent yet (mister_plis/sync)


@dataclass
class JobSpec:
    """Everything a runner needs to run a job (mister_plis/runners.py), JSON-serializable."""

    job_id: str
    tool_id: str
    tool_source: str  # the tool source's name ("lab", "basic"…); "" for a tool of the base
    tool_commit: str  # the source's commit: the code the job ran
    params: dict  # the raw form values (as Job.params)
    inputs: dict  # input name → [{"id", "name", "path"}]: path relative to the job folder (kept jobs), or to the
    #               data folder ("uploads/<id>/<name>", live runs, which always run here)
    prefs: dict
    record: bool
    workdir: str  # relative to the storage folder: "jobs/<id>" (or "live/<id>")
    needs: list[str] = field(default_factory=list)  # Tool.needs
    # what a runner elsewhere (a job's own process) needs to name the result files as the server would ("<date>_<who>_<keyword>_<name>")
    tool_name: str = ""
    created: float = 0.0
    user: str = ""
    keyword: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "JobSpec":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in d.items() if k in known})
KEEP_INPUTS_BYTES = 200 * 1024 * 1024  # input files above this (in total, per job) are described, not copied
MAX_LOADED = 200  # finished jobs whose results stay loaded in memory
# What a finished job reads from its job.json when first needed (the rest comes from its index row).
HEAVY = ("params", "files", "outputs", "saved_logs", "phrases", "inputs", "prefs", "provenance")


def _provenance(rec: dict) -> dict:
    """Where a job came from, as its record says: its tool, the base that ran it, and (for a job brought back from a
    backup) ``imported``."""
    out = {"tool": rec.get("tool") or {}, "base": rec.get("base") or {}}
    if isinstance(rec.get("imported"), dict):
        out["imported"] = rec["imported"]
    return out


def _new_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)


def clean_text(s: Any, limit: int) -> str:
    """One line of free text from a form or cookie: single spaces, at most ``limit`` characters."""
    return " ".join(str(s or "").split())[:limit]


def name_part(s: str) -> str:
    """A person's name or a keyword as a piece of a file name: "WT vs mutant" → "WT-vs-mutant"."""
    keep = "".join(c if c.isalnum() or c in "-.()" else " " for c in s)
    return "-".join(keep.split()).strip(".-")


# --- jobs ----------------------------------------------------------------------


@dataclass
class Job:
    id: str
    tool_id: str
    tool_name: str
    params: dict
    record: bool
    workdir: Path
    status: str = "queued"
    created: float = field(default_factory=time.time)
    started: float | None = None
    finished: float | None = None
    error: str = ""
    traceback: str = ""
    outputs: list = field(default_factory=list)
    files: dict = field(default_factory=dict)  # input name -> [{id, name}] for re-filling forms
    ctx: RunContext | None = field(default=None, repr=False)
    done: threading.Event = field(default_factory=threading.Event, repr=False)
    saved_logs: list = field(default_factory=list, repr=False)
    saved_progress: float | None = None
    saved_message: str = ""
    prefs: dict = field(default_factory=lambda: dict(DEFAULT_PREFS))  # number format etc. of whoever ran it
    user: str = ""  # their name from Settings, if they gave one
    keyword: str = ""  # optional words for the file names, typed above the Run button
    backed_up: float | None = None  # when its files were copied to the backup folder
    parent: str = ""  # the job whose form this one was started from (a re-run with changed settings)
    title: str = ""  # optional title: "Chlorophyll concentration — WT vs mutant, day 3"; can be changed later
    phrases: dict = field(default_factory=dict, repr=False)  # {language: {english: translation}}, see i18n.recording
    inputs: dict = field(default_factory=dict, repr=False)  # input name -> [{id, name, path, size, sha256, kept}]
    provenance: dict = field(default_factory=dict, repr=False)  # {"tool": {id, name, source, source_url, commit}, "base": {…}}
    worker: str = ""  # the computer that ran it, for a job a worker ran (0.11.0–0.18.0; read, no longer written)
    account: str = ""  # the id of the account that ran it (mister_plis/accounts.py; from 0.15.0, "" before or without accounts)
    device: str = ""  # the client that ran it (from 0.25.0), "" for the server
    store: JobStore | None = field(default=None, repr=False, compare=False)

    # ---- a finished job loaded from its index row: the HEAVY fields are read from job.json when first needed ----
    @classmethod
    def from_row(cls, row: dict, workdir: Path, loader: Callable[[], dict | None], on_load=None) -> "Job":
        job = cls(id=row["id"], tool_id=row.get("tool_id") or "", tool_name=row.get("tool_name") or row.get("tool_id") or "",
                  params={}, record=True, workdir=workdir, status=row.get("status") or "done", created=row.get("created") or 0.0,
                  started=row.get("started"), finished=row.get("finished"), error=row.get("error") or "",
                  traceback=row.get("traceback") or "", user=row.get("user") or "", keyword=row.get("keyword") or "",
                  backed_up=row.get("backed_up"), parent=row.get("parent") or "", title=row.get("title") or "",
                  account=str(row.get("account") or ""), device=str(row.get("device") or ""))
        job.done.set()
        job.__dict__["_result_files"] = list(row.get("result_files") or [])
        job.__dict__["_upload_ids"] = list(row.get("upload_ids") or [])
        job.__dict__["_n_outputs"] = row.get("n_outputs") or 0
        job.__dict__["_row_files"] = row.get("files") if isinstance(row.get("files"), dict) else {}
        job.__dict__["_row_params"] = row.get("params_brief") if isinstance(row.get("params_brief"), dict) else {}
        job.__dict__["_on_load"] = on_load
        for k in HEAVY:
            job.__dict__.pop(k, None)
        job.__dict__["_loader"] = loader
        return job

    def __getattr__(self, name: str):  # only called for attributes that aren't there: an unloaded HEAVY field
        if name in HEAVY and self.__dict__.get("_loader"):
            self.load()
            return self.__dict__[name]
        raise AttributeError(name)

    @property
    def loaded(self) -> bool:
        return not self.__dict__.get("_loader")

    def load(self) -> None:
        """Read what is only in job.json (results, settings, log…), once."""
        loader = self.__dict__.get("_loader")
        if not loader:
            return
        rec = loader() or {}
        values = {
            "params": rec.get("params") or {}, "files": rec.get("files") or {}, "outputs": rec.get("outputs") or [],
            "saved_logs": rec.get("log") or [], "phrases": rec.get("phrases") if isinstance(rec.get("phrases"), dict) else {},
            "inputs": rec.get("inputs") if isinstance(rec.get("inputs"), dict) else {},
            "prefs": rec.get("prefs") if isinstance(rec.get("prefs"), dict) and rec.get("prefs") else dict(DEFAULT_PREFS),
            "provenance": _provenance(rec),
        }
        for k, v in values.items():
            self.__dict__.setdefault(k, v)
        self.saved_message = rec.get("message") or self.saved_message
        self.saved_progress = rec.get("progress", self.saved_progress)
        self.worker = str(rec.get("worker") or self.worker or "")
        self.__dict__["_loader"] = None
        on_load = self.__dict__.get("_on_load")
        if on_load:
            on_load(self)

    def _unload(self, loader: Callable[[], dict | None]) -> None:
        """Forget the HEAVY fields (they are on disk); they are read again when needed."""
        if self.status in ACTIVE:
            return
        if self.loaded:  # what the index row would say, for lists and searches without loading
            self.__dict__["_result_files"] = self.result_names()
            self.__dict__["_upload_ids"] = self._kept_upload_ids()
            self.__dict__["_n_outputs"] = len(self.outputs)
        for k in HEAVY:
            self.__dict__.pop(k, None)
        self.__dict__["_loader"] = loader

    def summary_dict(self) -> dict:
        """What the job list shows and searches — from the index row, so listing reads no records."""
        if self.loaded:
            d = self.to_dict(logs=False)
            d["outputs"] = []
            return d
        return {"id": self.id, "tool_id": self.tool_id, "tool_name": self.tool_name, "user": self.user, "keyword": self.keyword,
                "title": self.title, "backed_up": self.backed_up, "parent": self.parent, "status": self.status, "created": self.created,
                "started": self.started, "finished": self.finished, "progress": None, "message": "", "error": tr(self.error),
                "traceback": "", "params": dict(self.__dict__.get("_row_params") or {}), "files": dict(self.__dict__.get("_row_files") or {}),
                "outputs": [], "n_outputs": self.__dict__.get("_n_outputs") or 0,
                "report": f"/api/jobs/{self.id}/report.pdf" if self.status == "done" else None}

    def _kept_upload_ids(self) -> list[str]:
        if not self.loaded:
            return list(self.__dict__.get("_upload_ids") or [])
        return [e.get("id") for es in self.inputs.values() if isinstance(es, list) for e in es
                if isinstance(e, dict) and e.get("kept") and e.get("id")]

    @property
    def logs(self) -> list[str]:
        return self.ctx.logs if self.ctx else self.saved_logs

    def to_dict(self, logs: bool = True, translated: bool = True) -> dict:
        """The job as JSON. ``translated``: messages and results in the language of whoever is asking (for the
        browser); ``False`` keeps them in English, as they are stored (for files on disk)."""
        self.load()
        if translated:
            with phrases(self.phrases):  # the pieces its tool translated, put back in the reader's language
                return self._dict(logs, tr, translate_output)
        d = self._dict(logs, lambda s: s, None)
        d["phrases"] = self.phrases
        d["prefs"], d["inputs"] = self.prefs, self.inputs
        d["tool"] = {"id": self.tool_id, "name": self.tool_name, "source": "", "source_url": "", "commit": "",
                     **(self.provenance.get("tool") or {})}
        d["base"] = self.provenance.get("base") or {}
        if self.provenance.get("imported"):  # brought back from a backup: kept, its retention counts from then
            d["imported"] = self.provenance["imported"]
        return d

    def age_from(self) -> float:
        """When the job's retention starts: when it was made — or, for a job brought back from a backup, when it was
        brought back (else an old job imported today would be deleted within the hour)."""
        imported = self.provenance.get("imported") if isinstance(self.provenance, dict) else None
        at = imported.get("at") if isinstance(imported, dict) else None
        return max(self.created or 0.0, at) if isinstance(at, (int, float)) and not isinstance(at, bool) else (self.created or 0.0)

    def _dict(self, logs: bool, t, translate) -> dict:
        d = {
            "id": self.id,
            "tool_id": self.tool_id,
            "tool_name": self.tool_name,
            "user": self.user,
            "keyword": self.keyword,
            "title": self.title,
            "backed_up": self.backed_up,
            "parent": self.parent,
            "status": self.status,
            "created": self.created,
            "started": self.started,
            "finished": self.finished,
            "progress": self.ctx.progress_value if self.ctx else self.saved_progress,
            "message": t(self.ctx.message if self.ctx else self.saved_message),
            "error": t(self.error),
            "traceback": self.traceback,
            "params": self.params,
            "files": self.files,
            "outputs": ([translate(o) for o in self.outputs] if translate else self.outputs) if self.status not in ACTIVE else [],
            "n_outputs": len(self.outputs),
            "report": f"/api/jobs/{self.id}/report.pdf" if self.status == "done" and printable(self.outputs) else None,
        }
        if self.worker:
            d["worker"] = self.worker
        if self.account:
            d["account"] = self.account
        if self.device:
            d["device"] = self.device
        if logs:
            d["log"] = self.logs[-400:]
        return d

    @classmethod
    def from_meta(cls, d: dict, workdir: Path, record: bool = True) -> "Job":
        """A finished job as saved in its ``meta.json`` (also used for the copies kept in Time Machine)."""
        job = cls(
            id=d["id"], tool_id=d["tool_id"], tool_name=d.get("tool_name") or d["tool_id"], params=d.get("params") or {},
            user=d.get("user") or "", keyword=d.get("keyword") or "", backed_up=d.get("backed_up"), record=record, workdir=workdir,
            status=d.get("status") or "done", created=d.get("created") or 0.0, started=d.get("started"), finished=d.get("finished"),
            error=d.get("error") or "", traceback=d.get("traceback") or "", outputs=d.get("outputs") or [], files=d.get("files") or {},
            saved_logs=d.get("log") or [], saved_progress=d.get("progress"), saved_message=d.get("message") or "",
            parent=d.get("parent") or "", title=d.get("title") or "",
            phrases=d.get("phrases") if isinstance(d.get("phrases"), dict) else {},
            inputs=d.get("inputs") if isinstance(d.get("inputs"), dict) else {},
            prefs=d.get("prefs") if isinstance(d.get("prefs"), dict) and d.get("prefs") else dict(DEFAULT_PREFS),
            provenance=_provenance(d), worker=str(d.get("worker") or ""),
            account=str(d.get("account") or ""), device=str(d.get("device") or ""),
        )
        job.done.set()
        return job

    def result_names(self) -> list[str]:
        """Names of the result files offered for download (for searching)."""
        if not self.loaded:
            return list(self.__dict__.get("_result_files") or [])
        return result_names(self.outputs) if self.status == "done" else []

    def file_prefix(self) -> str:
        """Start of every output file name: date, who ran it, keyword — "2026-10-19_Anna-Kowalska_WT-light"."""
        day = datetime.fromtimestamp(self.created).strftime("%Y-%m-%d")
        return "_".join(p for p in (day, name_part(self.user), name_part(self.keyword)) if p)

    def file_name(self, name: str) -> str:
        """``name`` with the prefix in front (once), at most 240 bytes (its extension kept)."""
        name, prefix = safe_filename(name), self.file_prefix()
        return name if name.startswith(prefix + "_") else safe_filename(f"{prefix}_{name}", max_bytes=240)

    def record_dict(self) -> dict:
        """The job's record as written to ``job.json`` (English, plain JSON)."""
        from .jobformat import to_v1

        d = self.to_dict(logs=False, translated=False)  # files on disk are English
        d["log"] = self.logs[-2000:]
        d["error"], d["message"] = self.error, (self.ctx.message if self.ctx else self.saved_message)  # in English: shown translated
        return to_v1(json.loads(json.dumps(d, default=str)))

    def save_meta(self) -> None:
        """Write the job's record (``job.json``) and its index row."""
        if not self.record:
            return
        self.workdir.mkdir(parents=True, exist_ok=True)
        d = self.record_dict()
        if self.store is not None:
            self.store.save(d, self.workdir)
        else:
            from .jobformat import to_v1

            write_json(self.workdir / JOB_FILE, to_v1(d))
            write_json(self.workdir / V0_FILE, to_v1(d))


class JobManager:
    """The jobs: the list, their records, what the pages show. A runner (mister_plis/runners.py) runs them; the
    JobManager is its RunnerEvents."""

    def __init__(self, storage_path: Path, uploads: UploadStore, max_workers: int = 8,
                 live_root: Path | None = None, legacy_root: Path | None = None, runner=None):
        """``storage_path``: the storage folder (jobs go to ``<storage>/jobs``). ``live_root``: where live calculator
        runs go (default ``<storage>/live``). ``legacy_root``: an older jobs folder to move jobs from once (when the
        storage folder was changed, or a v0 install got a storage folder of its own). ``runner``: where jobs run
        (default: :class:`~mister_plis.runners.LocalRunner`, threads in this process)."""
        from .runners import LocalRunner

        self.storage_path = storage_path
        self.root = storage_path / "jobs"
        self.live_root = live_root or storage_path / "live"
        self.legacy_root = legacy_root
        self.root.mkdir(parents=True, exist_ok=True)
        self.live_root.mkdir(parents=True, exist_ok=True)
        self.store = JobStore(self.root)
        self.uploads = uploads
        uploads.restore = self._restore_upload
        self.runner = runner if runner is not None else LocalRunner(max_workers)
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()
        self._loaded: OrderedDict[str, None] = OrderedDict()
        self._loaded_lock = threading.Lock()
        self.migration: dict = {}  # what moving jobs from legacy_root did (Settings → Jobs & backup)
        self.device_name = ""  # on a client (role = "client"): its name, recorded with each job it runs
        self.device_short = ""  # …and its short name, at the end of each job id
        self.on_finished: Callable[[Job], None] | None = None  # a job of the history finished (the lab's server: notify.py)

    # ---- lifecycle ----
    def load_history(self) -> None:
        self._migrate_legacy()
        rows = self.store.load()
        for jid, row in rows.items():
            if jid in self.jobs:
                continue
            job = Job.from_row(row, self.root / jid, loader=lambda jid=jid: self.store.read(jid), on_load=self._on_load)
            job.store = self.store
            if job.status in ACTIVE:
                job.status = "interrupted"
                job.error = "The server restarted while this job was running."
                job.save_meta()
            self.jobs[jid] = job

    def _on_load(self, job: Job) -> None:
        """Keep the results of the most recently used finished jobs in memory; forget the oldest beyond MAX_LOADED."""
        with self._loaded_lock:
            self._loaded[job.id] = None
            self._loaded.move_to_end(job.id)
            while len(self._loaded) > MAX_LOADED:
                old_id, _ = self._loaded.popitem(last=False)
                old = self.jobs.get(old_id)
                if old is not None and old.loaded and old.status not in ACTIVE:
                    old._unload(lambda jid=old_id: self.store.read(jid))

    def _migrate_legacy(self) -> None:
        """Copy jobs from the older jobs folder into the storage folder, once: each job is copied next to its place
        and renamed at the end (so a half copy never looks finished), then checked. When every job is there, the old
        folder is renamed ``jobs.migrated-<date>`` (never deleted). Interrupted → the next start carries on."""
        old = self.legacy_root
        if not old or not old.is_dir() or old.resolve() == self.root.resolve():
            return
        copied, kept, failed = 0, 0, []
        for d in sorted(old.iterdir()):
            if not d.is_dir() or not _valid_id(d.name) or record_file(d) is None:
                continue
            dest = self.root / d.name
            if record_file(dest) is not None:
                kept += 1
                continue
            part = self.root / f".{d.name}.partial"
            try:
                shutil.rmtree(part, ignore_errors=True)
                shutil.copytree(d, part)
                if folder_size(part) != folder_size(d) or read_job(part) is None:
                    raise OSError("the copy differs from the original")
                part.rename(dest)
                copied += 1
            except OSError as e:
                shutil.rmtree(part, ignore_errors=True)
                failed.append(f"{d.name}: {e}")
        self.migration = {"from": str(old), "copied": copied, "already_there": kept, "failed": failed, "at": time.time()}
        if failed:
            print(f"Moving jobs from {old} stopped: {len(failed)} could not be copied — they stay there; next start tries again.\n"
                  + "\n".join(failed[:20]), flush=True)
            return
        target = old.with_name(f"{old.name}.migrated-{datetime.now():%Y-%m-%d}")
        n = 2
        while target.exists():
            target = old.with_name(f"{old.name}.migrated-{datetime.now():%Y-%m-%d}-{n}")
            n += 1
        old.rename(target)
        write_json(self.root / ".migrated-from-v0.json", {**self.migration, "renamed_to": str(target)})
        print(f"Moved {copied} job(s) from {old} to {self.root}; the old folder is now {target}.", flush=True)

    def cleanup(self, job_age_s: float, upload_age_s: float, keep: Callable[[Job], bool] = lambda job: False) -> None:
        """Delete old jobs and uploads; ``keep(job)`` spares a job (e.g. its backup hasn't been made yet). What to
        delete is decided first, without the jobs' lock (``keep`` may look at the backup folder on a NAS), which is then
        held only to delete."""
        now = time.time()
        doomed = []
        for job in list(self.jobs.values()):
            limit = job_age_s if job.record else 3600
            if job.status not in ACTIVE and now - job.created > limit and (not job.record or now - job.age_from() > limit) \
                    and not keep(job):
                doomed.append(job)
        gone = []
        with self.lock:
            for job in doomed:
                if self.jobs.get(job.id) is job and job.status not in ACTIVE:
                    del self.jobs[job.id]
                    shutil.rmtree(job.workdir, ignore_errors=True)
                    gone.append(job.id)
        self.store.remove(gone)
        for root, limit in ((self.root, job_age_s), (self.live_root, 3600)):
            for d in root.iterdir():
                if not d.is_dir() or d.name in self.jobs or now - d.stat().st_mtime <= limit:
                    continue
                if root == self.root and record_file(d) is not None:
                    # a job's folder whose record couldn't be read (Settings → Jobs & backup lists it): never deleted
                    # unseen — it was never backed up either
                    problem = f"{d.name}: its record can't be read"
                    if problem not in self.store.problems:
                        self.store.problems.append(problem)
                    continue
                shutil.rmtree(d, ignore_errors=True)
        self.uploads.cleanup(upload_age_s)

    def delete(self, doomed: list[Job]) -> None:
        """Remove finished jobs from the history and delete their files (running ones are left alone)."""
        gone = []
        with self.lock:
            for job in doomed:
                if job is not None and job.status not in ACTIVE and self.jobs.get(job.id) is job:
                    del self.jobs[job.id]
                    shutil.rmtree(job.workdir, ignore_errors=True)
                    gone.append(job.id)
        self.store.remove(gone)

    def rename_user(self, old: str, new: str) -> int:
        """Every job run under ``old`` (any capitals) is now under ``new``; returns how many."""
        with self.lock:
            hit = [j for j in self.jobs.values() if j.user and j.user.casefold() == old.casefold()]
            for j in hit:
                j.user = new
                if j.status not in ACTIVE:  # a running job saves itself when it finishes
                    j.save_meta()
        return len(hit)

    # ---- queries ----
    def get(self, jid: str) -> Job | None:
        return self.jobs.get(jid) if _valid_id(jid) else None

    def recent(self, limit: int = 100, tool_id: str | None = None) -> list[Job]:
        jobs = [j for j in self.jobs.values() if j.record and (tool_id is None or j.tool_id == tool_id)]
        return sorted(jobs, key=lambda j: j.created, reverse=True)[:limit]

    def active(self) -> list[Job]:
        return [j for j in self.jobs.values() if j.status in ACTIVE]

    # ---- uploads kept with their jobs ----
    def _restore_upload(self, uid: str) -> bool:
        """An expired upload that a job kept a copy of (in its ``inputs/``) is put back, so a job can be run again —
        only from the job that first used it: a later job (one a computer sent, say) can't swap in a file of its own
        under a colleague's upload."""
        for job in sorted(self.jobs.values(), key=lambda j: j.created):
            if not job.record or uid not in job._kept_upload_ids():
                continue
            for entries in job.inputs.values():
                for e in entries if isinstance(entries, list) else []:
                    if not (isinstance(e, dict) and e.get("id") == uid and e.get("kept")):
                        continue
                    src = (job.workdir / str(e.get("path") or "")).resolve()
                    if job.workdir.resolve() not in src.parents or not src.is_file():
                        continue
                    dest = self.uploads.root / uid
                    dest.mkdir(parents=True, exist_ok=True)
                    tmp = dest / f".{src.name}.tmp"
                    shutil.copy2(src, tmp)
                    tmp.rename(dest / safe_filename(str(e.get("name") or src.name)))
                    return True
            return False  # the first job that kept it can't give it back: no other job may
        return False

    def _keep_inputs(self, job: Job, tool: Tool, always: bool = False) -> None:
        """Copy the job's uploaded files into ``inputs/<input name>/`` (up to KEEP_INPUTS_BYTES in total; beyond
        that only their names, sizes and checksums are kept). ``always``: whatever their size (a client's job waiting
        for the server: its files are sent from there)."""
        found = []
        for inp in tool.inputs:
            if not isinstance(inp, FileInput):
                continue
            ids = job.params.get(inp.name) or []
            for uid in ids if isinstance(ids, list) else [ids]:
                try:
                    found.append((inp.name, self.uploads.get(str(uid))))
                except ToolError:
                    pass
        keep = always or sum(up.size for _, up in found) <= KEEP_INPUTS_BYTES
        inputs: dict[str, list] = {}
        for name, up in found:
            h = hashlib.sha256()
            with up.path.open("rb") as f:
                for chunk in iter(lambda: f.read(1024 * 1024), b""):
                    h.update(chunk)
            entry = {"id": up.id, "name": up.name, "size": up.size, "sha256": h.hexdigest(), "kept": False, "path": ""}
            if keep:
                folder = job.workdir / "inputs" / safe_filename(name)
                folder.mkdir(parents=True, exist_ok=True)
                dest, n = folder / up.name, 2
                while dest.exists():
                    dest = folder / f"{Path(up.name).stem}-{n}{Path(up.name).suffix}"
                    n += 1
                shutil.copy2(up.path, dest)
                entry.update(kept=True, path=dest.relative_to(job.workdir).as_posix())
            inputs.setdefault(name, []).append(entry)
        job.inputs = inputs

    # ---- running ----
    def new_id(self) -> str:
        """A new job's id; on a client with the client's short name after it."""
        return _new_id() + (f"-{self.device_short}" if self.device_short else "")

    def submit(self, tool: Tool, raw: dict, prefs: dict | None = None, keyword: str = "", parent: str = "", title: str = "",
               job_id: str = "", account: str | None = None, device: str = "", start: bool = True) -> Job:
        """Run ``tool``. ``job_id``, ``account``, ``device``: a job a client made (mister_plis/sync); ``start``: False
        keeps it waiting (a client's job for the server, sent when the server is reached)."""
        from .updater import RUNNING
        from . import __version__, storage

        if storage.moving.is_set() and (bool(tool.history) or not start):
            raise ToolError("The storage folder is being moved — run it again in a few minutes.")
        if job_id and (not _valid_id(job_id) or job_id in self.jobs or (self.root / job_id).exists()):
            raise ToolError("A job with that id is here already.")
        jid = job_id or self.new_id()
        record = bool(tool.history) or not start
        job = Job(
            id=jid, tool_id=tool.id, tool_name=tool.name, params=raw, record=record,
            workdir=(self.root if record else self.live_root) / jid,
            prefs=dict(prefs or DEFAULT_PREFS), user=clean_text((prefs or {}).get("name"), 60),
            account=signed_in_account.get() if account is None else account, device=device or self.device_name,
            keyword=clean_text(keyword, 60), parent=parent if _valid_id(parent or "") else "", title=clean_text(title, 120),
            provenance={"tool": {"id": tool.id, "name": tool.name, "source": getattr(tool, "source", ""),
                                 "source_url": getattr(tool, "source_url", ""),
                                 "commit": getattr(tool, "source_commit", "") or RUNNING.get("commit", ""),
                                 **({"needs": list(tool.needs)} if getattr(tool, "needs", ()) else {})},
                        "base": {"version": __version__, "commit": RUNNING.get("commit", "")}},
        )
        if record:
            job.store = self.store
        for inp in tool.inputs:
            if isinstance(inp, FileInput):
                ids = raw.get(inp.name) or []
                ids = ids if isinstance(ids, list) else [ids]
                job.files[inp.name] = []
                for uid in ids:
                    try:
                        job.files[inp.name].append({"id": uid, "name": self.uploads.get(uid).name})
                    except ToolError:
                        pass
        job.ctx = RunContext(jid, job.workdir, tool_id=job.tool_id)
        with self.lock:
            self.jobs[jid] = job
            if not record:  # keep memory bounded for chatty live tools
                live = [j for j in self.jobs.values() if not j.record and j.status not in ACTIVE]
                for old in sorted(live, key=lambda j: j.created)[:-200]:
                    del self.jobs[old.id]
        if record:  # the uploads it uses become files of the job (a runner elsewhere finds them with the job)
            try:
                self._keep_inputs(job, tool, always=not start)
            except OSError as e:
                job.status, job.error, job.finished = "failed", f"Couldn't keep the job's input files: {e}", time.time()
                job.save_meta()
                job.done.set()
                return job
        if not start:
            job.status, job.saved_message = WAITING, "Waiting for the lab's server: it is sent when this computer reaches it."
            job.done.set()
            job.save_meta()
            return job
        job.save_meta()
        self.runner.start(self.spec(job, tool), tool, self)
        return job

    def adopt(self, job_id: str) -> Job | None:
        """Take in a job whose finished folder was just put into the jobs folder (one a client sent, or one a client
        received from the server): it is listed, and its record read when needed."""
        rec = self.store.read(job_id)
        if rec is None:
            return None
        self.store.save(rec, self.root / job_id)
        row = self.store.rows.get(job_id)
        if row is None:
            return None
        job = Job.from_row(row, self.root / job_id, loader=lambda: self.store.read(job_id), on_load=self._on_load)
        job.store = self.store
        with self.lock:
            self.jobs[job_id] = job
        return job

    def forget(self, job_id: str) -> None:
        """Drop a job from the list without touching its folder (the caller moves or removes it)."""
        with self.lock:
            self.jobs.pop(job_id, None)
        self.store.remove([job_id])

    def spec(self, job: Job, tool: Tool) -> JobSpec:
        """The job as a runner gets it."""
        if job.record:
            inputs = {name: [{"id": e.get("id"), "name": e.get("name"), "path": e.get("path") or ""} for e in entries]
                      for name, entries in job.inputs.items()}
        else:
            inputs = {}
            for name, entries in job.files.items():
                rows = []
                for e in entries:
                    try:
                        up = self.uploads.get(str(e.get("id")))
                        rows.append({"id": up.id, "name": up.name, "path": f"uploads/{up.id}/{up.path.name}"})
                    except ToolError:
                        pass
                inputs[name] = rows
        try:
            workdir = job.workdir.relative_to(self.storage_path).as_posix()
        except ValueError:  # a live folder elsewhere (tests)
            workdir = job.workdir.as_posix()
        tool_info = job.provenance.get("tool", {})
        return JobSpec(job_id=job.id, tool_id=tool.id, tool_source=getattr(tool, "source", "") or "",
                       tool_commit=tool_info.get("commit", ""), params=dict(job.params), inputs=inputs,
                       prefs=dict(job.prefs), record=job.record, workdir=workdir, needs=list(getattr(tool, "needs", ())),
                       tool_name=job.tool_name, created=job.created, user=job.user, keyword=job.keyword)

    # ---- RunnerEvents: what the runner reports (mister_plis/runners.py) ----
    def context(self, job_id: str) -> RunContext:
        ctx = self.jobs[job_id].ctx
        assert ctx is not None
        return ctx

    def started(self, job_id: str) -> None:
        job = self.jobs[job_id]
        job.status = "running"
        job.started = time.time()
        job.ctx.message = ""
        job.save_meta()

    def loaded(self, job_id: str, commit: str) -> None:
        """The job's own process loaded its tool at ``commit`` (the source's code on disk, which may be newer than what
        the server loaded at its start): that is the code the job records."""
        job = self.jobs.get(job_id)
        if job is not None and isinstance(job.provenance.get("tool"), dict):
            job.provenance["tool"]["commit"] = commit

    def recording(self, job_id: str, book: dict) -> None:
        self.jobs[job_id].phrases = book

    def upload(self, upload_id: str):
        return self.uploads.get(upload_id)

    def render(self, job_id: str, result: Any) -> list[dict]:
        return render_outputs(self.jobs[job_id], result)

    def finished(self, job_id: str, outputs: list[dict] | None, error: str, trace: str, status: str) -> None:
        job = self.jobs.get(job_id)
        if job is None:
            return
        try:
            ctx = job.ctx
            if outputs is not None:
                job.outputs = outputs
            job.status = status
            if error:
                job.error = error
            if trace:
                job.traceback = trace
            job.finished = time.time()
            if ctx is not None:
                job.saved_logs = ctx.logs
                job.saved_progress = ctx.progress_value
                job.saved_message = ctx.message
            job.save_meta()
        except Exception as e:  # noqa: BLE001 - the job is over all the same: its page must not wait for ever
            job.error = (job.error + "\n" if job.error else "") + f"The job's record couldn't be saved: {e}"
            print(f"job {job_id}: the record couldn't be saved: {e}", file=sys.stderr, flush=True)
        finally:
            job.done.set()
        if job.record and self.on_finished is not None:
            try:
                self.on_finished(job)
            except Exception as e:  # noqa: BLE001 - the job is over all the same
                print(f"job {job_id}: {e}", file=sys.stderr, flush=True)

    def set_title(self, job: Job, title: str) -> None:
        """Give a job a title (or change it); kept with the job."""
        job.title = clean_text(title, 120)
        if job.status not in ACTIVE:
            job.save_meta()

    def wait(self, job: Job, timeout: float) -> None:
        job.done.wait(timeout)

    def cancel(self, job: Job) -> None:
        if job.status == WAITING:  # a client's job for the server, not sent yet: it won't be
            job.status, job.finished, job.saved_message = "cancelled", time.time(), ""
            job.save_meta()
            return
        if job.status in ACTIVE and job.ctx:
            job.ctx.cancel()
            self.runner.cancel(job.id)
            if job.status == "queued":
                job.status = "cancelled"

    def file_path(self, job: Job, rel: str) -> Path | None:
        p = (job.workdir / rel).resolve()
        work = job.workdir.resolve()
        if work in p.parents and p.is_file():
            return p
        return None
