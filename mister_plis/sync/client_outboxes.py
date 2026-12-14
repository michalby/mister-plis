"""The sync client's three outboxes (mister_plis/sync/client.py): what waits here until the lab's server can be
reached — the jobs this computer keeps for the server to run, labels for the lab's printer, and feedback."""

from __future__ import annotations

import secrets
import time

from ..errors import ToolError
from . import manifest
from .client_transfer import Offline, Refused, _close

LABEL_STALE = 12 * 3600  # labels kept longer than this wait for the person ("print anyway?"): a late print surprises
LABELS_MAX = 200  # labels prints kept at most
FEEDBACK_MAX = 200  # feedback items waiting for the server, at most


class Outboxes:
    """Part of :class:`~mister_plis.sync.client.SyncClient`."""

    # ---- jobs this client keeps for the server to run ----
    def _remote_step(self, phase: str, c, _client) -> None:
        if phase != "push":
            return
        sent = self.state()["remote"]
        for job in sorted(self.waiting(), key=lambda j: j.created):
            if job.id in sent:
                continue
            job.load()
            files: dict[str, list] = {}
            for name, entries in (job.inputs or {}).items():
                for e in entries if isinstance(entries, list) else []:
                    path = job.workdir / str(e.get("path") or "")
                    if not e.get("kept") or not path.is_file():
                        self._give_up(job, "A file of this job is no longer on this computer, so it can't be sent.")
                        break
                    uid = self.upload_file(c, f"{job.id}/{e['path']}", path, path.stat().st_size, manifest.sha256(path))
                    files.setdefault(name, []).append({"upload": uid, "id": e.get("id"), "name": e.get("name") or path.name,
                                                       "size": path.stat().st_size, "sha256": manifest.sha256(path)})
                else:
                    continue
                break
            else:
                try:
                    r = self._call(c, "POST", "/remote-jobs", json={
                        "id": job.id, "tool_id": job.tool_id, "params": job.params, "files": files, "keyword": job.keyword,
                        "title": job.title, "prefs": {k: v for k, v in (job.prefs or {}).items() if isinstance(v, str)}})
                except Refused:
                    raise  # this computer was removed or must sign in again: the sync says so, the job waits
                except ToolError as e:
                    if getattr(e, "status", 0) in (409, 422):  # the server can't run it (no such tool, an id taken…)
                        self._give_up(job, str(e))
                    else:  # for now only (a restart, the storage folder moving): sent again at the next sync
                        self.problems.append(str(e))
                    continue
                with self.state_lock:
                    st = self.state()
                    st["remote"][job.id] = time.time()
                    st["uploads"] = {k: v for k, v in st["uploads"].items() if not k.startswith(job.id + "/")}
                    self.save(st)
                job.saved_message = "Queued on the lab's server." if r.get("status") == "queued" else "Running on the lab's server."
                job.save_meta()

    def _give_up(self, job, why: str) -> None:
        job.status, job.error, job.finished, job.saved_message = "failed", why, time.time(), ""
        job.save_meta()

    # ---- labels for the lab's printer: printed by the server, kept here while it can't be reached ----
    def print_labels(self, body: dict) -> str:
        """Labels from a client are printed by the lab's server, on its printer. When the server can't be reached
        they wait in the queue and are printed at the next sync."""
        labels = body.get("labels") if isinstance(body, dict) else None
        if not isinstance(labels, list) or not labels:
            raise ToolError("No labels sent.")
        body = {**body, "id": secrets.token_hex(8)}
        try:
            c, _ = self._open()
        except Offline:
            return self.queue_labels(body)
        try:
            return str(self._call(c, "POST", "/labels", json=body).get("message") or "")
        except Offline:
            return self.queue_labels(body)
        finally:
            _close(c)

    def print_receipt(self, body: dict) -> str:
        """A protocol's receipt is printed by the lab's server, on its receipt printer — now or not at all: a receipt
        is taken to the bench at once, so it doesn't wait in a queue."""
        if not self.paired:
            raise ToolError("Receipts are printed by the lab's server: connect this computer to it first.")
        try:
            c, _ = self._open()
        except Offline:
            raise ToolError("Receipts are printed by the lab's server, which this computer can't reach now.") from None
        try:
            return str(self._call(c, "POST", "/receipt", json=body).get("message") or "")
        except Offline:
            raise ToolError("Receipts are printed by the lab's server, which this computer can't reach now.") from None
        finally:
            _close(c)

    def queue_labels(self, body: dict) -> str:
        if not self.paired:
            raise ToolError("Labels are printed by the lab's server: connect this computer to it first.")
        labels = [d for d in body.get("labels") or [] if isinstance(d, dict)]
        first = next((str(d.get("name") or "").strip() for d in labels if str(d.get("name") or "").strip()), "")
        item = {"id": str(body.get("id") or secrets.token_hex(8)), "at": time.time(), "body": body, "count": len(labels),
                "title": first[:120], "error": "", "held": False, "confirmed": False}
        with self.state_lock:
            st = self.state()
            if len(st["labels"]) >= LABELS_MAX:
                raise ToolError("Too many labels wait for the lab's server already: sync, or remove some from the queue.")
            st["labels"].append(item)
            self.save(st)
        return "The lab's server can't be reached now: the labels wait in the queue and are printed at the next sync."

    def _labels_step(self, phase: str, c, _client) -> None:
        if phase != "push" or self.held:
            return
        now = time.time()
        for item in list(self.state()["labels"]):
            if item.get("held") or item.get("error"):
                continue  # waits for the person: print anyway, or remove
            if now - float(item.get("at") or 0) > LABEL_STALE and not item.get("confirmed"):
                self._label_set(item["id"], held=True)
                continue
            try:
                self._call(c, "POST", "/labels", json={**item["body"], "id": item["id"]})
            except ToolError as e:  # no printer, the tape… : the person decides (try again, or remove)
                self._label_set(item["id"], error=str(e))
                continue
            self._label_drop(item["id"])

    def _label_set(self, lid: str, **changes) -> None:
        with self.state_lock:
            st = self.state()
            for item in st["labels"]:
                if item.get("id") == lid:
                    item.update(changes)
            self.save(st)

    def _label_drop(self, lid: str) -> bool:
        with self.state_lock:
            st = self.state()
            before = len(st["labels"])
            st["labels"] = [i for i in st["labels"] if i.get("id") != lid]
            self.save(st)
            return len(st["labels"]) < before

    def label_action(self, lid: str, action: str) -> None:
        """``print``: a held or failed print goes out at the next sync (at once when the server is reachable);
        ``remove``: it never prints."""
        if not any(i.get("id") == lid for i in self.state()["labels"]):
            raise ToolError("No such labels in the queue.")
        if action == "remove":
            self._label_drop(lid)
        elif action == "print":
            self._label_set(lid, held=False, error="", confirmed=True)
            self.wake()
        else:
            raise ToolError("Choose print or remove.")

    # ---- feedback for the lab's Feedback list: sent with the sync ----
    def send_feedback(self, kind: str, text: str, user: str = "", page: str = "", where: str = "") -> bool:
        """Feedback written on this computer goes onto the lab's server's Feedback list: at once when the server can be
        reached, else with the next sync. Returns whether it was sent now."""
        from ..feedback import make_item

        if not self.paired:
            raise ToolError("Feedback goes to the lab's server: connect this computer to it first.")
        item = make_item(kind, text, user, page, where)
        item["device"] = self.device_name
        with self.state_lock:
            st = self.state()
            if len(st["feedback"]) >= FEEDBACK_MAX:
                raise ToolError("Too much feedback waits for the lab's server already: sync first.")
            st["feedback"].append(item)
            self.save(st)
        try:
            c, _ = self._open()
        except (Offline, ToolError):
            return False
        try:
            return self._send_feedback(c, item)
        except Offline:
            return False
        finally:
            _close(c)

    def _send_feedback(self, c, item: dict) -> bool:
        try:
            self._call(c, "POST", "/feedback", json=item)
        except ToolError as e:  # a server too old to take it, or it refused: it waits, the reason shown in the queue
            self._feedback_set(item["id"], error=str(e))
            return False
        with self.state_lock:
            st = self.state()
            st["feedback"] = [i for i in st["feedback"] if i.get("id") != item["id"]]
            self.save(st)
        return True

    def _feedback_set(self, fid: str, **changes) -> None:
        with self.state_lock:
            st = self.state()
            for i in st["feedback"]:
                if i.get("id") == fid:
                    i.update(changes)
            self.save(st)

    def _feedback_step(self, phase: str, c, _client) -> None:
        if phase != "push":
            return
        for item in list(self.state()["feedback"]):
            self._send_feedback(c, {k: v for k, v in item.items() if k != "error"})
