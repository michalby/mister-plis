"""Time Machine and the clients (Module.sync).

Time Machine stays on the lab's server: a client can't browse it. What a client gets is small — the lab's projects
(id, name, colour) and the ids of the jobs kept in Time Machine — so it can show which of its jobs are kept and offer
"Add to Time Machine" with a project — one of the lab's, or a new one named on the client. Pressed on a client, that
button keeps a request in the client's outbox (``<data>/modules/timemachine/client-outbox.json``); the sync sends it
after the job itself, and the server adds the job (as the person, into the projects chosen, making the new ones then)
once it has the finished job. Until then the request waits in the
client's queue (the *Lab server* page), where it can be removed.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import secrets
import threading
import time
from pathlib import Path

from mister_plis.errors import ToolError
from mister_plis.jobs import clean_text
from mister_plis.jobstore import write_json
from mister_plis.modules import SyncSpec

SNAPSHOT = "client-snapshot.json"
OUTBOX = "client-outbox.json"
NEW = "new:"  # a project named on a client that the server makes with the first addition into it (its id there: "new:<name>")


def _name(name) -> str:
    return clean_text(name, 80)


# ---- on the server ------------------------------------------------------------------------------------------------------

def _lab_view(tm) -> dict:
    projects = [{"id": p["id"], "name": p.get("name", ""), "color": p.get("color", "")} for p in tm.projects()]
    return {"projects": projects, "kept": sorted(tm._entries)}


def revision(tm) -> str:
    return hashlib.sha256(json.dumps(_lab_view(tm), sort_keys=True).encode()).hexdigest()[:20]


def snapshot(tm) -> tuple[str, bytes]:
    view = _lab_view(tm)
    rev = hashlib.sha256(json.dumps(view, sort_keys=True).encode()).hexdigest()[:20]
    return rev, gzip.compress(json.dumps({"format": 1, **view}).encode())


def apply_ops(tm, ops: list, person) -> list:
    """Add a client's jobs to Time Machine, as its person. A job not on the server yet (or still running) waits:
    the client sends the request again at its next sync."""
    out = []
    for op in ops:
        oid = op.get("id")
        if op.get("kind") != "add":
            out.append({"id": oid, "status": "refused", "why": "Time Machine takes only additions from a computer."})
            continue
        job = tm.jobs.get(str(op.get("job") or ""))
        if job is None or job.status not in ("done", "failed", "cancelled"):
            out.append({"id": oid, "status": "waiting"})
            continue
        try:
            for name in [n for n in map(_name, op.get("new_projects") or []) if n]:  # named on the client: made now
                if not any(p["name"].lower() == name.lower() for p in tm.projects()):  # (or made meanwhile: that one)
                    tm.create_project(name, by=getattr(person, "name", "") or str(op.get("by") or ""))
            by_name = {p["name"].lower(): p["id"] for p in tm.projects()}
            wanted = [*(op.get("projects") or []), *(by_name.get(_name(n).lower(), "") for n in op.get("new_projects") or [])]
            projects = [p for p in dict.fromkeys(wanted) if p in by_name.values()]  # a project removed meanwhile: left out
            entry = tm.add(job, getattr(person, "name", "") or str(op.get("by") or ""), projects=projects)
            if entry.get("already") and projects:
                tm.assign([job.id], add=projects, by=getattr(person, "name", ""))
        except ToolError as e:
            out.append({"id": oid, "status": "refused", "why": str(e)})
            continue
        out.append({"id": oid, "status": "applied"})
    return out


# ---- on a client ----------------------------------------------------------------------------------------------------------

class ClientTimeMachine:
    """Time Machine on a client: the lab's projects and kept jobs (from the server), and the additions waiting."""

    on_client = True

    def __init__(self, data: Path, jobs):
        self.root = data
        self.jobs = jobs
        self.lock = threading.Lock()

    def _read(self, name: str, key: str):
        try:
            d = json.loads((self.root / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return [] if key != "*" else {}
        if key == "*":
            return d if isinstance(d, dict) else {}
        v = d.get(key) if isinstance(d, dict) else None
        return v if isinstance(v, list) else []

    def _write_outbox(self, ops: list) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        write_json(self.root / OUTBOX, {"format": 1, "ops": ops})

    # what the server said, and the projects named here that wait to be made there
    def projects(self) -> list[dict]:
        lab = [p for p in self._read(SNAPSHOT, "projects") if isinstance(p, dict) and p.get("id")]
        names = {str(p.get("name", "")).lower() for p in lab}
        waiting = dict.fromkeys(n for o in self.ops() for n in map(_name, o.get("new_projects") or []) if n and n.lower() not in names)
        return lab + [{"id": NEW + n, "name": n, "color": "", "waiting": True} for n in waiting]

    def has(self, job_id: str) -> bool:
        return job_id in set(self._read(SNAPSHOT, "kept"))

    # the additions this client keeps for the server
    def ops(self) -> list[dict]:
        return [o for o in self._read(OUTBOX, "ops") if isinstance(o, dict) and o.get("id")]

    def waiting_for(self, job_id: str) -> dict | None:
        return next((o for o in self.ops() if o.get("job") == job_id), None)

    def request_add(self, job, projects=(), by: str = "", new_project: str = "") -> dict:
        """Keep an addition for the server: into the lab's ``projects`` (ids) and/or a ``new_project`` named here, which
        the server makes when the addition reaches it (one of the lab's with that name is used instead)."""
        if job.status != "done":
            raise ToolError("Only finished jobs with results can be kept in Time Machine.")
        if not job.record:
            raise ToolError("This tool's results are not kept in the job history, so they can't go to Time Machine.")
        if self.has(job.id):
            return {"already": True}
        known = self.projects()
        names = {p["id"]: p.get("name", "") for p in known}
        asked = [str(p) for p in dict.fromkeys(projects or [])]
        if any(p not in names for p in asked):
            raise ToolError("No such project.")
        new = [p[len(NEW):] for p in asked if p.startswith(NEW)]  # named here before, still waiting to be made
        chosen = [p for p in asked if not p.startswith(NEW)]
        if new_project:
            name = _name(new_project)
            if not name:
                raise ToolError("Give the project a name.")
            same = next((p for p in known if p.get("name", "").lower() == name.lower()), None)
            if same is None:
                new.append(name)
            elif same["id"].startswith(NEW):
                new.append(same["name"])
            else:
                chosen.append(same["id"])  # the lab has a project with that name already: that one
        chosen, new = list(dict.fromkeys(chosen)), list(dict.fromkeys(new))
        with self.lock:
            ops = [o for o in self.ops() if o.get("job") != job.id]  # asked again: the new choice of projects wins
            label = job.title or job.tool_name or job.tool_id
            where = ", ".join([*(names[p] for p in chosen), *(f"{n} (new)" for n in new)])
            op = {"id": f"{time.strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(4)}", "kind": "add", "job": job.id,
                  "projects": chosen, "new_projects": new, "by": by, "at": time.time(), "error": "",
                  "title": f"Time Machine: {label}" + (f" → {where}" if where else "")}
            ops.append(op)
            self._write_outbox(ops)
        return {"queued": True, "op": op}

    def cancel(self, op_or_job: str) -> bool:
        with self.lock:
            ops = self.ops()
            keep = [o for o in ops if op_or_job not in (o.get("id"), o.get("job"))]
            self._write_outbox(keep)
            return len(keep) < len(ops)

    # the hooks the module's other code asks of either Time Machine
    def root_for_job(self, job) -> str:
        return ""

    def all(self) -> list:
        return []

    def people(self) -> list:
        return []

    def rename_person(self, old: str, new: str, by: str = "") -> int:
        return 0


def apply_snapshot(ctm: ClientTimeMachine, rev: str, data) -> None:
    raw = data.read_bytes() if isinstance(data, Path) else data  # the sync hands over the downloaded file (small here)
    d = json.loads(gzip.decompress(raw).decode("utf-8"))
    ctm.root.mkdir(parents=True, exist_ok=True)
    write_json(ctm.root / SNAPSHOT, {"format": 1, "revision": rev, "projects": d.get("projects") or [],
                                     "kept": d.get("kept") or []})


def pending_ops(ctm: ClientTimeMachine) -> list:
    """The additions to send: not the ones the server refused (they wait for the person: remove them)."""
    return [o for o in ctm.ops() if not o.get("error")]


def ops_done(ctm: ClientTimeMachine, results: list) -> None:
    by_id = {r.get("id"): r for r in results if isinstance(r, dict)}
    with ctm.lock:
        keep = []
        for op in ctm.ops():
            r = by_id.get(op["id"])
            if r is None or r.get("status") == "waiting":
                keep.append(op)
            elif r.get("status") == "refused":
                keep.append({**op, "error": str(r.get("why") or "Refused by the lab's server.")})
            # applied: done (the job shows as kept once the server's list comes, in this same sync)
        ctm._write_outbox(keep)


def queue_items(ctm: ClientTimeMachine) -> list:
    return [{"id": o["id"], "title": o.get("title", ""), "at": o.get("at") or 0, "job": o.get("job", ""),
             "state": "failed" if o.get("error") else "waiting", "message": o.get("error", ""), "cancel": True}
            for o in ctm.ops()]


def cancel_op(ctm: ClientTimeMachine, op_id: str) -> bool:
    return ctm.cancel(op_id)


SYNC = SyncSpec(on_client="copy", revision=revision, snapshot=snapshot, apply_snapshot=apply_snapshot,
                pending_ops=pending_ops, apply_ops=apply_ops, ops_done=ops_done, queue_items=queue_items,
                cancel_op=cancel_op)
