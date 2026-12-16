"""The inventory: the lab's reagents and consumables (two workbooks in one GitHub repository, synced cell by cell),
orders and notes from the lab (kept in the repository too). See MODULE.md.

A module of MISTER PLIS (mister_plis/modules.py): the base doesn't know it by name.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

from mister_plis import gitutil
from mister_plis.modules import Hooks, Module, NavItem, SettingsTab, SetupField, SetupGroup, plan_rows
from mister_plis.storage import move_folder_once

from .sync import SYNC

HERE = Path(__file__).resolve().parent


# The built-in defaults. Each is kept, once chosen (Settings tab, or a lab file's [module.inventory]), in
# <data>/modules/inventory/settings.json; repo, branch and calculator in config.toml (or
# MISTER_PLIS_MODULE_INVENTORY_<KEY>) win over that.
# calculator: the tool a reagent's "Make a solution" button opens (calculator.py); "" for none
DEFAULTS = {"repo": "", "branch": "main", "calculator": ""}
# What a server from before the lab's setup used without saying so (kept for it the first time; see _migrate); also
# the calculator on its own (role "standalone"), where there is no lab setup to choose one: Solution & dilution, a
# basic tool that comes with MISTER PLIS (the button stays away if it is switched off)
OLD_CALCULATOR = "molarity"


def _setting(ctx, key: str, stored: dict | None = None) -> str:
    """``[module.inventory] <key>`` in config.toml (or ``MISTER_PLIS_MODULE_INVENTORY_<KEY>``), else what is stored,
    else the default."""
    if key in ctx.settings:
        return str(ctx.settings[key])
    if stored and key in stored:
        return str(stored[key])
    return str(DEFAULTS[key])


def _migrate(inv, explicit=()) -> None:
    """A server from before these settings were stored keeps what it used: the repository its copy came from and the
    calculator it had by default."""
    stored = inv.stored()
    existing = (inv.repo / ".git").is_dir() or inv.settings_file.exists()
    if "repo" not in stored and "repo" not in explicit and (inv.repo / ".git").is_dir():
        code, url = inv.git("remote", "get-url", "origin")
        url = url.strip() if code == 0 else ""
        inv.save_settings(repo=gitutil.redact(url))
    if "calculator" not in stored and "calculator" not in explicit and existing:
        inv.save_settings(calculator=OLD_CALCULATOR)


def _problem(r: dict) -> str:
    bad = [s for s in (r.get("steps") or []) if not s.get("ok")]
    return (bad[-1].get("output") or bad[-1].get("name") or "") if bad else ""


def _notify_syncs(service, notifications, source: str, mark, link: str) -> None:
    """Each sync of ``service`` reported to the lab's notifications (mister_plis/notify.py): a failure when it starts,
    a success when ``mark()`` (what the copy holds) changed or it works again."""
    if notifications is None:
        return
    plain = service.sync

    def sync(*args, **kw):
        before = mark()
        try:
            r = plain(*args, **kw)
        except Exception as e:
            notifications.sync_result(source, False, str(e), link=link)
            raise
        if isinstance(r, dict) and "Another sync is still running" not in str(r.get("steps")):
            notifications.sync_result(source, bool(r.get("ok")), _problem(r), changed=bool(r.get("ok")) and mark() != before, link=link)
        return r

    service.sync = sync


def setup(ctx):
    from .calculator import Calculator
    from .service import Consumables, Inventory

    root = ctx.data
    try:
        move_folder_once(ctx.services.data_path / "reagents", root, "The inventory")
    except OSError as e:  # keep working from the old place rather than losing anything
        print(f"Inventory: {e}", flush=True)
        root = ctx.services.data_path / "reagents"
    if getattr(ctx.services, "role", "server") == "client":  # a client: the server's copy, edits sent back (sync.py)
        inv = Inventory(ctx.services.data_path, "", "main", root=root)
        inv.copy_mode = True
        inv.locked = ["repo", "branch"]
        # a note's files aren't in the copy: fetched from the lab's server when someone opens one
        inv.fetch_file = lambda rel, dest: ctx.services.sync_client.module_file("inventory", rel, dest)
        inv.call_server = lambda name, fields, files: ctx.services.sync_client.module_call("inventory", name, fields, files)
        consumables = Consumables(inv)
        calculator = Calculator(ctx.services.registry, _setting(ctx, "calculator", inv.stored()))
        return SimpleNamespace(inventory=inv, consumables=consumables, calculator=calculator)
    if getattr(ctx.services, "role", "server") == "standalone":  # on its own: a copy synced with GitHub directly
        from .standalone import GitHubSync

        stored = Inventory(ctx.services.data_path, root=root).stored()
        inv = Inventory(ctx.services.data_path, _setting(ctx, "repo", stored), _setting(ctx, "branch", stored), root=root)
        inv.copy_mode = True
        inv.locked = sorted(k for k in ("repo", "branch") if k in ctx.settings)
        engine = GitHubSync(inv)
        inv.fetch_file = engine.fetch_file
        inv.call_server = engine.call
        consumables = Consumables(inv)
        calculator = Calculator(ctx.services.registry, _setting(ctx, "calculator", {"calculator": OLD_CALCULATOR, **stored}))
        _notify_syncs(inv, getattr(ctx.services, "notifications", None), "Reagents & consumables",
                      lambda: engine.state().get("head") or "", "/reagents")
        return SimpleNamespace(inventory=inv, consumables=consumables, calculator=calculator)
    probe = Inventory(ctx.services.data_path, root=root)
    _migrate(probe, ctx.settings)
    stored = probe.stored()
    inv = Inventory(ctx.services.data_path, _setting(ctx, "repo", stored), _setting(ctx, "branch", stored), root=root)
    inv.locked = sorted(k for k in ("repo", "branch") if k in ctx.settings)  # set in config.toml: not on the page
    consumables = Consumables(inv)  # a second workbook in the same repository
    calculator = Calculator(ctx.services.registry, _setting(ctx, "calculator", stored))
    _notify_syncs(inv, getattr(ctx.services, "notifications", None), "Reagents & consumables",
                  lambda: inv.git("rev-parse", "HEAD")[1].strip() if inv.has_commits() else "", "/reagents")
    return SimpleNamespace(inventory=inv, consumables=consumables, calculator=calculator)


# ---- the lab's setup (the setup page, a lab file's [module.inventory]; mister_plis/labsetup.py) ----------------------

AUTO = ((0, "only by hand"), (15, "every 15 min"), (60, "every hour"), (240, "every 4 hours"))
GROUPS = [
    SetupGroup("", "Where the inventory is kept"),
    SetupGroup("pages", "Reagent pages"),
]
SETUP = [
    SetupField("repo", "Repository", "repository", "The inventory's git repository: on GitHub, or a folder on this computer "
               "with git in it. Empty: the inventory stays on this server only.",
               placeholder="https://github.com/your-lab/inventory.git"),
    SetupField("branch", "Branch", "branch", placeholder="main"),
    SetupField("auto_sync_minutes", "Sync automatically", "choice", choices=AUTO),
    SetupField("push", "Send the lab's changes to the repository", "bool",
               "Each change made here goes to the repository about 20 seconds later."),
    SetupField("calculator", "Solution calculator", "tool",
               "Each reagent's page gets a “Make a solution” button that opens this tool with the reagent's name, molar "
               "mass and purity filled in.", choices=(("", "none: no “Make a solution” button"),), group="pages"),
]


def _choice(options):
    def check(v):
        if v not in options:
            raise ValueError("should be one of " + ", ".join(map(str, options)))
        return v
    return check


def _bool(v):
    if not isinstance(v, bool):
        raise ValueError("should be true or false")
    return v


def _tool_id(v):
    v = str(v or "").strip()
    if v and not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$", v):
        raise ValueError("should be a tool's id, e.g. molarity")
    return v


def lab_settings(ctx, svc) -> dict:

    st = svc.inventory.settings()
    return {"repo": gitutil.redact(svc.inventory.url), "branch": svc.inventory.branch, "push": st["push"],
            "auto_sync_minutes": st["auto_minutes"], "calculator": svc.calculator.tool_id}


# The tidy-up by a local model was removed in 0.37.0: a lab file that still names its settings is read, and they are
# ignored (said so on the setup page), never refused.
REMOVED = ("ollama_url", "tidy_schedule", "tidy_at", "tidy_until", "tidy_model", "tidy_apply", "tidy_pubchem", "tidy_web_tasks",
           "tidy_think")


def configure(ctx, svc, values: dict, apply: bool, who: str = "") -> list[dict]:
    from mister_plis import gitutil

    removed = [{"key": k, "old": None, "new": values[k], "status": "skip",
                "note": "the tidy-up by a local model was removed in 0.37.0: ignored"} for k in REMOVED if k in values]
    values = {k: v for k, v in values.items() if k not in REMOVED}
    checks = {"repo": gitutil.check_address, "branch": gitutil.check_branch, "push": _bool,
              "auto_sync_minutes": _choice([a for a, _ in AUTO]), "calculator": _tool_id}
    explicit = {k for k in ("repo", "branch", "calculator") if k in ctx.settings}
    rows = plan_rows(values, lab_settings(ctx, svc), checks, explicit) + removed
    if not apply:
        return rows
    new = {r["key"]: r["new"] for r in rows if r["status"] == "change"}
    inv = svc.inventory
    steps = {
        ("repo", "branch"): lambda: inv.set_repository(new.get("repo", inv.url), new.get("branch", inv.branch)),
        ("push",): lambda: inv.save_settings(push=new["push"]),
        ("auto_sync_minutes",): lambda: inv.save_settings(auto_minutes=new["auto_sync_minutes"]),
        ("calculator",): lambda: (setattr(svc.calculator, "tool_id", new["calculator"]), inv.save_settings(calculator=new["calculator"])),
    }
    for keys, fn in steps.items():
        if not any(k in new for k in keys):
            continue
        try:
            out = fn()
            note = f"the old copy is kept as {out['kept']}" if isinstance(out, dict) and out.get("kept") else ""
            for r in rows:
                if r["key"] in keys and r["status"] == "change":
                    r.update(status="done", note=note)
        except Exception as e:  # ToolError, or a folder that couldn't be renamed
            for r in rows:
                if r["key"] in keys and r["status"] == "change":
                    r.update(status="error", note=str(e))
    return rows


def register(app, ctx, svc) -> None:
    from . import web

    web.register(app, ctx.page, svc.inventory, svc.consumables, table_pdf=ctx.table_pdf, calculator=svc.calculator,
                 access=(ctx.settings_access, ctx.work_access), who=ctx.who, log_activity=ctx.log_activity)


def _sync_loop(svc) -> None:  # pragma: no cover - a background thread
    if not svc.inventory.on_client or svc.inventory.github is not None:
        svc.inventory.auto_sync_loop()


def _find_reagents(svc, queries: list) -> dict:
    from .lookup import find

    return find(svc.inventory, queries)


def _reagents(svc, lang: str) -> list:
    from .lookup import reagents

    return reagents(svc.inventory, lang)


module = Module(
    id="inventory",
    name="Inventory",
    setup=setup,
    register=register,
    nav=[NavItem(label="Reagents", href="/reagents", icon="flask", order=30, title="Reagent inventory: where everything is, and what to order"),
         NavItem(label="Consumables", href="/consumables", icon="box", order=31,
                 title="Lab consumables: what there is, and what to order")],
    threads=[_sync_loop],
    templates=HERE / "templates",
    static=HERE / "static",
    styles=["reagents.css"],
    scripts={"settings": ["reagents_admin.js"]},
    panels={"settings": ["panels/sync.html", "panels/columns.html"]},
    settings_tab=SettingsTab("Reagents & consumables", icon="flask", order=50),
    setup_fields=SETUP,
    setup_groups=GROUPS,
    setup_intro="The lab's reagents and consumables: two workbooks in a git repository, edited from the pages and synced cell by cell.",
    lab_settings=lab_settings,
    configure=configure,
    # where a protocol's reagents are, printed on its receipt; the reagents a tool lists (Solution & dilution)
    hooks=Hooks(find_reagents=_find_reagents, reagents=_reagents),
    sync=SYNC,  # on a client: a copy of the server's, edited offline and sent back (sync.py)
    standalone=True,  # on its own: the same copy, synced with GitHub directly (standalone.py)
)
