# Inventory (module `inventory`): Reagents and Consumables

The lab's reagent and consumables inventories:

- two workbooks in one GitHub repository (the lab's inventory repository), edited from the pages;
- each change committed by the person who made it, and merged with GitHub's changes cell by cell;
- orders (To order → Ordered → Arrived), portion labels on the P-touch printer;
- notes from the lab (`info/*.json` in the repository, synced like everything else), with files (`info/files/<id>/`) and a conversation with an agent working on the repository: its messages and questions (yes/no, a choice, a short answer), people's replies and answers. The tidy-up by a local model
  (0.33–0.36) was removed in 0.37.0: it wasn't reliable enough. Its old folder `tidy/` is left on disk, unused.

- **Data:** `<data>/modules/inventory/` (before reorg P5: `<data>/reagents/`, moved once at start, the old folder kept
  as `reagents.migrated-<date>`). Its `repo/` is the clone of the inventory repository; `settings.json`.
  Format: docs/FORMATS.md §5.
- **Settings:** chosen on its Settings tab (the repository: **Change…**), on the setup page, or in a lab file's
  `[module.inventory]` (`repo`, `branch`, `push`, `auto_sync_minutes`, `calculator`; the questions are `SETUP` in `__init__.py`; the
  tidy-up's old keys, `ollama_url` and `tidy_*`, are read and ignored, said so). `repo`, `branch` and `calculator` are stored in `settings.json`; the same keys in `[module.inventory]` of config.toml (or
  `MISTER_PLIS_MODULE_INVENTORY_REPO` etc.) win on that machine, and the page then shows the repository as set there.
  `repo = ""` turns the sync off. `repo` can also be a folder on this machine with git initialised in it
  (`repo = "~/Lab/inventory"`, or a shared disk): it syncs the same way, and the lab's changes are written into that
  folder's files (`gitutil.LOCAL_PUSH`); if someone has uncommitted edits there, the push waits and says so.
  **Another repository** (`Inventory.set_repository`): refused while changes made here haven't reached the current
  one; otherwise the copy is renamed `repo.before-<date>` and the new repository comes in at the next sync, nothing
  mixed in. A copy that was never synced (or had no repository) stays and is sent to the new one. A server from
  before this kept the address its clone came from (`_migrate`). (Before P8 these were the top-level `reagents_repo`,
  `reagents_branch`, `ollama_url`; those are now ignored, with a note in the log.)
- **Pages:** `/reagents…`, `/consumables…` (`web.py`, `templates/reagents.html`, `static/reagents.js`).
- **API:** `/api/reagents/*` (the sync, history and notes are shared), `/api/consumables/*`.
- **On the base's pages:**
  - two sidebar links;
  - its own Settings tab, Reagents & consumables (`SettingsTab`): the GitHub sync, its history (`panels/sync.html`)
    and the columns of both inventories (`panels/columns.html`), driven by `static/reagents_admin.js`.
- **To the solution calculator:** a reagent's page has **Make a solution**, which opens the tool `calculator`
  (chosen when the lab is set up, e.g. `molarity`, Solution & dilution in the basic tools; none by default; a server
  from before this setting keeps `molarity`, and so does MISTER PLIS on its own, which has no lab setup) with the reagent's name, `molar_mass_g_mol` and
  `purity_percent` filled in (`calculator.py`; the base fills a tool's inputs from its address). Shown only while that
  tool is loaded and has the inputs `compound` (with `custom`), `new_name` and `mw`; `purity` (100 if unknown) and
  `density` (cleared) only if it has them. Solution & dilution lists the inventory's reagents itself (`Hooks.reagents`,
  `lookup.py`): it gets the reagent's number (`compound=more&reagent=12`).
- **Background:** the sync loop (every 15 min / 1 h / 4 h, as chosen).
- **On a client** (`role = "client"`, `sync.py`): a copy of the server's repository (no git), edited offline. Each
  change waits in `client-outbox.json` and the server applies it as the person; a cell someone changed meanwhile comes
  back as a conflict for the person (`client-conflicts.json`). New rows get their number from the server. A note's files aren't in the copy: each is fetched from the server when first opened (`sync.file`) and kept in `info-files/<id>/`, beside the copy. A note with files, and a reply, go straight to the server (`sync.call`): they need it reachable; a text note waits in the outbox like any change.
- **On its own** (`role = "standalone"`: the MISTER PLIS app without a lab server; `standalone.py`): the client's
  copy, queue and conflicts, with GitHub standing in for the lab's server, through GitHub's API (no git): a sync reads
  the branch's newest commit, applies the waiting changes to its files with this module's own code (`sync.apply_ops`),
  each one a commit on GitHub with the person's name, moves the branch forward (never forced; if it moved meanwhile, the
  sync starts again from GitHub's newest), then takes the result in as the copy. What only the repository's own copy
  does (a note with files or a reply, a note dealt with or deleted, the columns, an empty inventory) is done on GitHub at
  once (`GitHubSync.direct`, `call`). The repository and its token are set on Settings (Reagents & consumables; Tools &
  GitHub); conflicts are kept or dropped there.
- **Labels:** the portion labels use the base's label printer (`mister_plis/labels.py`). Its layout options (a
  category letter in a square, a large number on the right, GHS pictograms) are generic, so the renderer stayed in
  the base; this module only fills them in.
- **The sync's merge** (`_sync_now` → `_sync_start`, `_take_in`, `_send`; `_resolve`, `_merge_workbook` →
  `_combine`, `_write_merged`): the network (fetch, push of the merge's commit) runs
  outside the inventory's lock, one sync at a time. A merge that fails half-way is aborted, never left for the next
  save to conclude; nothing is saved while `.git/MERGE_HEAD` exists, and a sync undoes a stale one first. Workbooks
  are merged cell by cell; a row added on both sides under one number: the one added here gets the next free number,
  its notes follow it and a note tells the lab (a label may be printed). A clash — the same cell changed differently
  on both sides (say the agent on GitHub and a person here), a row deleted on GitHub and changed here, a cell of a
  column GitHub removed — never stops the sync: GitHub's version is kept, and a note from MISTER PLIS about that row
  (`_clash_notes`, status `new`) lists each cell, the value kept and the value that was here, so nothing is lost and
  the lab and the agent see it. `info/*.json` are merged by status and conversation (both sides' messages kept; a person's reply after the agent's last message opens the note again, else "done" wins; both remarks kept; a note deleted on one side and changed on the other is kept, with its files),
  `mister_plis*.json` key by key (GitHub's, with the settings changed here put back); any other file in conflict
  stops the sync with its own message. Merged cells are unmerged where a value is written; a blank header cell is
  left out without moving the other columns. A failing sync, or changes waiting unsent over 30 minutes, show as a
  banner on the inventory pages (`status()["last_error"]`, `["waiting_since"]`).
- **Edits:** the edit form sends only the cells changed, each with what it was when the form opened (`base`); only a
  cell someone else changed meanwhile is refused. On a client, a row added there and edited before the server
  numbered it is named `new:<first local number>` (sync.py; docs/FORMATS.md). A column whose name ends in `_log` (an
  agent's log, say) is shown and edited as several lines, like the notes.
- **Code:** `service.py` (Inventory, Consumables, the cell-by-cell merge, the notes), `sync.py` (the client's copy),
  `calculator.py` (Make a solution), `web.py`, `templates/`,
  `static/` (pages, admin, CSS, the GHS pictograms: SVG for the screen, PNG for the printed list), `locale/pl.py`, `tests/`.
