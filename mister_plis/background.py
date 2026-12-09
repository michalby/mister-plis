"""What runs in the background while the app is up: the maintenance loop (backups, cleanup), the nightly auto-update,
and, on the lab's server, fetching its tool sources after it started (the server answers at
once, even offline; Settings → Tools shows how the fetch went)."""

from __future__ import annotations

import shutil
import subprocess
import sys
import threading
import time

from . import role, updater
from .config import settings
from .services import DAY, svc

# The start-up fetch of tool sources (Settings → Tools): "idle", "running", "done" or "failed", and its problem
START: dict = {"state": "idle", "error": "", "started": None, "finished": None}


def maintenance_loop() -> None:  # pragma: no cover - a background thread
    """Every 10 minutes: copy results that are due to the backup folder; every hour: delete old ones (except those
    still waiting for their backup). A client: the server backs up what it sent; the client keeps its newest jobs."""
    for n in range(10**9):
        if not role.can("backups"):
            try:
                if svc.sync_client is not None:
                    svc.sync_client.retention()
                svc.jobs.uploads.cleanup(svc.keep_days()[1] * DAY)
            except Exception as e:
                print(f"cleanup failed: {e}", file=sys.stderr)
            time.sleep(600)
            continue
        try:
            st = svc.backups.run()
            folder = svc.backups.settings().backup_dir
            if folder and not st.last_error:  # the lab's settings too, once a day (they live on this disk only)
                from . import updates

                updates.copy_settings_to_backup(folder, svc.modules.storage_folders(settings.storage_path))
        except Exception as e:
            print(f"backup failed: {e}", file=sys.stderr)
        if n % 6 == 0:
            check_disk()
            try:
                job_days, upload_days = svc.keep_days()
                svc.jobs.cleanup(job_days * DAY, upload_days * DAY, keep=svc.backups.pending)
            except Exception as e:
                print(f"cleanup failed: {e}", file=sys.stderr)
        time.sleep(600)


def auto_update_loop() -> None:  # pragma: no cover - a background thread
    """At night, if chosen on Settings → Server & updates: pull new code from GitHub, bring in the lab's own tool
    sources' new commits, and restart (updater.auto_update).
    The lab's server only: a client runs the commit its server runs (the client app installs it)."""
    while True:
        time.sleep(60)
        try:
            if updater.auto_due():
                r = updater.auto_update(busy=any(j.record for j in svc.jobs.active()),
                                        before_sync=lambda: svc.channel().snapshot("before the nightly update"),
                                        tools=svc.toolsources.update_followed)
                note_update(r)
                if r.get("restart"):
                    # a job may have started while packages were installed (that can take long): wait for it
                    while any(j.record for j in svc.jobs.active()):
                        time.sleep(60)
                    updater.schedule_restart()
        except Exception as e:
            print(f"automatic update failed: {e}", file=sys.stderr)


LOW_SHARE, LOW_BYTES = 0.05, 10 * 1024**3  # a folder is almost full below 5 % or 10 GB free, whichever is less


def check_disk() -> None:
    """The storage and backup folders: almost full is said (notify.py), once a day for each."""
    if svc.notifications is None:
        return
    folders = {"storage": settings.storage_path}
    backup = svc.backups.settings().backup_dir
    if backup:
        folders["backup"] = backup
    for which, folder in folders.items():
        try:
            use = shutil.disk_usage(folder)
        except OSError:
            continue  # not mounted: the backup says so itself
        if use.free < min(LOW_SHARE * use.total, LOW_BYTES):
            title = "The storage folder is almost full" if which == "storage" else "The backup folder is almost full"
            svc.notifications.add("disk", title, "{free} free in {folder}",
                                  values={"free": f"{use.free / 1024**3:.1f} GB", "folder": str(folder)},
                                  level="error", link="/settings#jobs", key=f"disk:{which}", every=86400)


def note_update(r: dict) -> None:
    """The nightly update's outcome (notify.py): installed, or failed. "Already up to date" isn't news."""
    if svc.notifications is None or r.get("waiting") or (r.get("ok") and not r.get("restart")):
        return
    svc.notifications.add("update", "The server updated itself" if r.get("ok") else "The nightly update failed",
                          "{result}", values={"result": r.get("result") or ""}, translated=("result",),
                          level="info" if r.get("ok") else "error", link="/settings#server")


def fetch_tool_sources(reload) -> None:
    """The basic tools on a server running from a git checkout, the lab's tools repository the first time, and the
    packages its tools need — then the tools are loaded again (``reload``). A git or pip that hangs past its timeout
    is reported, never fatal."""
    START.update(state="running", error="", started=time.time(), finished=None)
    problems = []
    for step in (svc.toolsources.ensure_bundled, svc.toolsources.ensure_cloned, svc.toolsources.ensure_requirements):
        try:
            step()
        except subprocess.TimeoutExpired as e:
            problems.append(f"{getattr(step, '__name__', 'step')}: timed out after {e.timeout:.0f} s")
        except Exception as e:  # noqa: BLE001 - one source's trouble mustn't stop the server
            problems.append(f"{getattr(step, '__name__', 'step')}: {e}")
    try:
        reload()
    except Exception as e:  # noqa: BLE001
        problems.append(f"loading the tools: {e}")
    START.update(state="failed" if problems else "done", error="; ".join(problems), finished=time.time())
    if problems:
        print("fetching the tool sources: " + START["error"], file=sys.stderr, flush=True)


def download_tools(reload) -> None:  # pragma: no cover - a background thread
    """On its own (standalone): the tool sources not downloaded yet (the basic tools at the first start), then loaded."""
    try:
        if svc.tool_downloads.ensure():
            svc.tool_downloads.on_tools()  # the folders to load, then the tools
            reload()
    except Exception as e:  # noqa: BLE001 - offline at the first start: tried again at the next one
        print(f"downloading the tool sources: {e}", file=sys.stderr, flush=True)


def start(reload) -> None:
    """The background threads, once the app has started."""
    threading.Thread(target=maintenance_loop, daemon=True, name="maintenance").start()
    if role.can("updates"):
        threading.Thread(target=auto_update_loop, daemon=True, name="auto-update").start()
    if role.can("tool_sources") and settings.fetch_tool_sources:
        threading.Thread(target=fetch_tool_sources, args=(reload,), daemon=True, name="tool-sources").start()
    if role.can("tool_downloads") and svc.tool_downloads is not None and settings.fetch_tool_sources:
        threading.Thread(target=download_tools, args=(reload,), daemon=True, name="tool-downloads").start()
