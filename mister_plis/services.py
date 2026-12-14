"""The app's services, in one object (docs/ARCHITECTURE.md): the jobs, the backups, the accounts, the printer, the
modules… — built once by :func:`build`, then used by the routers (``mister_plis/routes/``), the middleware
(``mister_plis/web/middleware.py``), the background threads (``mister_plis/background.py``) and the modules, which get
it as ``ModuleContext.services`` (``ctx.jobs``, ``ctx.page(…)``, ``ctx.settings_access``…).

Building it touches the data folder (it is the server starting); importing this file doesn't. Everything that differs
between the lab's server and a client asks :mod:`mister_plis.role`.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from . import __version__, access
from . import role as role_mod
from .config import settings
from .i18n import phrases, tr

DAY = 86400
PKG = Path(__file__).resolve().parent


class Services:
    """What the base offers its own routes and the modules. The attributes are set by :func:`build`."""

    # the stores (set by build)
    jobs = backups = uploads = registry = printer = receipt_printer = feedback = None
    lab_accounts = sign_in_throttle = merged_people = modules = lab = None
    notifications = None  # what happened, for whoever wants to hear (mister_plis/notify.py)
    toolsources = None
    sync_svc = None  # on the lab's server: the sync API's parts (devices, journal…; mister_plis/sync/server.py)
    sync_client = None  # on a client: the sync engine (mister_plis/sync/client.py)
    tool_downloads = None  # on its own (standalone): the tool sources downloaded from GitHub (mister_plis/tooldownloads.py)
    templates = None  # the pages' Jinja templates (mister_plis/web/render.py)
    built = False

    # ---- the role (mister_plis/role.py) ----
    @property
    def role(self) -> str:
        """"server", or "client": kept for the modules that ask ``ctx.services.role`` (use ``ctx.is_client()``)."""
        return role_mod.ROLE

    is_client = staticmethod(role_mod.is_client)
    is_server = staticmethod(role_mod.is_server)
    can = staticmethod(role_mod.can)

    # ---- paths ----
    @property
    def data_path(self) -> Path:
        return settings.data_path

    @property
    def storage_path(self) -> Path:
        return settings.storage_path

    tr = staticmethod(tr)

    # ---- the lab ----
    @property
    def lab_name(self) -> str:
        """The lab's name: on the server its setting (Settings → Server & updates, else config.toml); on a client the
        one its lab's server sent (the lab profile, mister_plis/sync/client.py)."""
        if self.sync_client is not None and role_mod.is_client():
            return self.sync_client.lab_profile().get("lab_name", "") or self.backups.lab_name()
        return self.backups.lab_name()

    def lab_language(self) -> str:
        """The language a browser that hasn't chosen one gets: the lab's (on a client, its server's)."""
        if self.sync_client is not None and role_mod.is_client():
            return self.sync_client.lab_profile().get("language", "") or self.backups.settings().language
        return self.backups.settings().language

    def services_address(self, name: str) -> str:
        """An address the lab once set for the whole lab (``[services]``: "model"; no longer set since 0.19.0), "" if
        none: a module takes it over once (the inventory's ollama_url)."""
        return self.backups.settings().services.get(name, "")

    def keep_days(self) -> tuple[int, int]:
        """How long results and uploads are kept: config.toml when it says so, else the lab's setting, else the default."""
        lab = self.backups.settings()
        jobs_days = settings.job_retention_days if "job_retention_days" in settings.explicit or not lab.keep_days else lab.keep_days
        upload_days = (settings.upload_retention_days if "upload_retention_days" in settings.explicit or not lab.keep_uploads_days
                       else lab.keep_uploads_days)
        return jobs_days, upload_days

    # ---- access marks: a module's routes use these as the base's do (docs/MODULES.md) ----
    #   @app.post("/api/x", dependencies=[Depends(ctx.settings_access)])
    # settings_access is the lab's server's only (404 on a client); client_settings_access is the client_ok escape
    settings_access = staticmethod(access.settings_access)
    client_settings_access = staticmethod(access.client_settings_access)
    work_access = staticmethod(access.work_access)

    @staticmethod
    def is_admin(request: Request) -> bool:
        """Whether the person behind ``request`` may change the lab's settings (and see the server's paths, tracebacks)."""
        return access.current(request).role == "admin"

    def log_activity(self, request: Request, text: str) -> None:
        """A line in the activity log (Settings → People → Activity), by the person behind ``request`` — e.g. someone
        deleting a colleague's kept result (logged, not refused)."""
        person = access.current(request)
        self.lab_accounts.audit(person.name, text, access.where(request))

    # ---- people ----
    @staticmethod
    def who(request: Request) -> str:
        from .prefs import from_cookies

        return from_cookies(request.cookies)["name"]

    def canonical(self, name: str) -> str:
        return self.merged_people.canonical(name)

    def people(self) -> list[dict]:
        """Everyone who added anything to MISTER PLIS — ran a job, sent feedback or kept something in Time Machine
        (a result, files added by hand, a task) — under the name they set in the top bar. Spellings that differ only in
        capitals are one person (the latest spelling is shown)."""
        found: dict[str, dict] = {}

        def seen(name: str, when: float, what: str) -> None:
            name = self.merged_people.canonical((name or "").strip())
            if not name:
                return
            p = found.setdefault(name.casefold(), {"name": name, "jobs": 0, "feedback": 0, "first": when, "last": when})
            p[what] = p.get(what, 0) + 1
            if when >= p["last"]:
                p["name"], p["last"] = name, when
            p["first"] = min(p["first"], when)

        for j in self.jobs.recent(10**9):
            seen(j.user, j.created, "jobs")
        for item in self.feedback.all():
            seen(item.get("user", ""), item.get("created") or 0, "feedback")
        for name, when, what in self.modules.people():  # e.g. results kept in Time Machine ("kept")
            if what:
                seen(name, when or 0, what)
        return sorted(found.values(), key=lambda p: p["name"].casefold())

    def people_names(self) -> list[str]:
        """Names to offer when choosing whom a task is for: everyone in People, and anyone already given a task."""
        names = {p["name"].casefold(): p["name"] for p in self.people()}
        for n in map(self.merged_people.canonical, (name for name, _, what in self.modules.people() if not what and name)):
            names.setdefault(n.casefold(), n)
        return sorted(names.values(), key=str.casefold)

    def rename_person(self, old: str, new: str) -> dict:
        """Everything stored under ``old`` is now under ``new``: how many of each."""
        from .prefs import current_prefs

        return {"jobs": self.jobs.rename_user(old, new), "feedback": self.feedback.rename_user(old, new),
                **self.modules.rename_person(old, new, current_prefs.get().get("name", ""))}

    # ---- pages ----
    def page(self, request: Request, name: str, **ctx) -> HTMLResponse:
        from .web.render import page

        return page(request, name, **ctx)

    # ---- tools and jobs ----
    def runs_on_server(self, tool) -> bool:
        """On a client: whether the lab's server runs ``tool`` (it is sent there). Never on the server itself."""
        return role_mod.is_client() and self.sync_client is not None and self.sync_client.runs_on_server(tool)

    def unavailable(self, tool) -> str | None:
        """Why a tool can't run here; on a client, nothing when the lab's server runs it (it is sent there)."""
        if self.runs_on_server(tool):
            return None
        return tool.unavailable_reason()

    def tool_spec(self, tool, translate: bool = False) -> dict:
        """A tool's form for the browser. On a client, a tool the lab's server runs says so (and isn't unavailable)."""
        spec = tool.spec(translate=translate)
        if self.runs_on_server(tool):
            spec["unavailable"] = None
            spec["on_server"] = True
        return spec

    def tool_name(self, job) -> str:
        known = self.registry.get(job.tool_id)
        return known.name if known else job.tool_name

    def job_or_404(self, job_id: str):
        job = self.jobs.get(job_id)
        if not job:
            raise HTTPException(404, tr("Job not found (it may have been cleaned up)"))
        return job

    def job_dict(self, job, request: Request | None = None) -> dict:
        """A job for the browser; results that can go into the protocol also say what they're called there. A failed
        job's traceback (the server's paths, its code) only for an admin."""
        from . import fileorigin

        d = job.to_dict() | self.modules.job_flags(job, True)
        if request is not None:
            d["files_base"] = fileorigin.files_base(request, job.workdir)  # its files from their own origin (fileorigin.py)
            if access.current(request).role != "admin":
                d["traceback"] = ""
        tool = self.registry.get(job.tool_id)
        if tool and tool.protocol and job.status == "done":
            d["heading"] = tr(tool.heading(job.params))
        return d

    @staticmethod
    def is_mine(job, request: Request, name: str) -> bool:
        """A job of the person asking: run by their account (its id), or — a job from before accounts — under their name."""
        account = access.current(request).account
        if account and job.account:
            return job.account == account
        return job.user == name

    def wake_sync(self) -> None:
        """On a client: sync soon (a module kept something to send, Module.sync); nothing on the server."""
        if self.sync_client is not None:
            self.sync_client.wake()

    # ---- PDFs ----
    def report_info(self, request: Request, title: str, job=None):
        from . import report, updater
        from .prefs import from_cookies

        viewer = from_cookies(request.cookies)
        decimal = "," if viewer["decimal"] == "comma" else "."
        info = report.ReportInfo(
            title=title, printed_by=viewer["name"], lab=self.lab_name,
            version=f"{__version__} ({updater.RUNNING['short']})" if updater.RUNNING.get("short") else __version__,
            decimal=decimal,
        )
        if job is not None:
            info.tool, info.job_id, info.run_by, info.run_at = tr(self.tool_name(job)), job.id, job.user, job.started or job.created
            info.params = report.describe_settings(self.registry.get(job.tool_id), job.params, decimal)
        return info

    @staticmethod
    def pdf_response(pdf: bytes, name: str) -> Response:
        from urllib.parse import quote

        ascii_name = name.encode("ascii", "replace").decode().replace("?", "_")
        return Response(pdf, media_type="application/pdf", headers={
            "Content-Disposition": f"inline; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}",
            "Cache-Control": "no-store",
        })

    async def results_pdf(self, request: Request, job) -> Response:
        """Everything a job showed — metrics, tables, text, warnings, charts, pictures — as one printable PDF."""
        from . import printout
        from .outputs import translate_output
        from .toolkit import safe_filename

        if job.status != "done" or not printout.printable(job.outputs):
            raise HTTPException(404, tr("Nothing printable"))
        charts = {}
        if request.method == "POST":
            form = await request.form(max_part_size=64 * 1024 * 1024)
            charts = chart_images(str(form.get("charts") or ""))

        def picture(i: int, o: dict) -> bytes | None:
            if o.get("kind") == "plot":
                return charts.get(i)
            url = str(o.get("url") or "")
            path = None
            marker = f"/{job.id}/files/"
            if url.startswith("/api/") and marker in url:  # /api/jobs/<id>/files/… or a module's copy of the job
                path = self.jobs.file_path(job, url.split(marker, 1)[1])
            return path.read_bytes() if path and path.stat().st_size < 40 * 1024 * 1024 else None

        title = tr(self.tool_name(job))
        info = self.report_info(request, f"{title} — {job.title}" if job.title else title, job)
        with phrases(job.phrases):  # stored in English; printed like the page shows it
            outputs = [translate_output(o) for o in job.outputs]
        pdf = await asyncio.to_thread(printout.results_pdf, outputs, info, picture)
        return self.pdf_response(pdf, job.file_name(f"{safe_filename(title)}.pdf"))

    def table_pdf(self, request: Request, table: dict, title: str, filename: str, *, kicker: str = "", params: list = (),
                  params_caption: str = "SETTINGS", note: str = "", size: float = 8) -> Response:
        """A table (``{"columns", "rows", "numeric"}``) as a PDF in the app's own look: the header with the lab,
        who printed it and when, ``params`` as label / value pairs under ``params_caption``, and the footer."""
        from . import report

        info = self.report_info(request, title)
        info.tool, info.params, info.params_caption, info.note = kicker, list(params), params_caption, note
        return self.pdf_response(report.table_pdf(table, info, size=size), filename)

    # ---- stored files ----
    @staticmethod
    def files_base(request: Request, folder: Path) -> str:
        """A signed link to ``folder`` on the stored files' own origin (fileorigin.py), "" for none: the page's links
        to its files become that plus each file's path inside the folder (MP.filesFrom)."""
        from . import fileorigin

        return fileorigin.files_base(request, folder)

    @staticmethod
    def file_response(path: Path, download: bool = False) -> Response:
        """A stored file (a job's, a kept result's) for the browser, so that nothing in it can run (serving.py)."""
        from . import serving

        return serving.stored_file(path, download)

    @staticmethod
    def git(*args, **kw):
        from . import updater

        return updater.git(*args, **kw)

    # ---- labels ----
    @staticmethod
    def labels_from(body: dict) -> list:
        from .errors import ToolError
        from .labels import Label

        raw = body.get("labels")
        if not isinstance(raw, list):
            raise ToolError("No labels sent.")
        return [Label.from_dict(d) for d in raw[:500]]

    def print_receipt(self, body: dict) -> str:
        """The protocol's receipt, drawn and sent to the lab's receipt printer (receipt.py)."""
        from . import receipt
        from .i18n import tr

        r = receipt.build(body, self.registry, tr)
        return self.receipt_printer.print(receipt.render(r, self.receipt_printer.settings().dots), r.title, r.person)

    @staticmethod
    def label_options(body: dict) -> dict:
        """One print's tape, resolution and cut choices (the rest come from Settings → Exports & printing)."""
        opts = body.get("options")
        opts = dict(opts) if isinstance(opts, dict) else {}
        if "tape_mm" in body:  # older clients sent only the tape
            opts.setdefault("tape_mm", body["tape_mm"])
        return opts

    def channel(self):
        """How this instance is updated (updates.py), with the modules' storage folders for its snapshots."""
        from . import updates

        return updates.channel(self.modules.storage_folders(settings.storage_path))


MAX_CHART_BYTES = 8 * 1024 * 1024  # one chart as a PNG data URL


def chart_images(raw: str) -> dict[int, bytes]:
    """``{"3": "data:image/png;base64,…"}`` (output index → the chart as the browser drew it) → bytes."""
    import base64

    try:
        data = json.loads(raw or "{}")
    except ValueError:
        return {}
    out = {}
    for k, v in (data.items() if isinstance(data, dict) else []):
        if isinstance(v, str) and v.startswith("data:image/") and "," in v and len(v) < MAX_CHART_BYTES * 4 // 3 + 100:
            try:
                out[int(k)] = base64.b64decode(v.split(",", 1)[1], validate=True)
            except (ValueError, TypeError):
                pass
    return out


svc = Services()


def _job_env() -> dict:
    """Where a job's process finds this instance's folders (it may run as another user, with sudo's clean environment)."""
    from .config import HOME

    return {"MISTER_PLIS_HOME": str(HOME), "MISTER_PLIS_DATA_DIR": str(settings.data_path),
            "MISTER_PLIS_STORAGE_DIR": str(settings.storage_path), "MISTER_PLIS_FETCH_TOOL_SOURCES": "0"}


def group_writable(*folders: Path) -> None:
    """``job_user`` (config.toml): the job's own folders writable by that user too, through the shared group — only
    these, not the server's own state (no umask for the whole server)."""
    for top in folders:
        try:
            if not top.exists():
                continue
            for p in [top, *top.rglob("*")]:
                if p.is_symlink():
                    continue
                mode = p.stat().st_mode
                want = mode | 0o020 | (0o2000 if p.is_dir() else 0)
                if want != mode:
                    os.chmod(p, want)
        except OSError:
            continue


def _runner():
    """Where jobs run: each job kept in the history in a process of its own (runners.ProcessRunner; job_isolation =
    "off": in this process's threads, as before)."""
    from .registry import registry
    from .runners import LocalRunner, ProcessRunner

    if settings.job_isolation == "off":
        return LocalRunner(settings.max_workers)
    if not settings.job_user:
        return ProcessRunner(settings.max_workers, folders=lambda: registry.folders, env=_job_env)

    class SharedFolders(ProcessRunner):
        def _execute(self, spec, tool, events, ctx):
            if spec.record:  # the job's folder and the tool's data, writable by job_user (not the server's own state)
                ctx.workdir.mkdir(parents=True, exist_ok=True)
                group_writable(ctx.workdir, settings.storage_path / "tool-data")
            return super()._execute(spec, tool, events, ctx)

    return SharedFolders(settings.max_workers, folders=lambda: registry.folders, job_user=settings.job_user, env=_job_env)


def build() -> Services:
    """Make every service (once): the server starting. The modules are loaded later, by the app (they add routes)."""
    if svc.built:
        return svc
    from . import accounts as accounts_mod
    from . import labsetup, setupcode, storage
    from . import prefs as prefs_mod
    from .backup import Backups
    from .feedback import FeedbackStore
    from .jobs import JobManager, UploadStore
    from .labels import Printer
    from .receipt import ReceiptPrinter
    from .modules import Modules
    from .people import People
    from .registry import registry
    from .toolsources import sources as toolsources

    labsetup.migrate()  # before anything is written to the data folder: a server from before lab files counts as set up
    # The lab's accounts (accounts.py): a lab server needs its first one before it can be used; a client has none
    svc.lab_accounts = accounts_mod.Accounts(settings.data_path, settings.secrets_path)
    svc.sign_in_throttle = accounts_mod.Throttle()
    access.has_accounts = svc.lab_accounts.any
    access.needs_accounts = lambda: role_mod.can("accounts")  # a lab server is never open (from 0.35.0); a client is
    access.audit = svc.lab_accounts.audit
    if role_mod.can("lab_setup") and setupcode.relevant():
        setupcode.ensure()  # who may set this server up, and make its first account (setupcode.py); __main__ prints it
    toolsources.migrate()  # …and keeps the tool source it had by default
    svc.toolsources = toolsources
    svc.registry = registry
    svc.uploads = UploadStore(settings.data_path / "uploads")
    svc.jobs = JobManager(settings.storage_path, svc.uploads, settings.max_workers,  # jobs: <storage>/jobs (storage.py)
                          live_root=settings.data_path / "live", legacy_root=storage.legacy_jobs(), runner=_runner())
    svc.backups = Backups(settings.data_path, svc.jobs, settings.lab_name)
    svc.printer = Printer(settings.data_path)
    svc.printer.keep_old_logo(labsetup.old_logo)  # once: a server that printed labels before keeps its logo
    svc.receipt_printer = ReceiptPrinter(settings.data_path)  # the thermal printer for protocols (receipt.py)
    svc.feedback = FeedbackStore(settings.data_path)
    svc.merged_people = People(settings.data_path)
    prefs_mod.canonical_name = svc.merged_people.canonical  # an old (merged) name in a cookie is read as the kept one
    prefs_mod.lab_language = svc.lab_language  # a browser that hasn't chosen a language gets the lab's
    access.extra_names = lambda: [*svc.backups.settings().server_names, *settings.server_name_list()]  # access.known_host
    _notifications()
    svc.modules = Modules()  # Time Machine and the other large modules: loaded by the app (mister_plis/modules.py)

    if role_mod.can("sync_server"):  # the lab's server: the sync API's parts (devices, journal, uploads from clients)
        from .sync import server as sync_server

        svc.sync_svc = sync_server.setup(SimpleNamespace(
            jobs=svc.jobs, accounts=svc.lab_accounts, throttle=svc.sign_in_throttle, backups=svc.backups, settings=settings,
            registry=registry, toolsources=toolsources, modules=svc.modules, printer=svc.printer, uploads=svc.uploads,
            lab_profile=lambda: lab_profile(svc),
            tool_where=lambda: {i: "server" for i in toolsources.on_server()},
            feedback=svc.feedback,
            print_labels=lambda body: svc.printer.print(svc.labels_from(body), svc.label_options(body)),
            print_receipt=lambda body: svc.print_receipt(body),
            notifications=svc.notifications))

        def revoke(acct: dict) -> None:  # a reset or changed password: the account's computers sign in again
            if acct.get("id"):
                svc.sync_svc.devices.remove_account(account=acct["id"])

        svc.lab_accounts.on_password_changed = revoke
    if role_mod.can("sync_client"):
        _client_engine()
    if role_mod.can("tool_downloads"):
        _standalone()
    svc.built = True
    return svc


def notification_texts(item: dict, language: str | None = None) -> tuple[str, str]:
    """A notification's title and text in ``language`` (else the request's): its English text and values translated."""
    values = dict(item.get("values") or {})
    for k in item.get("translated") or []:
        if isinstance(values.get(k), str) and values[k]:
            values[k] = tr(values[k], language)
    return tr(item.get("title") or "", language, **values), tr(item.get("body") or "", language, **values)


def _notifications() -> None:
    """What happened, recorded for whoever wants to hear it (mister_plis/notify.py). On the lab's server: its jobs,
    backups, new feedback and computers, and its own screen; a client's sync engine reports its own."""
    from . import desktop
    from .notify import Notifications

    n = svc.notifications = Notifications(settings.data_path / "notifications.json", role=role_mod.ROLE,
                                          canonical=svc.merged_people.canonical)
    n.translate = notification_texts
    n.language = svc.lab_language
    svc.jobs.on_finished = n.job_finished  # a client announces only its long jobs (notify.LONG)
    if not role_mod.is_server():
        return
    n.desktop = desktop.show
    svc.backups.on_run = n.backup_result
    svc.feedback.on_add = lambda item: n.add(
        "feedback", "New feedback from {who}", "{text}", values={"who": item.get("user") or "?",
                                                              "text": " ".join(str(item.get("text") or "").split())[:200]},
        link="/feedback")


def lab_profile(s: Services) -> dict:
    """What a client learns of its lab (hello, and each sync): its name, its language, which modules are on."""
    try:
        enabled = settings.enabled_modules()
    except Exception:  # pragma: no cover
        enabled = None
    on = sorted(s.modules.loaded) if s.modules is not None and s.modules.loaded else (enabled or [])
    return {"lab_name": s.backups.lab_name(), "language": s.backups.settings().language, "modules_on": list(on)}


def _client_engine() -> None:
    """On a client: the sync engine, woken whenever a job of this client finishes, and the lab's tools from it."""
    from . import locale
    from .jobs import ACTIVE
    from .sync.client import SyncClient

    client = svc.sync_client = SyncClient(settings.data_path, settings.secrets_path, svc.jobs)
    client.notifications = svc.notifications

    def on_save(rec: dict) -> None:
        if rec.get("status") not in (*ACTIVE, "waiting"):
            client.wake()

    svc.jobs.store.on_save = on_save

    def client_tools() -> None:
        """The lab's tool sources as the server has them (<data>/sync/tools/), before this machine's own tool_folders."""
        folders = client.tool_folders()
        svc.toolsources.local_paths = [*settings.tool_folder_paths(), *folders]
        svc.toolsources.local_packages = {p.name: client.packages_path(p.name) for p in folders if client.packages_path(p.name)}
        svc.toolsources.local_bundled = {p for p in folders if p.name in client.bundled_tools()}

    def tools_changed() -> None:
        client_tools()
        svc.registry.load()
        locale.reload()

    client_tools()
    client.on_tools = tools_changed
    if os.environ.get("MISTER_PLIS_SHELL_PID", "").isdigit():  # started by the client app: stop when it is gone
        from .sync.client import watch_shell

        watch_shell(int(os.environ["MISTER_PLIS_SHELL_PID"]), lambda: os._exit(0))


def _standalone() -> None:
    """On its own (role = "standalone"): the tool sources downloaded from GitHub (mister_plis/tooldownloads.py), before
    this machine's own tool_folders; and stop when the MISTER PLIS app is gone."""
    from .tooldownloads import ToolDownloads

    dl = svc.tool_downloads = ToolDownloads(settings.data_path)

    def tools() -> None:
        folders = dl.folders()
        svc.toolsources.local_paths = [*settings.tool_folder_paths(), *folders]
        svc.toolsources.local_bundled = {p for p in folders if p in dl.bundled_folders()}

    tools()
    dl.on_tools = tools  # which folders to load (the tools themselves are loaded again by whoever changed them)
    if os.environ.get("MISTER_PLIS_SHELL_PID", "").isdigit():
        from .sync.client import watch_shell

        watch_shell(int(os.environ["MISTER_PLIS_SHELL_PID"]), lambda: os._exit(0))


SHELL_APIS = [1]  # the client app's contracts this MISTER PLIS speaks (docs/CLIENT.md, MISTER_PLIS_SHELL_API)


def shell_api_problem() -> str:
    """On a client: why the app that started this MISTER PLIS speaks a contract it doesn't (MISTER_PLIS_SHELL_API), "" if fine."""
    given = os.environ.get("MISTER_PLIS_SHELL_API", "").strip()
    if not role_mod.own_computer() or not given:
        return ""
    try:
        if int(given) in SHELL_APIS:
            return ""
    except ValueError:
        pass
    return tr("The MISTER PLIS app speaks version {given} of its contract with MISTER PLIS; this MISTER PLIS speaks "
              "{have}. Update the app.", given=given, have=", ".join(map(str, SHELL_APIS)))


def load_modules(app) -> None:
    """Load the modules (they add their routes to ``app``), then the lab's setup that needs them. Once."""
    from . import labsetup, storage, updater

    if svc.lab is not None:
        return
    enabled = settings.enabled_modules()
    if role_mod.is_client() and svc.sync_client is not None:  # only the modules the lab has on (its profile)
        on = svc.sync_client.lab_profile().get("modules_on")
        if isinstance(on, list):
            enabled = [m for m in (enabled if enabled is not None else svc.modules.available()) if m in on]
    svc.modules.load(app, enabled, svc, settings.storage_path, settings.data_path, settings.module_settings,
                     svc.templates.env, role=role_mod.ROLE)
    if svc.sync_client is not None:
        svc.sync_client.modules = svc.modules  # the modules' data on this client (Module.sync)
    svc.lab = labsetup.LabSetup(settings.data_path, backups=svc.backups, printer=svc.printer, toolsources=svc.toolsources,
                                modules=svc.modules, registry=svc.registry, jobs_count=lambda: len(svc.jobs.recent(10**9)),
                                updater=updater, storage=storage, receipt_printer=svc.receipt_printer)
    svc.lab.apply_pending_modules()  # a lab file's [module.<id>] tables that waited for their module
    if not role_mod.can("lab_setup") and labsetup.is_new():
        svc.lab.skip("")  # a client has no setup of its own: what it needs comes from the lab's server (/sync)
    if shell_api_problem():
        print(shell_api_problem(), file=sys.stderr, flush=True)

