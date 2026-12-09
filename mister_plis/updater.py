"""Self-update: ``git pull`` the repo, reinstall requirements if they changed, restart the server."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import gitutil
from .config import ROOT, settings
from .fileio import write_json_atomic

# git commands that reach the code's repository: they may use the instance's tokens (Settings → GitHub access)
_NETWORK = {"fetch", "pull", "ls-remote"}


# one change of the code at a time: a manual update, a branch switch, going back and the nightly update would otherwise
# run git and pip in the same checkout and environment at once (re-entrant: an update may switch the branch itself)
_CHANGING = threading.RLock()
BUSY_STEP = "Another update of this server is running — try again once it has finished."


def _one_at_a_time(fn):
    import functools

    @functools.wraps(fn)
    def wrapper(*a, **kw):
        if not _CHANGING.acquire(blocking=False):
            return {"ok": False, "changed": False, "steps": [{"name": BUSY_STEP, "ok": False, "output": ""}]}
        try:
            return fn(*a, **kw)
        finally:
            _CHANGING.release()

    return wrapper


# called (each, errors ignored) just before the process is replaced: the jobs' own processes are stopped (app.py), so
# none keeps running without a server, writing into a folder the new process marks "interrupted"
before_restart: list = []


def git(*args: str, timeout: float = 60) -> tuple[int, str]:
    """git in the code checkout (keeps leading spaces: `git status --porcelain` needs them)."""
    return gitutil.run(*args, cwd=ROOT, timeout=timeout, credentials=bool(args) and args[0] in _NETWORK)


def _redact(url: str) -> str:
    return re.sub(r"//[^@/]+@", "//", url)


def head_info(ref: str = "HEAD") -> dict:
    code, out = git("log", "-1", "--format=%H%x1f%h%x1f%cI%x1f%s%x1f%an", ref)
    if code != 0 or not out:
        # no git checkout (a Docker image, a package): the build says which commit it was made from
        built = os.environ.get("MISTER_PLIS_COMMIT", "").strip() if ref == "HEAD" else ""
        if re.fullmatch(r"[0-9a-f]{7,40}", built):
            return {"commit": built, "short": built[:7], "date": os.environ.get("MISTER_PLIS_COMMIT_DATE", ""),
                    "subject": "", "author": ""}
        return {"commit": "", "short": "dev", "date": "", "subject": "", "author": ""}
    full, short, date, subject, author = out.split("\x1f")
    return {"commit": full, "short": short, "date": date, "subject": subject, "author": author}


RUNNING = head_info()  # the code version this process was started with
STARTED_AT = time.time()


def running_commit() -> str:
    """The commit this server runs, as clients are told (sync hello: a client runs the same). Under ``--reload`` (a
    development server) the code follows the checkout as it changes, and a commit changes no file to reload on: the
    checkout's commit now, not the one at start."""
    if os.environ.get("MISTER_PLIS_DEV_RELOAD") == "1":
        return head_info()["commit"]
    return RUNNING.get("commit", "")


BRANCH_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")


def _choice_file():
    return settings.data_path / "git_branch.json"


def chosen_branch() -> str:
    """The branch this server follows: the one picked on Settings → Server & updates (Run another branch), else
    ``git_branch`` in config.toml, else the branch of the lab's update channel (:func:`channel_branch`)."""
    try:
        b = json.loads(_choice_file().read_text(encoding="utf-8")).get("branch", "")
    except (OSError, ValueError, AttributeError):
        b = ""
    return b if isinstance(b, str) and BRANCH_NAME.match(b) else (settings.git_branch or channel_branch())


def channel_branch() -> str:
    """The branch of the update channel the lab chose (``[updates] channel``: stable or beta, branches of the same
    names), while this checkout runs one of those branches: a new Mac app starts on ``stable`` (GitHub's default
    branch) and moves to ``beta`` at its next update when the lab follows beta. It never goes back: from beta to
    stable only once stable has everything this checkout runs (beta moved to stable); until then it keeps following
    its own branch. A checkout on a branch of its own (a developer's, a fork's ``main``) is never moved, nor one whose
    remote has no such branch."""
    from .updates import CHANNELS, chosen_channel

    ch = chosen_channel()
    if not ch:
        return ""
    code, current = git("rev-parse", "--abbrev-ref", "HEAD")
    if code != 0 or current not in CHANNELS:
        return ""
    if ch == current:
        return ch
    if git("rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{ch}")[0] != 0:
        return ""
    return ch if git("merge-base", "--is-ancestor", "HEAD", f"origin/{ch}")[0] == 0 else ""


def upstream() -> str:
    branch = chosen_branch()
    if branch:
        return f"origin/{branch}"
    code, out = git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    return out if code == 0 else ""


HOW = {  # how an instance without a git checkout is updated (Settings → Server & updates)
    "docker": "This server runs in Docker: it is updated with a new image (docker compose pull, then docker compose up -d). Its data stays in its volumes.",
    "package": "This server was installed as a package: it is updated by installing the new version (pip install --upgrade mister-plis), then restarting it.",
}


def status() -> dict:
    code, _ = git("rev-parse", "--is-inside-work-tree")
    if code != 0:
        from . import __version__, install

        kind = install.kind()
        return {"is_repo": False, "running": RUNNING, "version": __version__, "install": kind,
                "how": HOW.get(kind, HOW["package"])}
    _, branch = git("rev-parse", "--abbrev-ref", "HEAD")
    code, remote = git("remote", "get-url", "origin")
    remote = remote if code == 0 else ""
    _, porcelain = git("status", "--porcelain", "--untracked-files=no")
    up = upstream()
    ahead = behind = 0
    if up:
        c, out = git("rev-list", "--left-right", "--count", f"HEAD...{up}")
        if c == 0 and out:
            ahead, behind = (int(x) for x in out.split())
    fetch_head = ROOT / ".git" / "FETCH_HEAD"
    return {
        "is_repo": True,
        "branch": branch,
        "remote": _redact(remote),
        "upstream": up,
        "ahead": ahead,
        "behind": behind,
        "dirty": [line[3:] for line in porcelain.splitlines() if line.strip()],
        "last_fetch": fetch_head.stat().st_mtime if fetch_head.exists() else None,
        "head": head_info(),
        "running": RUNNING,
        "restart_pending": head_info()["commit"] != RUNNING["commit"],
        "auto": auto_settings(),
    }


def check() -> dict:
    """Fetch from GitHub and list commits that a sync would bring in."""
    code, out = git("fetch", "--prune", "origin", timeout=90)
    st = status()
    st["fetch_ok"] = code == 0
    st["fetch_output"] = out
    st["incoming"] = []
    if code == 0 and st.get("upstream"):
        _, log = git("log", "--format=%h%x1f%an%x1f%cI%x1f%s", f"HEAD..{st['upstream']}", "-n", "50")
        st["incoming"] = [dict(zip(("short", "author", "date", "subject"), line.split("\x1f"))) for line in log.splitlines() if line]
    return st


@_one_at_a_time
def sync() -> dict:
    """Pull the latest code. Returns a step log; the caller schedules the restart."""
    steps: list[dict] = []

    def step(name: str, code: int, out: str) -> bool:
        steps.append({"name": name, "ok": code == 0, "output": out})
        return code == 0

    old = head_info()["commit"]
    branch = chosen_branch()
    _, current = git("rev-parse", "--abbrev-ref", "HEAD")
    if branch and branch != current and branch == channel_branch():  # the lab moved to the other channel
        return switch(branch, remember=False)
    _, porcelain = git("status", "--porcelain", "--untracked-files=no")
    if porcelain.strip():  # a failed update goes back with git reset --hard, which would lose them
        return {"ok": False, "changed": False, "steps": [
            {"name": "Files were changed on this machine — not updated. Undo or commit them first.", "ok": False,
             "output": porcelain}]}
    pull_args = ["pull", "--ff-only", "origin", branch] if branch else ["pull", "--ff-only"]
    if not step("git pull", *git(*pull_args, timeout=120)):
        return {"ok": False, "steps": steps, "changed": False}
    return _finish(old, steps)


def _requirements_command() -> list[str]:
    """pip's arguments for the code on disk: the pinned versions, each checked against its checksum (scripts/lock.sh);
    a checkout from before the lock file existed: requirements.txt."""
    lock = ROOT / "requirements.lock"
    return ["--require-hashes", "-r", str(lock)] if lock.is_file() else ["-r", str(ROOT / "requirements.txt")]


def _pip_install(how: list[str]) -> tuple[int, str]:
    try:
        r = subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", *how],
                           cwd=ROOT, capture_output=True, text=True, timeout=900, encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError) as e:
        return 1, f"pip couldn't be run: {e}"
    return r.returncode, "\n".join((r.stdout + r.stderr).strip().splitlines()[-30:])


def _install_requirements(steps: list) -> bool:
    how = _requirements_command()
    code, out = _pip_install(how)
    steps.append({"name": "pip install " + " ".join(a if a.startswith("-") else Path(a).name for a in how), "ok": code == 0,
                  "output": out})
    return code == 0


def _imports_ok() -> tuple[bool, str]:
    """Does the code on disk start? ``import mister_plis.app`` in a fresh Python, from the code folder, with an empty
    home folder of its own (so the check never touches the lab's data while the server runs; nothing is served)."""
    import tempfile

    try:
        with tempfile.TemporaryDirectory(prefix="mister-plis-check-") as home:
            env = {k: v for k, v in os.environ.items() if not k.startswith("MISTER_PLIS_")}
            r = subprocess.run([sys.executable, "-c", "import mister_plis.app"], cwd=ROOT, capture_output=True, text=True,
                               timeout=300, encoding="utf-8", errors="replace", env={**env, "MISTER_PLIS_HOME": home})
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)
    return r.returncode == 0, "\n".join((r.stdout + r.stderr).strip().splitlines()[-30:])


def _requirements_differ(a: str, b: str) -> bool:
    _, files = git("diff", "--name-only", a, b)
    return any(f.startswith("requirements") for f in files.splitlines())


def _back_to(old: str, new: str, steps: list, why: str) -> None:
    """The new code can't be used: the code on disk goes back to ``old`` (and its packages), so the next start runs
    what ran before."""
    code, out = git("reset", "--hard", old)
    steps.append({"name": f"{why} — the code is back at {old[:12]}", "ok": code == 0, "output": out})
    if code == 0 and _requirements_differ(old, new):
        _install_requirements(steps)


def _finish(old: str, steps: list) -> dict:
    """After the code on disk changed: list the changed files, reinstall packages if needed, check the new code
    starts. A failed install, or new code that doesn't start, is undone (``git reset --hard`` back to ``old``): what
    ran before stays on disk, and nothing is restarted."""
    new = head_info()["commit"]
    changed = bool(old) and old != new
    if changed:
        _, files = git("diff", "--name-only", old, new)
        changed_files = files.splitlines()
        steps.append({"name": "changed files", "ok": True, "output": "\n".join(changed_files)})
        if any(f.startswith("requirements") for f in changed_files) and not _install_requirements(steps):
            _back_to(old, new, steps, "The packages couldn't be installed")
            return {"ok": False, "steps": steps, "changed": False, "undone": True}
        ok, out = _imports_ok()
        steps.append({"name": "the new code starts", "ok": ok, "output": "" if ok else out})
        if not ok:
            _back_to(old, new, steps, "The new code doesn't start")
            return {"ok": False, "steps": steps, "changed": False, "undone": True}
        _remember_update(old, new)
    restart_needed = head_info()["commit"] != RUNNING["commit"]
    return {"ok": True, "steps": steps, "changed": changed, "restart": restart_needed, "new": head_info()}


# ---- going back, and the last code that started ---------------------------------------------------------------------

COMMIT = re.compile(r"^[0-9a-f]{40}$")


def _update_file() -> Path:
    return settings.data_path / "last_update.json"


def _good_file() -> Path:
    return settings.data_path / "last_good_commit.json"


def _write(f: Path, d: dict) -> None:
    try:
        write_json_atomic(f, d, indent=None)
    except OSError:
        pass


def _remember_update(old: str, new: str) -> None:
    if COMMIT.match(old or "") and COMMIT.match(new or ""):
        _write(_update_file(), {"from": old, "to": new, "at": time.time()})


def last_update() -> dict:
    """{"from", "to", "at"} of the last update from GitHub (``from``: the commit it can go back to), or {}."""
    try:
        d = json.loads(_update_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) and all(COMMIT.match(str(d.get(k) or "")) for k in ("from", "to")) else {}


def _reads_of(rev: str) -> dict | None:
    """The formats the code at ``rev`` can read (its formats.READS), or None when it can't be told (no register)."""
    import ast

    code, src = git("show", f"{rev}:mister_plis/formats.py")
    if code != 0:
        return None
    try:
        for node in ast.parse(src).body:
            target = node.target if isinstance(node, ast.AnnAssign) else node.targets[0] if isinstance(node, ast.Assign) else None
            if isinstance(target, ast.Name) and target.id == "READS" and node.value is not None:
                reads = ast.literal_eval(node.value)
                return reads if isinstance(reads, dict) else None
    except (SyntaxError, ValueError):
        return None
    return None


def cant_read(rev: str) -> list[str]:
    """The formats this version writes that the code at ``rev`` can't read: going there would strand the lab's data
    (and the clients, which follow their server). Empty when it reads them all, or when that can't be told."""
    from .formats import WRITES

    reads = _reads_of(rev) or {}
    return sorted(n for n, v in WRITES.items()
                  if isinstance(reads.get(n), (list, tuple)) and len(reads[n]) == 2 and v > reads[n][1])


def _too_old(rev: str) -> list[dict] | None:
    too_new = cant_read(rev)
    if not too_new:
        return None
    return [{"name": "That version can't read what this one has written — going there would break the lab's data.",
             "ok": False, "output": ", ".join(too_new)}]


@_one_at_a_time
def go_back(to: str = "") -> dict:
    """Put the code back to ``to`` (default: the commit before the last update), the way an update brings new code:
    refused over local edits, packages installed, checked that it starts. The caller restarts."""
    to = to or last_update().get("from", "")
    if not re.fullmatch(r"[0-9a-f]{7,40}", to or ""):
        return {"ok": False, "steps": [{"name": "There is no earlier version to go back to.", "ok": False, "output": ""}]}
    _, porcelain = git("status", "--porcelain", "--untracked-files=no")
    if porcelain.strip():
        return {"ok": False, "steps": [{"name": "Files were changed on this machine — going back would lose them. Undo or commit them first.",
                                         "ok": False, "output": porcelain}]}
    if git("cat-file", "-e", f"{to}^{{commit}}")[0] != 0:
        return {"ok": False, "steps": [{"name": "That version isn't in this checkout.", "ok": False, "output": to}]}
    refused = _too_old(to)
    if refused:
        return {"ok": False, "steps": refused}
    old = head_info()["commit"]
    steps: list[dict] = []
    code, out = git("reset", "--hard", to)
    steps.append({"name": "git reset", "ok": code == 0, "output": out})
    if code != 0:
        return {"ok": False, "steps": steps}
    return _finish(old, steps)


def mark_good(commit: str | None = None) -> None:
    """The code ``commit`` (default: this process's) started and served: what a start that crashes falls back to."""
    commit = RUNNING.get("commit", "") if commit is None else commit
    if COMMIT.match(commit or ""):
        _write(_good_file(), {"commit": commit, "at": time.time()})


def last_good() -> str:
    try:
        c = json.loads(_good_file().read_text(encoding="utf-8")).get("commit", "")
    except (OSError, ValueError, AttributeError):
        return ""
    return c if isinstance(c, str) and COMMIT.match(c) else ""


def fall_back() -> str:
    """The server crashed before it served anything. If its code isn't the last that started, and nothing can be lost
    (no local edits; the commit it runs is on GitHub too, so it was pulled, not made here), the code goes back to the
    last good commit (with its packages). Returns what was done, "" for nothing (the caller restarts when it did)."""
    good, head = last_good(), head_info()["commit"]
    if not good or not head or good == head:
        return ""
    if git("status", "--porcelain", "--untracked-files=no")[1].strip():
        return ""
    code, remotes = git("branch", "-r", "--contains", head)
    if code != 0 or not remotes.strip():  # a commit made here and never pushed: a developer's — left alone
        return ""
    if git("cat-file", "-e", f"{good}^{{commit}}")[0] != 0:
        return ""
    if git("reset", "--hard", good)[0] != 0:
        return ""
    if _requirements_differ(good, head):
        _install_requirements([])
    return f"The code {head[:12]} didn't start; the code is back at {good[:12]}, the last that did."


def branches() -> dict:
    """The branches on GitHub this server could run, and the one it runs now."""
    code, out = git("fetch", "--prune", "origin", timeout=90)
    _, current = git("rev-parse", "--abbrev-ref", "HEAD")
    _, listing = git("for-each-ref", "--sort=-committerdate", "--format=%(refname:short)%1f%(committerdate:iso-strict)%1f%(subject)", "refs/remotes/origin")
    names = []
    for line in listing.splitlines():
        parts = line.split("\x1f")
        if len(parts) == 3 and parts[0].startswith("origin/") and parts[0] != "origin/HEAD":
            names.append({"name": parts[0][len("origin/"):], "date": parts[1], "subject": parts[2]})
    return {"fetch_ok": code == 0, "fetch_output": "" if code == 0 else out, "current": current, "following": chosen_branch(),
            "pinned": settings.git_branch, "branches": names}


@_one_at_a_time
def switch(branch: str, remember: bool = True) -> dict:
    """Check out another branch from GitHub (refuses when files were edited on this machine). The caller restarts.
    ``remember``: the branch is this server's own choice from now on (Run another branch); a move to the update
    channel's branch isn't, so a later change of channel still applies."""
    steps: list[dict] = []
    if not BRANCH_NAME.match(branch or "") or ".." in branch:
        return {"ok": False, "steps": [{"name": "Not a branch name", "ok": False, "output": branch}]}
    _, porcelain = git("status", "--porcelain", "--untracked-files=no")
    if porcelain.strip():
        return {"ok": False, "steps": [{"name": "Files were changed on this machine — switching would mix them in. Undo or commit them first.",
                                         "ok": False, "output": porcelain}]}
    old = head_info()["commit"]
    code, out = git("fetch", "origin", branch, timeout=120)
    steps.append({"name": "git fetch", "ok": code == 0, "output": out})
    if code != 0:
        return {"ok": False, "steps": steps}
    refused = _too_old(f"origin/{branch}")
    if refused:
        return {"ok": False, "steps": steps + refused}
    has_local = git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")[0] == 0
    if has_local:
        code, out = git("checkout", branch)
        steps.append({"name": "git checkout", "ok": code == 0, "output": out})
        if code == 0:
            code, out = git("merge", "--ff-only", f"origin/{branch}")
            steps.append({"name": "git pull", "ok": code == 0, "output": out})
    else:
        code, out = git("checkout", "-b", branch, "--track", f"origin/{branch}")
        steps.append({"name": "git checkout", "ok": code == 0, "output": out})
    if code != 0:
        return {"ok": False, "steps": steps}
    if remember:
        _write(_choice_file(), {"branch": branch, "switched": time.time()})
    return _finish(old, steps)


# ---- updating by itself at night -------------------------------------------------------------------------
# For code pushed from another computer: the server pulls it between 3 and
# 5 at night, only when nobody's job is running and nothing was edited on this machine, then restarts.
AUTO_MODES = ("off", "night")
NIGHT = (3, 5)  # from 3:00 to 4:59, local time


def _auto_file():
    return settings.data_path / "auto_update.json"


def auto_settings() -> dict:
    try:
        d = json.loads(_auto_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    d = d if isinstance(d, dict) else {}
    mode = d.get("mode") if d.get("mode") in AUTO_MODES else "off"
    return {"mode": mode, "last_day": d.get("last_day", ""), "last": d.get("last")}


def _save_auto(**changes) -> dict:
    """Changes the nightly update's keys only: the file also keeps the lab's channel and feed (updates.py)."""
    try:
        d = json.loads(_auto_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    d = d if isinstance(d, dict) else {}
    _write(_auto_file(), {**d, **changes})
    return auto_settings()


def set_auto(mode: str) -> dict:
    if mode not in AUTO_MODES:
        raise ValueError("unknown mode")
    return _save_auto(mode=mode)


def auto_due(now: float | None = None) -> bool:
    st = auto_settings()
    lt = time.localtime(time.time() if now is None else now)
    return st["mode"] == "night" and NIGHT[0] <= lt.tm_hour < NIGHT[1] and st["last_day"] != time.strftime("%Y-%m-%d", lt)


def auto_update(busy: bool, before_sync=None, tools=None) -> dict:
    """One nightly try. ``busy``: jobs are running — try again in a minute. ``before_sync()``: called just before the
    code changes (a snapshot of the lab's settings, updates.py); if it raises, nothing is updated. ``tools()``: brings
    in the tool sources' new commits (ToolSources.update_followed → (names updated, problems)), whatever happened to
    the code; a source that changed restarts the server too, to load it. Returns {"restart": bool, ...}."""
    today = time.strftime("%Y-%m-%d")
    if busy:
        return {"restart": False, "waiting": True}

    def done(result: str, ok: bool, restart: bool = False) -> dict:
        updated, problems = [], []
        if tools is not None:
            try:
                updated, problems = tools()
            except Exception as e:  # noqa: BLE001 - the tools' trouble mustn't hide the code's result
                problems = [str(e)]
        restart = restart or bool(updated)
        _save_auto(last_day=today, last={"at": time.time(), "ok": ok, "result": result, "tools": updated,
                                         "tools_problems": problems})
        return {"restart": restart, "ok": ok, "result": result, "tools": updated, "tools_problems": problems}

    st = check()
    if not st.get("is_repo"):
        return done("This folder is not a git repository.", False)
    if not st.get("fetch_ok"):
        return done("Couldn't reach GitHub (git fetch failed)", False)
    if not st.get("behind"):
        return done("Already up to date — nothing to do", True)
    if st.get("dirty"):
        return done("Files were changed on this machine — not updated. Undo or commit them first.", False)
    if before_sync is not None:
        try:
            before_sync()
        except Exception as e:
            return done(f"Not updated: the snapshot of the lab's settings failed ({e})", False)
    r = sync()
    if not r["ok"]:
        failed = next((x["name"] for x in r["steps"] if not x["ok"]), "git pull")
        return done(f"The update failed: {failed}", False)
    return done(f"Updated to {r['new']['short']} {r['new']['subject']}", True, bool(r.get("restart")))


# The exit code that asks a supervisor (Docker's restart policy, systemd's Restart=always) for a fresh process.
RESTART_EXIT_CODE = 75


def _on_windows() -> bool:
    return os.name == "nt"


def _restart_now() -> None:
    """Start this server again (same command line), the way this system and installation allow."""
    for stop in before_restart:
        try:
            stop()
        except Exception as e:  # noqa: BLE001 - the restart goes on
            print(f"before the restart: {e}", file=sys.stderr)
    sys.stdout.flush()
    sys.stderr.flush()
    command = [sys.executable, "-m", "mister_plis", *sys.argv[1:]]
    if os.environ.get("MISTER_PLIS_SUPERVISED") == "1":
        os._exit(RESTART_EXIT_CODE)  # whatever supervises the server starts it again
    elif _on_windows():
        # Windows can't replace a running process: start a new one (it waits for the port, see __main__) and leave.
        subprocess.Popen(command, cwd=ROOT, creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        os._exit(0)
    else:
        os.chdir(ROOT)
        os.execv(sys.executable, command)


def schedule_restart(delay: float = 0.8) -> bool:
    """Replace this process with a fresh one (same command line) after ``delay`` seconds. With
    ``MISTER_PLIS_SUPERVISED=1`` the server exits with :data:`RESTART_EXIT_CODE` instead and its supervisor starts it
    again. In --reload dev mode this process is the file watcher's child: a code file is touched (not changed), and the
    watcher starts a fresh one, in its terminal as before."""

    def _go():
        time.sleep(delay)
        if os.environ.get("MISTER_PLIS_DEV_RELOAD"):
            os.utime(ROOT / "mister_plis" / "__init__.py")
        else:
            _restart_now()

    threading.Thread(target=_go, daemon=True).start()
    return True
