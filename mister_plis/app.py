"""The web app: built by :func:`create_app` from the services (mister_plis/services.py), the one middleware
(mister_plis/web/middleware.py), the error contract (mister_plis/web/errors.py) and the routers (mister_plis/routes/),
then the modules — loaded last, so a base route always wins.

Which routers are mounted is the role's (mister_plis/role.py): the routes that change the lab's settings, its accounts,
its setup and the sync API exist on the lab's server only; the Lab server page and ``/api/client/*`` on a client only.

``app`` is this process's app; the names below it (``jobs``, ``backups``, ``modules``…) are the services, for the tests
and the command line (``python -m mister_plis setup``)."""

from __future__ import annotations

import asyncio
import os
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from . import __version__, background, labsetup, locale, role, updater
from .config import settings
from .registry import BrokenTool
from .services import PKG, Services, build, load_modules, svc

build()

from .web import errors as web_errors  # noqa: E402  (the templates need the services)
from .web import middleware  # noqa: E402
from .web.render import page, templates  # noqa: E402,F401


def _reload_tools() -> None:
    svc.registry.load()
    svc.lab.apply_pending_tools()  # a lab file's [tool.<id>] tables that waited for their tool
    locale.reload()  # the tool sources' translations


@asynccontextmanager
async def lifespan(app: FastAPI):
    await asyncio.to_thread(_reload_tools)
    svc.registry.broken += [BrokenTool(mid, err) for mid, err in svc.modules.broken]  # shown with broken tools on the home page
    svc.jobs.load_history()
    background.start(_reload_tools)  # on a server, its tool sources are fetched now, in the background
    svc.modules.start_threads()
    if svc.sync_client is not None and role.can("sync_client"):
        threading.Thread(target=svc.sync_client.run_forever, daemon=True, name="sync").start()
        svc.sync_client.wake()
    stop_jobs = getattr(svc.jobs.runner, "stop_processes", None)
    if stop_jobs is not None and stop_jobs not in updater.before_restart:  # a restart (an update) stops them too
        updater.before_restart.append(stop_jobs)
    announce = role.can("announce") and os.environ.get("MISTER_PLIS_ANNOUNCE_PORT", "").isdigit()
    if announce:  # on the local network, for clients to find it
        from . import discovery

        instance_id = labsetup.read_state().get("instance", {}).get("id", "")
        threading.Thread(target=discovery.announce, daemon=True, name="announce",
                         args=(int(os.environ["MISTER_PLIS_ANNOUNCE_PORT"]), instance_id, __version__)).start()
    yield
    stop = getattr(svc.jobs.runner, "stop_processes", None)
    if stop is not None:  # the jobs' own processes stop with the server (they end as interrupted)
        await asyncio.to_thread(stop)
    if announce:
        from . import discovery

        discovery.stop_announcing()


def _mount(app: FastAPI, router) -> None:
    """A router's routes, as the app's own (one list: tests/test_access.py walks it; a router's routes are kept as they
    are, so two apps of one process — a test's client app — share them)."""
    app.router.routes.extend(router.routes)


def create_app(*, with_modules: bool = True) -> FastAPI:
    """The app for this process's role (role.ROLE, read now). ``with_modules``: load the modules into it (once per
    process: a second app, built by a test as a client, goes without)."""
    from .routes import accounts, client, jobs, lab, labels, pages, receipt, setup, standalone, system, toolsources

    # The API's reference (/api/docs) only where this machine asks for it (api_docs = 1): it maps every route for anyone
    app = FastAPI(title="MISTER PLIS", version=__version__, lifespan=lifespan, redoc_url=None,
                  docs_url="/api/docs" if settings.api_docs else None,
                  openapi_url="/openapi.json" if settings.api_docs else None)
    app.state.role = role.ROLE
    middleware.install(app)
    web_errors.install(app)
    app.mount("/static", StaticFiles(directory=PKG / "static"), name="static")
    routers = [pages.router, jobs.router, labels.router, receipt.router]
    if role.can("feedback_store"):
        routers.append(pages.feedback)
    elif role.can("sync_client"):  # a client: feedback goes to the lab's server with the sync
        routers.append(pages.feedback_client)
    if role.can("lab_settings"):  # the lab's server: its accounts, settings, setup, tools and updates
        routers += [accounts.router, lab.router, system.router, toolsources.router, setup.router]
    if role.can("sync_client"):
        routers.append(client.router)
    if role.can("own_computer"):  # the MISTER PLIS app's: its notifications, Quit
        routers.append(client.own)
    if role.can("tool_downloads"):  # on its own: Settings → Tools & GitHub, Sync now from the app
        routers.append(standalone.router)
    for r in routers:
        _mount(app, r)
    if role.can("sync_server"):  # the sync API for the clients (mister_plis/sync/server.py), and Settings → Devices
        from fastapi import APIRouter

        from .sync import server as sync_server

        sync = APIRouter()
        sync_server.register(sync, svc.sync_svc)
        _mount(app, sync)
    if with_modules:
        load_modules(app)
    return app


app = create_app()

# The services by name (tests, the command line)
jobs, backups, uploads, registry, printer, feedback = svc.jobs, svc.backups, svc.uploads, svc.registry, svc.printer, svc.feedback
lab_accounts, sign_in_throttle, merged_people, modules = svc.lab_accounts, svc.sign_in_throttle, svc.merged_people, svc.modules
toolsources, sync_svc, lab = svc.toolsources, svc.sync_svc, svc.lab
_Services = Services  # what modules get as ctx.services (its marks: tests/test_access.py)
from .routes.jobs import api_job_file  # noqa: E402,F401  (tests/test_security.py reads it)
