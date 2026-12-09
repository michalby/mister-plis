"""The sync engine on a client (``role = "client"``).

The client always starts the sync, and only when it can reach the lab's server: it sends the jobs it ran (their files
in pieces that resume after a broken connection, then the record), sends the jobs it keeps for the server to run and
the labels it keeps for the lab's printer and the feedback written here, takes in its person's jobs from the server, and keeps the newest
:attr:`keep_jobs` of them. Everything that waits to be sent is listed by :meth:`SyncClient.queue`. The steps of the tool sources and
the modules join in through :attr:`SyncClient.steps`.

What it remembers is in ``<data>/sync/client.json`` (FORMATS.md §19); the device's token in
``<instance>/secrets/sync-token.json``, readable by this computer's user only.
"""

from __future__ import annotations

import json
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable
from urllib.parse import quote, unquote, urlsplit

from ..accounts import _write_private
from ..errors import ToolError
from ..jobs import ACTIVE, WAITING, _valid_id
from ..jobstore import folder_size, write_json
from . import SYNC_API, manifest

PREFIX = "/api/sync/v1"
FORMAT = 1
CHUNK = 8 * 1024 * 1024  # the size of each piece of an upload
INTERVAL = 120  # seconds between syncs while nothing asks for one sooner
WATCHING = 15  # …while a job of this client is out on the server: its results come back soon after it finishes
LABEL_STALE = 12 * 3600  # labels kept longer than this wait for the person ("print anyway?"): a late print surprises
LABELS_MAX = 200  # labels prints kept at most
FEEDBACK_MAX = 200  # feedback items waiting for the server, at most
PIP_RETRY_SECONDS = 6 * 3600  # a tool source's packages that couldn't be installed: tried again after this


class Offline(Exception):
    """The lab's server can't be reached (no network, not the lab's network, the server is off)."""


class Refused(ToolError):
    """The server refused this computer's token (401): removed, or its person must sign in again."""


def process_alive(pid: int) -> bool:
    """Whether ``pid``, the app that started this process, still runs (on Windows by its handle)."""
    if pid <= 0:
        return False
    import os
    import sys

    if sys.platform == "win32":  # pragma: no cover - Windows only
        import ctypes

        k = ctypes.windll.kernel32
        handle = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(handle, ctypes.byref(code))
        k.CloseHandle(handle)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    return os.getppid() == pid  # the app started this one: once it is gone, this process has another parent


def watch_shell(pid: int, stop: Callable[[], None], every: float = 3.0) -> threading.Thread:
    """Stop MISTER PLIS when the client app that started it is gone (it crashed, or was killed): otherwise it would go
    on syncing beside the next one the app starts. The app names itself in MISTER_PLIS_SHELL_PID (docs/CLIENT.md)."""

    def loop() -> None:  # pragma: no cover - a background thread
        while process_alive(pid):
            time.sleep(every)
        print("The MISTER PLIS app that started this is gone: stopping.", flush=True)
        stop()

    t = threading.Thread(target=loop, name="watch-shell", daemon=True)
    t.start()
    return t


def http_connect(address: str, token: str | None):
    """An HTTP client for the server at ``address`` (tests pass FastAPI's TestClient instead)."""
    import httpx

    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return httpx.Client(base_url=address, headers=headers, timeout=httpx.Timeout(30.0, read=300.0), follow_redirects=False)


def clean_address(text: str) -> str:
    """``labserver:8000`` → ``http://labserver:8000``; an address with a path or a user name is refused."""
    text = str(text or "").strip().rstrip("/")
    if not text:
        raise ToolError("Type the lab server's address, e.g. https://labserver.tail1234.ts.net or http://192.168.1.20:8000.")
    if "://" not in text:
        text = "http://" + text
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.path not in ("", "/"):
        raise ToolError("That isn't a server's address (e.g. http://192.168.1.20:8000).")
    return f"{parts.scheme}://{parts.netloc}"


def plain_http(address: str) -> bool:
    """An address whose traffic (the device's token, the tools a client runs) anyone on the way could read or change:
    http to another computer, outside a VPN that encrypts it (Tailscale: *.ts.net, 100.64.0.0/10)."""
    import ipaddress

    parts = urlsplit(address or "")
    host = (parts.hostname or "").lower()
    if parts.scheme != "http" or not host or host == "localhost" or host.endswith((".ts.net", ".localhost")):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return True
    return not (ip.is_loopback or ip in ipaddress.ip_network("100.64.0.0/10"))


class SyncClient:
    def __init__(self, data_path: Path, secrets_path: Path, jobs, *, connect: Callable = http_connect,
                 interval: float = INTERVAL):
        self.dir = data_path / "sync"
        self.state_file = self.dir / "client.json"
        self.token_file = secrets_path / "sync-token.json"
        self.jobs = jobs
        self.connect = connect
        self.interval = interval
        self.lock = threading.Lock()  # one sync at a time
        self.state_lock = threading.RLock()
        self.wake_event = threading.Event()
        self.tools_dir = self.dir / "tools"  # the server's tool sources, as the server has them
        self.packages_dir = self.dir / "tool-packages"  # …and their own packages
        self.on_tools: Callable[[], None] | None = None  # the tools changed: load them again (set by the app)
        # (phase "push"/"pull", conn, client) → None: the server's jobs this client sends, the tools, the modules
        self.steps: list[Callable] = [self._remote_step, self._labels_step, self._feedback_step, self._titles_step,
                                      self._tools_step, self._modules_step]
        self.modules = None  # the app's modules (Module.sync: their data on this client)
        self.changed: set[str] = set()  # kinds of change the last pull saw besides jobs ("tools", "module:<id>"…)
        self.busy = False
        self.moved: dict = {"sent": [], "got": []}  # this sync's jobs, for its notification
        self.problems: list[str] = []
        self.notifications = None  # what happened, for the person (mister_plis/notify.py; set by the app)
        self._apply_device()

    # ---- what the client remembers ----
    def state(self) -> dict:
        with self.state_lock:
            try:
                d = json.loads(self.state_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                d = {}
            if not isinstance(d, dict):
                d = {}
            d.setdefault("format", FORMAT)
            for k, v in (("server", {}), ("device", {}), ("person", {}), ("sent", {}), ("pulled", {}), ("uploads", {}),
                         ("pinned", []), ("keep_jobs", 100), ("keep_gb", 20), ("cursor", None), ("last_sync", None),
                         ("last_ok", None), ("last_error", ""), ("offline_why", ""), ("tool_where", {}), ("tool_server_ok", {}),
                         ("tool_versions", {}), ("tool_requirements", {}), ("tool_order", []), ("tool_bundled", []),
                         ("remote", {}), ("modules", {}), ("labels", []), ("feedback", []), ("lab", {}), ("held", {}), ("update_needed", ""),
                         ("titles", {}), ("retry_jobs", []), ("tool_pip_failed", {})):
                d.setdefault(k, v)
            return d

    def save(self, d: dict) -> None:
        with self.state_lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            write_json(self.state_file, d)

    def update(self, **changes) -> dict:
        with self.state_lock:
            d = self.state()
            d.update(changes)
            self.save(d)
            return d

    def _token(self) -> str:
        try:
            return str(json.loads(self.token_file.read_text(encoding="utf-8")).get("token") or "")
        except (OSError, ValueError, AttributeError):
            return ""

    @property
    def paired(self) -> bool:
        return bool(self._token() and self.state()["server"].get("address"))

    def was_paired(self) -> bool:
        """Whether this client was ever paired (it has a device name): after *Stop syncing*, its jobs stay readable."""
        return bool(self.state()["device"].get("id"))

    def lab_profile(self) -> dict:
        """What the lab's server said of its lab (hello, at each sync): ``lab_name``, ``language``, ``modules_on`` (None
        until known). Kept in the sync state (client.json)."""
        lab = self.state()["lab"]
        return {"lab_name": str(lab.get("lab_name") or ""), "language": str(lab.get("language") or ""),
                "modules_on": lab.get("modules_on") if isinstance(lab.get("modules_on"), list) else None}

    @staticmethod
    def _profile_from(hello: dict) -> dict:
        lab = hello.get("lab") if isinstance(hello.get("lab"), dict) else {}
        out = {"lab_name": str(lab.get("lab_name", hello.get("lab_name", "")) or "")}
        if lab.get("language"):
            out["language"] = str(lab["language"])
        if isinstance(lab.get("modules_on"), list):
            out["modules_on"] = [str(m) for m in lab["modules_on"]]
        return out

    @property
    def device_name(self) -> str:
        return str(self.state()["device"].get("name") or "")

    def _apply_device(self) -> None:
        """The jobs this client runs carry its name, and its short name in their ids."""
        dev = self.state()["device"]
        self.jobs.device_name = str(dev.get("name") or "")
        self.jobs.device_short = str(dev.get("short") or "")

    # ---- talking to the server ----
    @staticmethod
    def _answer(r) -> dict:
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code == 401:
            raise Refused(body.get("error") or body.get("detail")
                          or "This computer isn't paired with the lab's server (or was removed). Pair it again.")
        if r.status_code >= 400:
            err = body.get("error") or body.get("detail") or f"HTTP {r.status_code}"
            raise ToolError(str(err))
        return body if isinstance(body, dict) else {}

    def _call(self, c, method: str, path: str, **kw) -> dict:
        try:
            r = c.request(method, PREFIX + path, **kw)
        except Exception as e:  # httpx's connection errors, timeouts, refused connections
            if isinstance(e, ToolError):
                raise
            raise Offline(str(e)) from e
        return self._answer(r)

    def _open(self):
        """A connection to the server at the first of its addresses that answers, after checking it is the same
        server, speaking the same sync."""
        st = self.state()
        token = self._token()
        addresses = [st["server"].get("address")] + [a for a in st["server"].get("addresses", []) if a != st["server"].get("address")]
        last: Exception | None = None
        for address in [a for a in addresses if a]:
            c = self.connect(address, token)
            try:
                hello = self._call(c, "GET", "/hello")
            except Offline as e:
                last = e
                _close(c)
                continue
            if st["server"].get("instance_id") and hello.get("instance_id") != st["server"]["instance_id"]:
                _close(c)
                raise ToolError("Another server answers at this address, not the lab's server this computer was paired with.")
            # what the server runs, before anything else: the client app follows it (docs/CLIENT.md) — also when the two
            # sync in other ways, so that a newer server can still bring this client up to its version
            self._note_server(hello)
            if hello.get("sync_api") != SYNC_API:
                _close(c)
                newer = (hello.get("sync_api") or 0) > SYNC_API
                message = (f"The lab's server syncs in another way (version {hello.get('sync_api')}, this computer "
                           f"{SYNC_API}): update {'this app' if newer else 'the server'}.")
                self.update(update_needed="app" if newer else "server")
                raise ToolError(message)
            if self.state()["update_needed"]:
                self.update(update_needed="")
            return c, hello
        raise Offline(str(last or "no address"))

    def _note_server(self, hello: dict) -> None:
        """Remember what the server runs (its version and commit) and what it says of its lab."""
        with self.state_lock:
            st = self.state()
            st["server"] = {**st["server"], "lab_name": hello.get("lab_name", ""), "version": hello.get("version", ""),
                            "commit": hello.get("commit", "")}
            st["lab"] = {**st["lab"], **self._profile_from(hello)}
            self.save(st)

    # ---- pairing ----
    def pair(self, address: str, name: str, password: str, device: str, platform: str = "") -> dict:
        address = clean_address(address)
        c = self.connect(address, None)
        try:
            hello = self._call(c, "GET", "/hello")
            if hello.get("sync_api") != SYNC_API:
                raise ToolError("The lab's server syncs in another way: update this app or the server first.")
            r = self._call(c, "POST", "/pair", json={"name": name, "password": password, "device": device, "platform": platform})
        except Offline as e:
            raise ToolError(f"The lab's server can't be reached at {address}: {e}") from e
        finally:
            _close(c)
        _write_private(self.token_file, {"token": r["token"], "address": address})
        st = self.state()
        before = st["server"].get("instance_id") or st.get("last_instance", "")
        same = before == r.get("instance_id")
        st.update(server={"address": address, "addresses": [address], "instance_id": r.get("instance_id", ""),
                          "lab_name": hello.get("lab_name", ""), "version": hello.get("version", ""),
                          "commit": hello.get("commit", "")},
                  device=r["device"], person=r["person"], last_error="", last_instance=r.get("instance_id", ""),
                  lab=self._profile_from(hello), update_needed="")
        if not same:  # a new server: start the history over (what was sent to another server isn't on this one)
            st.update(cursor=None, sent={}, pulled={}, uploads={})
            if before and (st["labels"] or self._module_ops_waiting()):
                # labels and the modules' changes made for another lab wait: never sent to this one by themselves
                st["held"] = {"from": before, "at": time.time(), "labels": len(st["labels"]),
                              "changes": self._module_ops_waiting()}
        self.save(st)
        self._apply_device()
        return self.status()

    def unpair(self) -> None:
        """Stop syncing: the server forgets the device (when reachable); the jobs on this computer stay."""
        if self.paired:
            try:
                c, _ = self._open()
                try:
                    self._call(c, "POST", "/unpair")
                finally:
                    _close(c)
            except (Offline, ToolError):
                pass
        self.token_file.unlink(missing_ok=True)
        st = self.state()
        st.update(server={}, person={}, last_error="", last_instance=st["server"].get("instance_id") or st.get("last_instance", ""))
        self.save(st)

    def _module_ops_waiting(self) -> int:
        n = 0
        for _mid, spec, service in self.modules.sync_specs() if self.modules is not None else []:
            if spec.pending_ops is not None:
                try:
                    n += len(spec.pending_ops(service) or [])
                except Exception:  # noqa: BLE001 - a module's trouble doesn't stop pairing
                    pass
        return n

    @property
    def held(self) -> bool:
        """Labels and changes made for another lab's server wait (paired with a new one): they aren't sent."""
        return bool(self.state()["held"])

    def release_held(self, action: str) -> None:
        """``send``: what waited for the other server goes to this one after all; ``drop``: the labels are removed and
        the changes that can be taken back are."""
        if action not in ("send", "drop"):
            raise ToolError("Choose send or drop.")
        if action == "drop":
            with self.state_lock:
                st = self.state()
                st["labels"] = []
                self.save(st)
            for item in [i for i in self.queue() if i["kind"] == "change" and i.get("cancel")]:
                try:
                    self.cancel_change(item["module"], item["id"])
                except ToolError:
                    pass
        self.update(held={})
        self.wake()

    # ---- the status line ----
    def pending(self) -> list:
        """This client's finished jobs not yet received by the server."""
        sent = self.state()["sent"]
        name = self.device_name
        return [j for j in self.jobs.recent(10**9)
                if name and j.device == name and j.status not in (*ACTIVE, WAITING) and j.id not in sent]

    def waiting(self) -> list:
        return [j for j in self.jobs.recent(10**9) if j.status == WAITING]

    def status(self) -> dict:
        st = self.state()
        queue = self.queue()
        try:
            conflicts = len(self.conflicts())
        except Exception:  # noqa: BLE001 - a module's trouble doesn't break the status line
            conflicts = 0
        conflicts += sum(1 for i in queue if i["kind"] in ("label", "change") and i["state"] in ("failed", "refused", "conflict"))
        return {"paired": self.paired, "server": st["server"].get("address", ""),
                "plain_http": plain_http(st["server"].get("address", "")), "lab_name": st["server"].get("lab_name", ""),
                "person": st["person"].get("name", ""), "device": st["device"].get("name", ""),
                "last_sync": st["last_sync"], "last_ok": st["last_ok"], "last_error": st["last_error"],
                "offline": bool(st["offline_why"]), "offline_why": st["offline_why"],
                "online": bool(st["last_ok"]) and st["last_ok"] == st["last_sync"], "busy": self.busy,
                "to_send": len(self.pending()), "waiting": len(self.waiting()),
                "labels": len(st["labels"]), "queued": len(queue),
                # changes the server didn't take (someone changed the same thing) and prints it refused: the person decides
                "conflicts": conflicts,
                # paired with another lab's server: what was made for the old one waits (not sent)
                "held": dict(st["held"]),
                # "app" or "server": the two sync in other ways, one must be updated first
                "update_needed": st["update_needed"],
                "lab": self.lab_profile(),
                "keep_jobs": st["keep_jobs"],
                "keep_gb": st["keep_gb"],
                # the version of MISTER PLIS the lab's server runs: the client app installs the same commit
                # (docs/CLIENT.md), so a client never runs older or newer code than its server
                "server_version": st["server"].get("version", ""), "server_commit": st["server"].get("commit", "")}

    # ---- one sync ----
    def wake(self) -> None:
        self.wake_event.set()

    def next_wait(self) -> float:
        """How long until the next sync: sooner while a job sent to the server hasn't come back."""
        out = self.state()["remote"]
        return WATCHING if any(j.id in out for j in self.waiting()) else self.interval

    def run_forever(self) -> None:  # pragma: no cover - a background thread
        while True:
            self.wake_event.wait(self.next_wait())
            self.wake_event.clear()
            if self.paired:
                try:
                    self.sync_once()
                except Exception as e:
                    print(f"sync failed: {e}", flush=True)

    def sync_once(self) -> dict:
        if not self.paired:
            return {"ok": False, "error": "not paired"}
        if not self.lock.acquire(blocking=False):
            return {"ok": False, "busy": True}
        self.busy = True
        now = time.time()
        before = self.state()
        conflicts = len(self.conflicts())
        self.moved = {"sent": [], "got": []}
        self.problems = []  # what this sync left for the next one (a tool's packages, a job's damaged files); it goes on
        try:
            c, hello = self._open()  # notes what the server runs, at once: the app follows it even when a later step fails
            try:
                sent = self._push_jobs(c)
                for step in self.steps:
                    step("push", c, self)
                got = self._pull(c)
                for step in self.steps:
                    step("pull", c, self)
            finally:
                _close(c)
            removed = self.retention()
            problems = "\n".join(dict.fromkeys(self.problems))
            self.update(last_sync=now, last_ok=now, last_error=problems, offline_why="")
            self._notify_sync(before, True, "", self.moved["sent"], self.moved["got"], conflicts)
            return {"ok": True, "sent": sent, "received": got, "removed": removed, "problems": self.problems}
        except Offline as e:
            # not an error: away from the lab's network the work stays here and goes at the next sync. last_error
            # still says it (the app's tray reads it, SHELL_API); offline_why lets the page say it calmly
            self.update(last_sync=now, last_error=f"The lab's server can't be reached: {e}", offline_why=str(e) or "?")
            return {"ok": False, "offline": True, "error": str(e)}
        except Refused as e:
            # the server no longer takes this computer (removed, or its person must sign in): back to the sign-in,
            # with the server's address kept for it; the jobs here stay
            self.token_file.unlink(missing_ok=True)
            self.update(last_sync=now, last_error=str(e), offline_why="")
            self._notify_sync(before, False, str(e))
            return {"ok": False, "error": str(e), "signed_out": True}
        except ToolError as e:
            self.update(last_sync=now, last_error=str(e), offline_why="")
            self._notify_sync(before, False, str(e))
            return {"ok": False, "error": str(e)}
        finally:
            self.busy = False
            self.lock.release()

    def _notify_sync(self, before: dict, ok: bool, error: str, sent: list[str] = (), got: list[str] = (),
                     conflicts: int = 0) -> None:
        """Tell the person (mister_plis/notify.py): a sync that moved jobs not announced otherwise (``sent``, ``got``:
        what they are), or works again after a problem (not after being away from the lab's network); a problem when
        it starts; changes the server didn't take."""
        n = self.notifications
        if n is None:
            return
        failing = bool(before.get("last_error")) and not before.get("offline_why")

        def names(xs: list[str]) -> str:
            return ", ".join(xs[:3]) + (f" +{len(xs) - 3}" if len(xs) > 3 else "")

        if ok:
            if failing:
                n.add("sync_ok", "Syncing with the lab's server works again", link="/sync")
            elif sent or got:
                body = "Sent: {sent}. Received: {got}." if sent and got else "Sent: {sent}." if sent else "Received: {got}."
                n.add("sync_ok", "Synced with the lab's server", body, values={"sent": names(sent), "got": names(got)},
                      link="/sync")
            now = len(self.conflicts())
            if now > conflicts:
                n.add("conflicts", "Changes need a look", "{n} changes the lab's server didn't take wait for your choice.",
                      values={"n": now}, link="/sync", level="error")
        elif error != before.get("last_error"):
            n.add("sync_failed", "Syncing with the lab's server stopped", "{error}", values={"error": error[:300]},
                  translated=("error",), link="/sync", level="error")

    def _notify_back(self, job_id: str) -> None:
        """A job this computer sent to the lab's server has come back (only those: not the tools run here)."""
        job = self.jobs.get(job_id)
        if self.notifications is not None and job is not None:
            self.notifications.job_finished(job, back=True)

    # ---- sending this client's jobs ----
    def upload_file(self, c, key: str, path: Path, size: int, sha: str) -> str:
        """Send one file in pieces, resuming an upload begun before; returns the upload's id on the server."""
        st = self.state()
        known = st["uploads"].get(key)
        info = None
        if known and known.get("sha256") == sha:
            try:
                info = self._call(c, "GET", f"/uploads/{known['id']}")
            except ToolError:
                info = None
        if info is None:
            info = self._call(c, "POST", "/uploads", json={"name": path.name, "size": size, "sha256": sha})
            with self.state_lock:
                st = self.state()
                st["uploads"][key] = {"id": info["id"], "sha256": sha}
                self.save(st)
        offset = info["offset"]
        with path.open("rb") as fh:
            while not info.get("done"):
                fh.seek(offset)
                piece = fh.read(CHUNK)
                try:
                    r = c.request("PUT", f"{PREFIX}/uploads/{info['id']}", params={"offset": offset}, content=piece)
                except Exception as e:
                    raise Offline(str(e)) from e
                if r.status_code == 409:  # the server has a different amount: carry on from there
                    info = r.json()
                    offset = info["offset"]
                    continue
                info = self._answer(r)
                offset = info["offset"]
                if not piece and not info.get("done"):
                    raise ToolError(f"{path.name} changed while it was being sent; it is sent again at the next sync.")
        return info["id"]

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
            shutil.rmtree(old, ignore_errors=True)
            if dest.exists():
                dest.rename(old)
        part.rename(dest)
        shutil.rmtree(old, ignore_errors=True)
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

    def _download(self, c, job_id: str, rel: str, dest: Path, size: int) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        have = dest.stat().st_size if dest.exists() else 0
        if have == size:
            return
        if have > size:
            dest.unlink()
            have = 0
        headers = {"Range": f"bytes={have}-"} if have else {}
        try:
            with c.stream("GET", f"{PREFIX}/jobs/{job_id}/files/{rel}", headers=headers) as r:
                if r.status_code >= 400:
                    r.read()
                    self._answer(r)
                mode = "ab" if r.status_code == 206 else "wb"
                with dest.open(mode) as f:
                    for chunk in r.iter_bytes():
                        f.write(chunk)
        except ToolError:
            raise
        except Exception as e:
            raise Offline(str(e)) from e

    def _archive(self, c, path: str, **kw):
        """GET an archive (a tool source, a module's data) into a temporary file beside the client's data, streamed
        (never held in memory). → (the file, the response's headers), or (None, headers) when the server answered
        with JSON instead (nothing new). The caller removes the file."""
        self.dir.mkdir(parents=True, exist_ok=True)
        dest = self.dir / f".download-{secrets.token_hex(6)}.tar.gz"
        try:
            with c.stream("GET", PREFIX + path, **kw) as r:
                if r.status_code >= 400:
                    r.read()
                    self._answer(r)
                if r.headers.get("content-type", "").startswith("application/json"):
                    r.read()
                    return None, r.headers
                with dest.open("wb") as f:
                    for chunk in r.iter_bytes():
                        f.write(chunk)
                return dest, r.headers
        except ToolError:
            dest.unlink(missing_ok=True)
            raise
        except Exception as e:
            dest.unlink(missing_ok=True)
            raise Offline(str(e)) from e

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
        shutil.rmtree(dest, ignore_errors=True)
        part.rename(dest)

    def runs_on_server(self, tool) -> bool:
        """Whether a job of ``tool`` goes to the server: the lab says so ([tools] on_server), or this client can't run
        it (a program, a GPU it doesn't have) and the server can."""
        st = self.state()
        if not self.paired:
            return False
        if st["tool_where"].get(tool.id) == "server":
            return True
        return bool(tool.unavailable_reason()) and bool(st["tool_server_ok"].get(tool.id))

    # ---- the modules' data (Module.sync) ----
    def _modules_step(self, phase: str, c, _client) -> None:
        if self.modules is None:
            return
        specs = self.modules.sync_specs()
        if phase == "push" and self.held:
            return  # made for another lab's server: waits for the person (release_held)
        if phase == "push":
            for mid, spec, service in specs:
                if spec.pending_ops is None:
                    continue
                ops = spec.pending_ops(service)
                if ops:
                    r = self._call(c, "POST", f"/modules/{mid}/ops", json={"ops": ops})
                    if spec.ops_done is not None:
                        spec.ops_done(service, r.get("results", []))
            return
        listing = self._call(c, "GET", "/modules").get("modules", {})
        have = dict(self.state()["modules"])
        for mid, spec, service in specs:
            there = listing.get(mid)
            if not there or there.get("error") or spec.apply_snapshot is None:
                continue
            if there.get("revision") and there["revision"] == have.get(mid):
                continue
            archive, headers = self._archive(c, f"/modules/{mid}/snapshot", params={"have": have.get(mid, "")})
            if archive is None:
                continue  # the same, or nothing there yet
            rev = unquote(headers.get("x-revision", ""))  # percent-encoded by the server (a header is Latin-1 only)
            try:
                spec.apply_snapshot(service, rev, archive)
            finally:
                archive.unlink(missing_ok=True)
            have[mid] = rev
        self.update(modules=have)

    def conflicts(self) -> list[dict]:
        out = []
        for mid, spec, service in self.modules.sync_specs() if self.modules is not None else []:
            if spec.conflicts is not None:
                out += [{**c, "module": mid} for c in spec.conflicts(service)]
        return out

    def resolve(self, mid: str, cid: str, keep: str) -> None:
        for m, spec, service in self.modules.sync_specs() if self.modules is not None else []:
            if m == mid and spec.resolve is not None:
                spec.resolve(service, cid, keep)
                self.wake()
                return
        raise ToolError("No such change.")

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
                except ToolError as e:
                    self._give_up(job, str(e))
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

    # ---- what waits to be sent ----
    def queue(self) -> list[dict]:
        """Everything on this client that waits for the lab's server, oldest first: ``run`` (a job kept for the server
        to run; ``state`` ``waiting`` until sent, then ``on_server``), ``sync`` (a finished job not yet received),
        ``label`` (labels for the lab's printer: ``waiting``, ``held`` when older than :data:`LABEL_STALE`, or
        ``failed``), ``feedback`` (for the lab's Feedback list), ``change`` (a module's change, e.g. a reagent edit)."""
        st = self.state()
        out: list[dict] = []
        for j in self.waiting():
            out.append({"kind": "run", "id": j.id, "tool_id": j.tool_id, "tool_name": j.tool_name, "title": j.title, "at": j.created,
                        "state": "on_server" if j.id in st["remote"] else "waiting", "message": j.saved_message or ""})
        for j in self.pending():
            out.append({"kind": "sync", "id": j.id, "tool_id": j.tool_id, "tool_name": j.tool_name, "title": j.title, "at": j.finished or j.created,
                        "state": "waiting", "message": ""})
        for i in st["labels"]:
            out.append({"kind": "label", "id": i.get("id", ""), "title": i.get("title", ""), "count": i.get("count", 0),
                        "at": i.get("at", 0), "message": i.get("error", ""),
                        "state": "failed" if i.get("error") else "held" if i.get("held") else "waiting"})
        for i in st["feedback"]:
            out.append({"kind": "feedback", "id": i.get("id", ""), "title": " ".join(str(i.get("text") or "").split())[:120],
                        "at": i.get("created", 0), "state": "waiting", "message": i.get("error", "")})
        for mid, spec, service in self.modules.sync_specs() if self.modules is not None else []:
            if spec.queue_items is not None:
                items = spec.queue_items(service) or []
            elif spec.pending_ops is not None:
                items = spec.pending_ops(service) or []
            else:
                continue
            for op in items:
                out.append({"kind": "change", "module": mid, "id": str(op.get("id") or ""), "title": str(op.get("title") or ""),
                            "at": op.get("at") or 0, "state": str(op.get("state") or "waiting"),
                            "message": str(op.get("message") or ""),
                            "cancel": bool(op.get("cancel")) and spec.cancel_op is not None})
        return sorted(out, key=lambda e: float(e.get("at") or 0))

    def cancel_change(self, mid: str, cid: str) -> None:
        """Take a module's change out of the queue before it is sent (when the module allows it)."""
        for m, spec, service in self.modules.sync_specs() if self.modules is not None else []:
            if m == mid and spec.cancel_op is not None and spec.cancel_op(service, cid):
                return
        raise ToolError("No such change in the queue.")

    def lab_jobs(self, scope: str = "mine", limit: int = 200) -> list[dict]:
        """The person's (or the lab's) jobs on the server, while it is reachable (the list, no files)."""
        c, _ = self._open()
        try:
            return self._call(c, "GET", "/jobs", params={"scope": scope, "limit": limit}).get("jobs", [])
        finally:
            _close(c)

    def module_call(self, mid: str, name: str, fields: dict, files: list[tuple[str, bytes]] | None = None) -> dict:
        """Ask the server to do something for a module now (SyncSpec.call); a sync follows, to bring what changed."""
        try:
            c, _ = self._open()
        except Offline:
            raise ToolError("The lab's server can't be reached now: try again when this computer is on the lab's "
                            "network.") from None
        try:
            out = self._call(c, "POST", f"/modules/{quote(mid)}/call/{quote(name)}", data=fields,
                             files=[("files", (n, d)) for n, d in files or []] or None)
        except Offline:
            raise ToolError("The lab's server can't be reached now: try again when this computer is on the lab's "
                            "network.") from None
        finally:
            _close(c)
        self.wake()
        return out

    def module_file(self, mid: str, rel: str, dest: Path) -> None:
        """Download a file of a module's data from the server (SyncSpec.file) to ``dest``: whole, or not at all."""
        try:
            c, _ = self._open()
        except Offline:
            raise ToolError("The file is on the lab's server, which can't be reached now.") from None
        tmp = dest.with_name(dest.name + ".part")
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            with c.stream("GET", f"{PREFIX}/modules/{quote(mid)}/files/{quote(rel)}") as r:
                if r.status_code >= 400:
                    r.read()
                    self._answer(r)
                with tmp.open("wb") as f:
                    for chunk in r.iter_bytes():
                        f.write(chunk)
            tmp.replace(dest)
        except ToolError:
            raise
        except Exception as e:  # the connection dropped half-way
            raise ToolError("The file is on the lab's server, which can't be reached now.") from e
        finally:
            tmp.unlink(missing_ok=True)
            _close(c)

    def bring(self, job_id: str) -> bool:
        """Download one of the person's jobs that this client doesn't keep (any age the server still has)."""
        c, _ = self._open()
        try:
            return bool(self.fetch_job(c, job_id, force=True))
        finally:
            _close(c)


def _close(c) -> None:
    close = getattr(c, "close", None)
    if close and c.__class__.__name__ != "TestClient":
        close()
