# What changed in MISTER PLIS

Newest first. Each version says what a lab will notice. The version numbers (`MAJOR.MINOR.PATCH`): MAJOR for a change
a lab must act on (e.g. a data format older versions can't read), MINOR for new features, PATCH for fixes. The formats
each version writes are in `mister_plis/formats.py`; every format is described in docs/FORMATS.md.

## 0.50.1 — 2026-12-18

- Reagent numbers with a letter, such as the stains' B1, B2…, are found on protocol receipts like plain numbers:
  `#B12` (or `#b12`) finds stain B12, and a plain `B12` lists stain B12 first, then any reagent named B12.

## 0.50.0 — 2026-12-16

- Solution & dilution lists the 20 reagents last used in it, from the lab's inventory, in alphabetical order, instead
  of a fixed list of compounds. “Another reagent from the inventory…” picks any other one, “Other” is for what isn't in
  the inventory, and compounds the lab saved stay in the list. The list starts empty and is the same for everyone.
  Older results still open with the compound they were made with.
- For tool authors: toolkit 1.6 adds `lab_reagents()` and `inputs.Select(more=…)`; modules can give a lab's reagents
  (`Hooks.reagents`).

## 0.49.0 — 2026-12-15

- A result can be printed on the receipt printer: the “Receipt” button above a result whose tool marks a table for
  it prints the main number, the recipe, warnings and that table with a tick box per row — e.g. Chlorophyll
  concentration and Protein assay print each sample's concentration, the sample volume for the chosen amount and the
  buffer to add, so every sample ends up at the same final concentration. Numbers use the decimal mark of the
  person's settings, lined up in each column.
- For tool authors: toolkit 1.5 adds `receipt=` to `outputs.Table` (the columns to print) and `outputs.Metric`
  (whether a number is printed large).

## 0.48.0 — 2026-12-14

- Protocols print on a thermal receipt printer: the “Receipt” button under the protocol prints a short strip to take
  to the balance instead of an A4 sheet — the main numbers large, the recipe, warnings, and where each reagent is
  kept (its inventory number and storage place, in a “To fetch” list at the top and next to each result; a number
  can be typed in when it isn't found). Any driverless IPP receipt printer works, on the network or on a USB cable to
  the server (Settings → Exports & printing → Receipt printer, or `[receipt_printer]` in the lab file). A client
  prints through the lab's server while it can reach it.
  A receipt is at most 1.5 m long, and one sent while the printer is busy waits up to 2 minutes for it.
- Modules can tell where a reagent is kept (`find_reagents`); the inventory finds it by name, formula or number.

## 0.47.2 — 2026-12-10

- Inventory: a reagent a computer added, renumbered by a merge with GitHub, keeps receiving that computer's later
  edits (they could land on the reagent now under its old number).
- A lab name longer than 60 characters in config.toml no longer stops the setup page and the lab file (it is cut).
- An odd `wait` when running a tool, or an empty number of days for backups, is an answer instead of a server error.

## 0.47.1 — 2026-12-10

- The row-of-buttons choice from 0.47.0 is taken out again (a list does the same); the toolkit is 1.4 again. No tool
  used it.

## 0.47.0 — 2026-12-10

- A tool can show a choice as a row of buttons, every option in sight, instead of a list (toolkit 1.5:
  `inputs.Select(radio=True)`); the chlorophyll tool's method choice uses it.

## 0.46.2 — 2026-12-10

- Inventory: changing an existing reagent or consumable on its edit page works again (every save was refused as
  "someone changed it"). A row added on the page keeps the Excel table's filter range in step (Excel called the file
  damaged). A note whose time was written by hand as text no longer stops the inventory's sync.
- Time Machine: a removed result that had completed a task can be brought back from the history.
- Clearing the job history deletes only the jobs the dialog showed: one that finished while it was open stays.
- Downloading the lab file works for a lab whose name has Polish letters; a `file://` tool catalogue or release feed
  set on Settings no longer stops the setup page and the lab file.
- Sync: a module's error no longer leaves a computer's sync stuck as "busy" until a restart; a job sent to the server
  while it restarts or its storage folder moves waits for the next sync instead of failing for good, and the server
  takes no client jobs while its storage folder is copied (they would have been left behind). A snapshot of the
  settings leaves out the sync's state (bringing one back made computers miss new jobs). A job file with `#` or `?` in
  its name comes to the computers. A tool's packages on a Windows computer are no longer half-deleted when updated.
- The backup folder's index is no longer rewritten at every look when the folder also holds copies of the settings.

## 0.46.1 — 2026-12-09

- Nothing a lab will notice: the code was tidied (one way to switch a folder into place, what the notebook's and the
  inventory's git copies share in one place, `jobs.py`, `labsetup.py` and the sync client split into smaller files).

## 0.46.0 — 2026-12-09

- **The lab's settings are copied to the backup folder once a day** (`<backup>/MISTER PLIS settings/`, the newest 14),
  so they outlive the server's disk. Never the accounts' passwords nor the tokens.
- **A damaged `lab.json` no longer sends a set-up server back to the setup page** (where the lab file would be applied
  over the lab's settings): the copy kept before its last change is read instead. Settings files are now written
  safely everywhere (flushed to the disk, a unique temporary file), so a power cut leaves the old or the new one.
- **One update at a time:** a manual update, a branch switch, going back and the nightly update no longer run git and
  pip at once. A restart stops the jobs' processes first, so none keeps running without a server, and the nightly
  update waits for a job that started while it installed packages.
- **Inventory: a cell changed differently on GitHub and here no longer stops the sync** (nor one changed here in a row
  or column removed on GitHub): GitHub's value is kept, and a note from the lab about that row lists the value kept
  and the one from here.
- **Inventory: a note deleted on one side and changed on the other** (a reply, the agent's question) is kept, with its
  files, instead of being dropped.
- **Inventory: "copy for an agent" shows the agent's questions,** whether a note waits for an answer, and the older
  `agent_note`.
- **Inventory: a new lab's workbooks have the columns an inventory agent uses** (PubChem identity,
  `ghs_hazard_statements` / `ghs_source` / `ghs_verified`, five producer slots with lot and bottle dates,
  `name_check_notes`, `supplier_findings`, `agent_log`; consumables get `agent_log`). The pictogram column is now
  `ghs09_environmental`; older workbooks' `ghs09_environment` still works.
- **Computers: tools and the modules' data are downloaded to disk, not held in memory,** on the server and the
  computer (a notebook with many pictures no longer needs hundreds of MB of RAM). A tool source's copy leaves out
  local environments and caches (`.venv`, `.pytest_cache`, `node_modules`…).
- **Computers: the Lab server page warns when the connection isn't encrypted** (http to another computer, outside
  Tailscale).
- **Computers:** one computer's large upload no longer holds up the others'; a job sent twice at once (after a lost
  answer) no longer fails with a spurious error; a switch of a copy cut short keeps the old copy.
- **Tool sources:** an address with a token in it is refused (it would be kept and shown), and a source that isn't
  trusted can't be added by its `git@` address (it would use the server's SSH keys).
- **Old-format (v0) backups:** importing one never follows a link out of it.
- **Mac service (`install_service.sh`):** the log is set aside once it passes 20 MB; a folder name with `&` or `<`
  works. **Docker:** the health check follows `MISTER_PLIS_PORT`. **Releases:** the feed names the image by its
  registry digest (`IMAGE_REPO=…`), never a local tag.

## 0.45.3 — 2026-12-09

- **A reply the inventory agent never saw opens the note again,** even when the agent closed the note later by its
  own clock: a note's status after a sync follows what each side had seen, no longer whose clock said later. A note
  closed here while the agent asked something keeps the question.
- **A force-push on the inventory's GitHub repository is followed, not undone:** the server takes GitHub's history,
  makes its own unsent changes again on top, and keeps the old history under `refs/mister-plis/rewritten/…`. It used
  to merge the old history back and push it again (bringing back, say, a file taken out on purpose).
- **`account reset` on the command line signs the person out of the running server at once** and removes their paired
  computers, as a reset on the Settings page does. Before, the server kept their sessions until it restarted.
- Polish: "Merge into…", "Storage folder" and the "copied" badge each have one translation (some were given twice).

## 0.45.2 — 2026-12-09

- **The update channel stays as the lab chose it:** saving the nightly update's settings (and every nightly run) no
  longer erased the stable/beta channel and the release feed.
- **Sync with git refuses to run over files changed on this machine,** as going back and switching branch already did:
  a failed update would have undone them.
- **Computers get the basic tools again when their version moves** without a new version of MISTER PLIS (they compare
  the commit the tools were fetched at, no longer the app's version).
- **A git that was stopped half-way no longer blocks the reagents and the notebook:** a lock file it left more than 15
  minutes ago is removed. While another git holds the lock, saving a reagent says it couldn't be saved (it used to
  pass as "nothing changed"), and a sync that can't start its merge says so (it used to record a merge that didn't
  bring GitHub's changes).
- **A computer's sync goes on past one problem:** a job whose files arrive damaged is fetched again at the next sync
  while the others still come, and a tool source whose packages can't be installed is tried again after 6 hours, not
  at every sync — the notebook and the inventory still sync meanwhile. The problem is shown as the sync's error.

## 0.45.1 — 2026-12-05

- MISTER PLIS on its own: a reagent's page has **Make a solution** again; it opens Solution & dilution (there is no
  lab setup there to choose the calculator).
- Basic tools 1.2.1: in Polish, Solution & dilution says "Masa naważki" and "Stężenie" (was "Masa odważki",
  "Stężenie masowe").

## 0.45.0 — 2026-12-04

- **The All tools page shows the lab's pages too:** Reagents, Consumables, the Lab notebook… as cards, like the tools.
- **What you untick on Settings → You leaves the All tools page as well as the sidebar** (now "Pages and tools you
  use"), and Jobs & results and the lab's pages can be unticked too. A link at the bottom of the All tools page leads
  back to the choice.

## 0.44.1 — 2026-12-04

- MISTER PLIS on its own: the tool sources on Settings → Tools & GitHub line up with the rest of the panel (the
  switch and the name were stuck to its left edge).

## 0.44.0 — 2026-12-04

- **MISTER PLIS on its own: the MISTER PLIS app without a lab server** (`role = "standalone"`; the app asks at its
  first start, from its version 0.6.0). No sign-in and no pairing. Its tools are downloaded from GitHub (the basic
  tools at once; the lab's own by their repository, Settings → Tools & GitHub, where private repositories get a
  token), and the reagents and consumables sync with the lab's GitHub repository directly, without git: changes made
  on the computer wait there, even offline, and each reaches GitHub as a commit with the person's name; a cell changed
  on GitHub meanwhile is shown on Settings → Reagents & consumables to keep yours or GitHub's. Labels print to the
  printer set on Exports & printing. docs/CLIENT.md, "On its own".
- **Choose the tools in the sidebar** (Settings → You → Tools in the sidebar): untick the ones you don't use and the
  sidebar keeps only the rest — Solution & dilution and Chlorophyll, say. They stay on the All tools page; a tool
  added later is shown until you untick it. Per browser, like the other settings on You, on the server and in the app.

## 0.43.4 — 2026-12-04

- **Printed tables fill the page's width:** the reagent and consumables lists, "To order" and a result table's PDF no
  longer stop short of the right margin; the room left over widens the text columns, numbers stay as they are.

## 0.43.3 — 2026-12-04

- **The Mac server's notifications come from MISTER PLIS Server,** with its name and icon, instead of from Script
  Editor. Needs the app rebuilt (`./scripts/build_app.sh`) and put in Applications; the first time, macOS asks
  whether it may show notifications. Clicking one opens MISTER PLIS. An older app keeps showing them as before.

## 0.43.2 — 2026-12-04

- **The MISTER PLIS app says when a long job on this computer is done.** A tool that ran there for more than 2 minutes
  (a render, say) is announced when it ends, with what it was and how long it took ("gyroid.blend — the results are
  ready (36 min)"); turn it off under "Long jobs on this computer" in Settings → You.
- **A sync's notification says which jobs moved** ("Sent: Blender render (gyroid.blend)") instead of only counting
  them, and is left out when those jobs were announced already (finished here, or back from the lab's server).

## 0.43.1 — 2026-12-03

- **Choosing "GHS pictograms" in Columns… puts them where the ✓ columns were.** The nine yes/no GHS columns it
  repeats are taken out, so the pictograms show in the list (and on the PDF made from it) instead of far off to the
  right, after them.

## 0.43.0 — 2026-12-03

- **GHS pictograms and storage categories in colour on the printed list.** Choose the "GHS pictograms" column
  (Columns…, or for the PDF in Settings → Reagents & consumables) and the PDF of the reagents prints the pictograms
  themselves, in colour, about 5 mm high, instead of their names; the storage categories print as coloured badges, as
  on screen. In the list on screen the GHS column shows the pictograms small as before; it now sits just before the
  nine yes/no GHS columns in the column pickers, where it is easy to find.

## 0.42.0 — 2026-12-03

- **Notifications.** A bell in the sidebar lists what happened, and each person chooses on Settings → You which kinds
  they get, and deletes their own (one, or all). On the lab's server: your jobs that finished or failed, everyone's jobs
  (admins), syncs of the reagents and the notebook that worked or failed, backups that worked or failed, the nightly
  update, a new computer connected, new feedback and low disk space. In the MISTER PLIS app: jobs back from the lab's
  server (not the tools that run on the computer itself), syncs that worked or stopped, and changes that need a look.
- **As the computer's own notifications:** the MISTER PLIS app shows them on macOS, Windows and Linux (with an app
  from 0.5.0); a browser shows the server's once allowed on Settings → You (browsers allow it only over HTTPS); and the
  server's own screen shows the ones chosen on Settings → Server & updates (a Mac, Windows or a Linux desktop; nothing
  on Docker).

## 0.41.0 — 2026-12-03

- **The app on the lab's notes:** a note with files, and a reply to a note, can now be sent from the MISTER PLIS app
  (while it reaches the lab's server), not only on the server.
- **Renaming a job in the app** reaches the server, and a rename on the server of a job sent from the app reaches the
  app. Deleting a job still doesn't travel: each side keeps its own copy until its own clean-up.
- **No going back to a version that can't read the lab's data:** *Go back* and switching branches are refused when that
  code can't read the formats this version has written. The apps follow their server, so they're covered too.

## 0.40.0 — 2026-12-03

- **Sign-in stops guessing.** After five wrong passwords for one name (from any computer), that name is locked for a
  minute, then twice as long after each further wrong one, up to an hour; the message says how long to wait. An admin's
  password reset ends the lock at once. The same counts for pairing the MISTER PLIS app and for the current password
  asked when changing one. One address is still refused after 20 wrong passwords in a quarter of an hour.
- **The MISTER PLIS app opens the files of notes from the lab** (photos and documents under *Info from the lab*): each
  comes from the lab's server the first time it is opened, and stays on the computer.
- **Plainer texts on the Reagents and Consumables pages:** *Add info* and *Info from the lab* say what they are for,
  without examples.

## 0.39.0 — 2026-12-02

- **Notes from the lab carry files, and an agent can talk back.** *Add info* has **Attach** (or paste or drop):
  photos of labels, an SDS, a supplier's list — kept in the inventory repository next to the note, so an agent working
  on it sees them (large photos are scaled down). Under each note is its conversation: the agent's replies and
  questions — yes/no and choices answered with a button, a short answer typed in — and **Reply** for anything more,
  with files. A reply or an answer opens the note again for the agent; a note waiting for you says *the agent asks
  you*. Changes made here and by the agent on GitHub at the same time are merged, nothing lost. On a computer with the
  MISTER PLIS app, notes are still sent there, files and answers only on the lab's server.

## 0.38.2 — 2026-12-02

- **Reagents & consumables: a column whose name ends in `_log`** (e.g. `agent_log`, where an agent working on the
  inventory repository writes what it changed and why) is shown and edited as several lines of text, like the notes.

## 0.38.1 — 2026-12-02

- **A server updated with git follows the lab's release channel:** with `[updates] channel = "beta"` (the lab file or
  Settings), a new Mac app — which starts on `stable` — moves to the `beta` branch at its next update, Sync with git or
  the nightly one, and follows it from then on. Back to `stable` only once `stable` has everything it runs; never to
  older code. A branch picked with **Run another branch** still wins.

## 0.38.0 — 2026-12-02

- **A note of the lab notebook as a PDF:** the **PDF** button beside a note (on its page and in the Notes panel)
  makes a printable document in the style of the other reports — the same header and footer, with the note's
  headings, lists and tick boxes, callouts, tables, code, embedded notes and pictures.
- **Feedback from the MISTER PLIS app:** the Feedback button is in the app too. What is written there goes onto the
  lab's server's Feedback list — at once, or with the next sync when the server can't be reached (until then it is
  in the *Lab server* page's queue).
- **Several rows of a sample table at once:** tick rows in the new first column (shift-click for a range, the box in
  the title row for all), then change a cell in one of them — e.g. the excitation in the 77 K tool — or click a column
  title, and all the ticked rows change.
- The sidebar stays in place when a long tool form (SPIRE, Blender) is scrolled to the bottom.

## 0.37.0 — 2026-12-02

The December audit's fixes (docs/AUDIT_2026-12.md). **To act on:** if Settings → Jobs & backup says the backup folder
"doesn't look like ours", check the disk is connected and choose the folder again.

- **New tools arrive by themselves:** when the server updates by itself at night, the lab's own tool sources that follow
  a branch bring in their new commits too, and the server restarts to load them (Settings → Server & updates says
  which). A pinned or untrusted source still waits for a person. Computers with the MISTER PLIS app get the server's
  tools at their next sync.
- **The reagents' tidy-up by a local model is gone** (with its PubChem lookups and tasks for a web agent): it wasn't
  reliable enough. **Notes from the lab stay** — left on any reagent's or consumable's page, kept in the inventory
  repository and synced with GitHub, marked dealt with by a person. A lab file that still names `ollama_url` or
  `tidy_*` is accepted and those settings are ignored; the old `tidy/` folder is left as it was.
- **The app on a computer is clearly not the server.** The lab's settings, sign-in, setup and feedback don't exist
  there; it shows the lab's name, uses its language and only its modules; texts that sent people to server settings
  say the lab's server instead; Settings → You shows who it signed in as. *Stop syncing* says what still waits, and
  your jobs stay readable afterwards; pairing with another lab holds old labels and changes until you choose.
- **Updates can't leave a broken server.** A failed install is undone; a server that crashes after an update goes
  back to the last code that started; Settings → Server & updates can go back to the version before the last update.
  The server answers at once at start (tool sources are fetched in the background).
- **Backups:** only into a folder this server has marked as its own, so an unmounted NAS is reported instead of
  becoming "the backup" (and no job is deleted because of it). One bad job no longer stops every later backup.
  Failed or cancelled jobs that kept their input files are backed up before they are cleaned up; jobs brought back
  from a backup stay. Time Machine's backup says when it fails.
- **The inventory never loses an edit:** a sync that breaks half-way is undone; two reagents added at once here and
  on GitHub get different numbers (the one added here is renumbered, and you are told); a computer's edit of a
  reagent it just added lands on that reagent; editing a form only refuses the cells someone else changed; merged
  cells and empty header cells in Excel no longer break saving. The Reagents and Consumables pages say when the sync
  is failing.
- **Security:** a computer's job can no longer carry raw HTML to everyone's pages; plain web forms can't trigger
  actions; a password reset disconnects that person's computers; sign-in throttling can't lock the admin out;
  members no longer see server folders; changing or deleting someone else's job, kept result or note is in the
  activity log.
- **Tools:** the basic tools bundled are the new ones (one curve fitter — a flat standard curve is now an error, not
  R² = 1 — LOD/LOQ in the plate assay, decimal-comma Shimadzu files). Number fields refuse nan / inf. Uploaded names
  keep their Polish letters. Calculators stay instant while long jobs run. Toolkit 1.4.

## 0.36.0 — 2026-12-02

- **"Add to Time Machine" asks which project.** A dialog offers the lab's projects, a new project (named right
  there), or none; on the server, the open tasks too. The project chosen last is ticked the next time. A re-run of a
  kept result still joins that result without asking.
- **A new project from a computer.** On a client, a project named in that dialog waits in the sync queue with the
  addition; the lab's server makes it when the addition arrives (or uses its project with that name), and the
  client offers it for further additions meanwhile.

## 0.35.0 — 2026-12-01

- **A lab server needs its admin account first.** A server without an account no longer runs open: every page leads
  to the page that makes the first account (an admin) — from another computer with the server's setup code, which it
  prints when it starts. Nothing else works until then, a client's pairing included. A server that has been running
  without accounts asks for it after this update; a new server asks for it before its setup.
- **Remember me** on the sign-in page. Ticked, the sign-in lasts 30 days on that browser, as before; left off, it ends
  when the browser is closed (or after 12 hours unused): for computers several people use.
- **A client starts with the lab server and the sign-in.** From its first start until it is paired, the client app
  shows only the Lab server page (no sidebar); every other page leads there and every other request is refused. The
  password is always asked.

## 0.34.0 — 2026-12-01

- **See what the tidy-up's model said.** Settings → Reagents & consumables → Tidy-up → *What the model said*: each
  answer of the last run, what it was about, how long it took, what it was told before a second try, and its
  reasoning when thinking is on.
- **A note that only needs the web becomes a task for the web agent.** The local model was told to call such a note
  unclear, so "check the hazards of the Duchefa agar" waited for a person instead of reaching the web agent. A web
  task for a reagent that isn't in the list now gets a second try, and a note about a reagent the inventory doesn't
  have is asked about instead of matched to a similar name.

## 0.33.0 — 2026-12-01

- **The reagents' tidy-up does more, with two agents.** The local model (Ollama) now also checks recent edits for
  obvious mistakes, and puts a producer a reagent doesn't have yet into its next free producer slot ("seven 2.5 L
  bottles from Merck and three 1 L from Roth"). New checks, listed for a person: a wrong CAS check digit, the same
  reagent twice, a molar mass that doesn't fit the formula, an H statement without its pictogram. Optionally, empty
  identity cells (CID, names, formula, molar mass) are filled from PubChem.
- **Tasks for a web agent.** What only the web can tell (hazards from the safety data sheet, product pages, storage)
  can be written as tasks into the inventory repository's `agent-tasks/` folder, for an agent with web access (e.g. a
  scheduled Claude Code routine). Its answers (`agent-results/`) come back with the sync, are checked like edits and
  always wait for a person, with their sources. See docs/TIDY_AGENTS.md.
- **Both agents' instructions can be changed** on Settings → Reagents & consumables → Tidy-up, with Reset to default.
- **Lighter on the computer.** The model is asked only for the memory (context) each question needs, is unloaded
  as soon as a run ends, and doesn't "think" unless **Let the model think** is ticked. A scheduled run can have a
  **Stop by** time (e.g. 06:30): it stops asking the model then, and the rest waits for the next night.

## 0.32.2 — 2026-12-01

- **Out of the lab server's reach is no longer shown as an error.** On *Lab server*, an app that can't reach the server
  (away from the lab's network, the VPN off) now says calmly that everything keeps working on the computer and what
  waits is sent at the next sync, with the technical reason in small print. *Your jobs on the lab's server* says the
  jobs show up once the server is reached. Other sync problems (signed out, refused) are still shown in red.

## 0.32.1 — 2026-12-01

- **The lab notebook shows up without a refresh.** After Sync notes or Save and sync on Settings → Lab notebook, the
  Notes panel beside the page shows the new notes straight away. A notebook switched on from that tab (it was off
  when the page opened) reloads the page once it has synced, so its panel and link appear.

## 0.32.0 — 2026-12-01

- **"Add to Time Machine" on the MISTER PLIS app.** The app gets the lab's Time Machine projects and which jobs are kept
  in it (not Time Machine itself: that is browsed on the lab's server). Pressing the button asks for a project; the
  addition waits in the sync queue, even offline, and the server adds the job, into that project and as its person,
  once the job has reached it. A waiting addition can be taken out of the queue (on the result, or on *Lab server*).
- A job made on a computer can be kept in Time Machine, and found in the backup catalogue, also on the lab's server:
  before, its number (which ends in the computer's name) wasn't taken for a job number.

## 0.31.2 — 2026-12-01

- **Set up on the setup page works without pressing Enter or Check first.** It was greyed out after loading a lab
  file or typing an address until Check had run. Check is now an optional look first; editing after it clears its
  out-of-date list.

## 0.31.1 — 2026-12-01

- **The Mac server app is now "MISTER PLIS Server.app"** (dark icon), so it can sit in Applications beside the
  MISTER PLIS app (the client, light icon). It keeps the same data folder (`~/Library/Application Support/MISTER
  PLIS`) and Keychain token: build it with `./scripts/build_app.sh`, put it in Applications, and delete an old
  server-app copy named "MISTER PLIS.app" (check it's the server: its icon is dark).

## 0.31.0 — 2026-12-01

- **A queue of what waits for the lab's server, on the MISTER PLIS app.** The *Lab server* page lists, oldest first,
  the jobs kept for the server to run, the finished jobs not sent yet, the labels to print and the changes (e.g.
  reagent edits) not sent yet.
- **Labels can be printed from the app while the server can't be reached.** They wait in the queue and print at the
  next sync. Labels kept longer than 12 hours wait for *Print* (a late print surprises); a print the server couldn't
  do (no printer…) waits for *Print* or *Remove*. The server never prints the same queued labels twice.

## 0.30.0 — 2026-12-01

- **Once the lab has accounts, every computer syncs as an account.** A computer paired by a name alone, before the lab
  had accounts, is refused until its person signs in again; the MISTER PLIS app then shows the sign-in with the reason
  and the server's address filled in. Its jobs stay on it and are sent after signing in.
- The app goes back to the sign-in whenever the server no longer takes the computer (removed from Settings → People).

## 0.29.2 — 2026-12-01

- **The MISTER PLIS app connects only to a lab server that is set up.** Before, a server still waiting for its setup
  accepted a computer from its own machine with just a name. The *Lab server* page now shows such a server as "not set
  up yet".

## 0.29.1 — 2026-12-01

- **"Restart" works on a development server too** (`--reload`): its file watcher starts it again, in its terminal,
  instead of the button saying to restart it from the terminal.

## 0.29.0 — 2026-12-01

- **The MISTER PLIS app starts with signing in.** Until a computer is paired with the lab's server, every page leads to
  the *Lab server* page, which asks only for the person's account; after that the tools are there, offline too. Every
  job on a computer is its person's from the first one.

## 0.28.3 — 2026-12-01

- **The MISTER PLIS app syncs with a lab whose notebook folders have Polish names.** The notebook's version names its
  folders ("Protokoły/Metody"), and it was sent where only Latin-1 letters may go: every sync ended in "HTTP 500".
  It is now percent-encoded on the way.
- **The app learns what the server runs at the start of each sync,** so it follows a server update even when a later
  step of the sync fails.

## 0.28.2 — 2026-12-01

- **A development server (`--reload`) tells the MISTER PLIS app the commit it runs now,** not the one it started with:
  its code follows the checkout, so after a commit the app kept installing the older version.

## 0.28.1 — 2026-12-01

- **Running the tests no longer signs people out of a server on the same checkout, nor unpairs its computers.** The
  tests kept their data apart but used the checkout's own `secrets/` (sign-in sessions, paired computers): each run
  emptied them. They now run in an instance folder of their own.
- **The MISTER PLIS app also finds a lab server on the same computer**, one started for this computer only (port 8000),
  which isn't announced on the network.
- **Enter connects on the app's *Lab server* page:** *This computer's name* is filled in with the computer's name, and
  a field left empty is named, instead of nothing happening.

## 0.28.0 — 2026-12-01

- **The MISTER PLIS app finds the lab's server by itself** on the lab's network, as a phone finds a printer: the server
  announces itself (Bonjour / mDNS), and the app's *Lab server* page lists it with its address filled in — only the
  person's name and password are left. A server is offered only when it answers with the identity it announced. On
  another network or over a VPN the address is typed, as before. Linux servers: allow UDP port 5353 from the lab's
  network (DEPLOY_LINUX.md); `announce = false` in `config.toml` turns it off. New package: `zeroconf`.
- `scripts/lock.sh` runs on a Mac too (its header line needed GNU sed).

## 0.27.1 — 2026-12-01

- **A client no longer shows "Duplicate tool id"** for a lab tool that stands in for a bundled one (Molarity, say)
  when its tools were synced by an older version and it hasn't synced since: it knows the bundled sources from
  MISTER PLIS's own list until the server says.

## 0.27.0 — 2026-12-01

- **Clients follow their server:** a client tells the client app which version of MISTER PLIS the lab's server runs,
  and the app (0.3.0) installs that same version, so updating the server updates every client at its next sync.
- **Settings on a client holds only its own settings** (You, Exports & printing). The lab's settings — tools,
  folders, people, the label printer, updates — are changed on the lab's server: a client showed them before but they
  did nothing there. Its Settings page links to the server's.
- **A client stops when its app is gone:** MISTER PLIS on a client used to keep running when the app crashed or was
  killed, syncing beside the one the app started next. It now stops by itself.

## 0.26.0 — 2026-12-01

- **The basic tools 1.1.0:** Colorimetric assay has a **Method** list — Bradford, Bio-Rad DC, Lowry, BCA, Folin–Ciocalteu
  phenolics and the methods your lab saves — which sets the wavelength, unit, curve and standard series ("Other / new
  method" keeps the form's own fields, as before). New: **Assay reagents**, how much of each reagent and standard to
  prepare, with serial dilutions and names for the spectrophotometer; a method saved there appears in Colorimetric
  assay too. A lab that had Assay reagents among its own tools keeps its saved methods.

## 0.25.3 — 2026-12-01

- **On a computer, the lab's own tool stands in for the one MISTER PLIS brings, as on the server:** a lab tool with the
  same id as a basic tool (Solution & dilution, say) no longer fails to load as a duplicate. A lab's tool source whose
  name isn't its folder's also gets its own packages on a computer now.

## 0.25.2 — 2026-12-01

- **Sync now no longer fails on a computer when a tool source needs no packages of its own** (the basic tools: their
  only package, scipy, comes with MISTER PLIS). Its first sync stopped with an error.

## 0.25.1 — 2026-12-01

- **The Mac app has no separate title bar:** the sidebar and the top bar reach the top of the window, under the window
  buttons; drag the window by the top bar (or the top of the sidebar), double-click it to zoom.

## 0.25.0 — 2026-11-30

- **MISTER PLIS on your own computer (a client), synced with the lab's server** (docs/CLIENT_PLAN.md). The new MISTER PLIS app for
  Macs and Windows computers ([MISTER_PLIS-client](https://github.com/michalby/MISTER_PLIS-client)) runs the tools on
  the client, with or without a network; whenever the client reaches the server, it sends the jobs it ran (backed up on
  the NAS as any other) and brings its person's jobs from the server. The client keeps the newest 100 (older ones stay on
  the server; *Bring here* gets one back). **Lab server** in the client's sidebar connects it, with the person's name
  and password.
- **Tools that need the server run there:** Settings → Tools → **From clients** chooses them (`[tools] on_server` in
  a lab file); a tool needing a program or a GPU the client lacks goes there anyway. The job waits on the client,
  runs on the server when the client reaches it, and its results come back.
- **The lab notebook and the reagents on the client too:** the notebook read-only, the reagents and consumables
  editable offline. Each edit reaches the server (and GitHub) as the person's own; a cell someone changed meanwhile is
  kept and the person chooses whose value stays.
- **Labels printed from a client** go to the lab's printer through the server.
- **Settings → People → Devices**: the computers that sync with the server; removing one (or its account) stops its
  sync at once.
- A reagent changed on a client while it syncs stays shown there until the server has it.
- `httpx` is one of MISTER PLIS's packages now (the next update installs it).

## 0.24.0 — 2026-11-29

- **MISTER PLIS installs on a phone's home screen** as an app of its own (Android: ⋮ → *Install app*; iPhone: Share →
  *Add to Home Screen*; Chrome or Edge on a computer: the install button in the address bar): its icon, full screen,
  always the server's version — no app store. It needs HTTPS (docs/DEPLOY_LINUX.md, "On a phone").
- **When the server can't be reached** (out of the Wi-Fi's range, the VPN off), the installed app shows a page that says
  so, with *Try again*, instead of the browser's error. Nothing of the lab's is kept on the phone.
- docs/DEPLOY_LINUX.md, "On a phone": how to reach the server from rooms the lab's network doesn't cover.
## 0.23.2 — 2026-11-26

- No made-up names anywhere else either: the boxes for your name, a new account's person, the lab's name (setup page
  and Settings → Server) and a Time Machine task's or added result's title no longer suggest one, nor does the
  tool source name box or the transfer folder box on the setup page. The lab name box shows the lab file's name when
  there is one. The "Your name" help and the message asking for a person's name have no example name any more.

## 0.23.1 — 2026-11-26

- No example names in the forms: the Title and File name keyword boxes of a tool, a result's title and the sample
  name boxes of plate layouts and regions on a picture no longer suggest a name ("e.g. WT vs mutant…"). The Title box
  says what it is for.

## 0.23.0 — 2026-11-14

- **The basic tools come with MISTER PLIS**: Solution & dilution, Plate assay (96-well, standard curve) and
  Colorimetric assay (standard curve), from the public `michalby/MISTER_PLIS-basic-tools`. A server fetches them at its
  next start (Settings → Tools lists them as "basic", version v1.0.0); a lab can switch them off there.
- They are fetched by the commit `bundled-tools.toml` lists, so a moved tag can't change what a server runs.
- A lab's own tool with the same id as a basic one (e.g. its own Solution & dilution) is the one used, with no
  message about a duplicate.
- MISTER PLIS's code is public: `michalby/MISTER_PLIS` (branches `stable` and `beta`), GNU GPL v3.0 or later.

## 0.22.0 — 2026-11-14

- **MISTER PLIS is free software** under the GNU General Public License v3.0 or later (`LICENSE`).
- **The basic tools come by themselves**: a server running from a git checkout fetches the tool sources that come with
  MISTER PLIS (`bundled-tools.toml`) when it starts, at the listed tag, and again when an update lists a newer one —
  as a release already brought them. Settings → Tools shows each with its version, and why it couldn't be fetched.
  None is listed yet: the basic tools (Solution & dilution, a plate assay and a colorimetric assay) are listed once
  their public repository exists (docs/PUBLISHING.md).
- `scipy` is now one of MISTER PLIS's own packages (the basic tools need it); the next update installs it.

## 0.21.0 — 2026-11-14

- **Regions on a picture, named like a plate:** regions that are wells of a grid (e.g. the leaf-disc chambers of an
  IMAGING-PAM) are shown as plates beside the picture, and named exactly as on the protein plate layout — drag across
  wells or click a row/column label, type one name or several (one per row / column), Apply. Other regions are listed
  beside the picture. A picture menu above it shows whichever pictures the tool offers.
- A suggestion that arrives while you are already naming or moving regions no longer undoes that.

## 0.20.1 — 2026-11-14

- The setup page's list of lab files has **`labs/example.toml`**: a made-up lab set up the way most labs will be (its
  own tools, the notebook and inventory from their empty templates), to copy and change.

## 0.20.0 — 2026-11-14

**One computer, simpler settings** (Settings → Server & updates)
- **Everything runs on the server again.** Other computers that ran jobs for it (workers, from 0.11.0) are gone, with
  their panel, `python -m mister_plis worker` and docs/WORKERS.md. A tool that says what it needs (Blender…) runs here
  when this computer has it. Jobs a worker ran still open and still say where they ran; a `secrets/workers.json` is
  left where it is, unused.
- **New: *How people reach this server*** lists the addresses to give a new person (`http://<ip>:8000`, and on a Mac
  `http://<name>.local:8000`). With an account (Settings → People) they sign in from any computer, phone or tablet on
  the lab's network; nothing is set up on their devices. While the lab has no accounts, the panel says so.
- **Gone: *This server's neighbours*** (`[services]`). The inventory's tidy-up has its own local model's address
  (Settings → Reagents & consumables); an address set there before is taken over once by itself.
- **Gone: *This server's names*.** The server still answers only to its own names — its IP addresses and the names
  the computer and the network give it, which is all people on the lab's network use. A name only a proxy gives it
  goes into `server_names` in config.toml (or `MISTER_PLIS_SERVER_NAMES`); names a lab saved before still work.
- Lab files: `[services]` and `[server] names` are no longer settings; an older lab file with them still loads, with a
  note.

## 0.19.0 — 2026-11-14

- **Circles on a picture** — a new kind of tool input (toolkit 1.3, `inputs.ImageSpots`): the tool shows a picture made
  from the uploaded file and suggests circles on it (e.g. leaf discs found in a cassette); people move, resize, add,
  delete, select and name them — one sample name for several circles (replicates), or several names, one per row,
  column or circle — and save layouts in their browser. The first tool to use it is PAM imaging (Walz) in the lab's
  tools. A tool source that uses it asks for `requires_toolkit = ">=1.3,<2"`.

## 0.18.0 — 2026-11-14

**Security** (docs/SECURITY_AUDIT.md, "Later")
- **Stored files come from an address of their own**: the server also listens on the next port (8001 by default,
  `files_port`) and serves there nothing but results and kept files, through signed links that open one job's folder
  for two hours. A file can't run anything where the app's pages and data are, even if something got past the sandbox.
  **Open port 8001 like 8000** in a firewall; if a browser can't reach it, the pages quietly use port 8000, sandboxed,
  as before. Behind HTTPS it needs a second name (docs/DEPLOY_LINUX.md); `files_origin = "off"` turns it off.
- There, HTML and SVG files are shown (sandboxed, no scripts) instead of only downloaded: a tool's HTML report can be read
  in the browser.
- New: `<instance>/secrets/files-key` (docs/FORMATS.md).

## 0.17.0 — 2026-11-14

**Security** (docs/SECURITY_AUDIT.md, "Later")
- **Every job kept in the history runs in a process of its own**: a tool that crashes, fills the memory or hangs takes
  only its own job with it, a crafted input file reaches only that process, and the process gets none of the server's
  tokens. Cancelling stops it (and kills it if it won't stop). Live calculator runs stay in the server, instant as
  before. `job_isolation = "off"` in config.toml goes back to the old way.
- **Jobs as another user** (Linux service): `job_user` in config.toml runs each job's process as another user of the
  computer, who can't read the server's secrets at all. `python -m mister_plis job-user` prints the steps for the
  machine, and `--check` checks them (docs/DEPLOY_LINUX.md, "Jobs as another user").
- **The pages run only the app's own scripts** (a Content-Security-Policy): a piece of HTML that slips into a page —
  a tool's HTML result, a crafted name — can't run anything. The last inline scripts moved into files.
- **Reviewing a tool source** (Settings → Tools): which packages its tools would install — installing a package can run
  its code — and which lines are never installed; also when an update changes them.
- For tool authors: a kept job's `run` gets everything from its parameters and `ctx`, not from the server's memory
  (docs/ADDING_TOOLS.md, "Where run runs").

## 0.16.0 — 2026-11-13

**Where the code comes from** (docs/SECURITY_AUDIT.md M5, docs/RELEASES.md)
- **`requirements.lock`** pins every package to one version with its checksums. The Docker image, `scripts/setup.sh`
  and a git update that changes it install exactly those files (`pip --require-hashes`): a new or hijacked version on
  PyPI no longer reaches a lab by itself. `./scripts/lock.sh` makes it again after `requirements.txt` changes.
- **Signed release feeds:** `scripts/release.sh` signs the feed with the owner's SSH release key
  (`MISTER_PLIS_SIGNING_KEY`), and a server whose code has that key (`mister_plis/releasekeys.py`) refuses a feed it
  didn't sign. No key is set yet (the owner makes it: docs/RELEASES.md §2), so feeds are still read, marked unsigned.
  The Docker image now has `ssh-keygen` (openssh-client) to check signatures.
- A release carries its `requirements.lock`, with its checksum in the feed.
- docs/RELEASES.md §3: protecting `main` on GitHub (no force pushes or deletions, few people with write access, two-factor
  authentication, read-only tokens for servers).

## 0.15.0 — 2026-11-13

**An account owns its jobs and its names**
- Every account has a permanent id, and every job its person runs (and every feedback they send) stores it beside
  their name. "My jobs" are the account's: a removed account's jobs never become someone else's who later gets the
  same name.
- **Rename an account** (Settings → People → Accounts → Rename): everything under the old name — jobs, feedback, Time
  Machine entries — moves with it; its person stays signed in.
- **Attach a name** to an account: a name its person used before there were accounts ("Ola" for "Aleksandra Nowak").
  What was under it becomes theirs. Merging names on the People list does the same when the kept name is an account's,
  and refuses to merge an account's own name away.
- A new account can't take a name that was merged into someone else's.
- Accounts made by 0.14.0 get their id the first time 0.15.0 reads them (docs/FORMATS.md §18).

## 0.14.0 — 2026-11-13

**Accounts and sign-in** (docs/SECURITY_AUDIT.md, Phase 3)
- **Nothing changes until the lab turns it on:** with no account, the server stays open, as before. On Settings →
  People, an admin makes **the first account — their own, as an admin** — which turns sign-in on. From another
  computer this needs the server's setup code (the server shows it when it starts; `python -m mister_plis
  setup-code`); on the server itself (the Mac app) it doesn't.
- **From then on everyone signs in** (a sign-in page; a session lasts 30 days of use). Admins add the others' accounts
  on Settings → People — each gets a temporary password, shown once, and chooses their own at the first sign-in — and
  can make someone an admin or a member, give a new password, or remove an account (their results stay). The lab
  always keeps at least one admin.
- **Admins** change Settings; **members** do the everyday work (tools, jobs, Time Machine, the inventory). Members don't
  see Server & updates, nor the server's details (paths, tokens, workers), nor tracebacks of failed jobs.
- **Who you are is your account:** the name on your jobs, PDFs, Time Machine entries and inventory changes is your
  account's name, whatever a browser's name setting says. Make the accounts with the names people already used (the
  form offers them), so everyone's results stay theirs.
- Settings → You: change your password; sign out here or everywhere. Settings → People: the **activity log** (sign-ins,
  accounts, every change to the lab's settings).
- Locked out (the only admin forgot their password)? On the server: `python -m mister_plis account reset "<name>"`.
- Too many wrong passwords from one computer or for one name are slowed down, then refused for a quarter of an hour.
- New: `<data>/accounts.json` (password hashes only), `<data>/audit.log`, `<instance>/secrets/sessions.json`
  (docs/FORMATS.md §18). A moved server keeps its accounts; settings snapshots don't hold them.

## 0.13.0 — 2026-11-13

**Security** (docs/SECURITY_AUDIT.md, Phase 2)
- **A new server's setup code.** Until a server is set up, setting it up from another computer needs its setup code,
  so a new server belongs to whoever started it, not whoever opens it first. The server shows the code when it
  starts; `python -m mister_plis setup-code` shows it again. On the server's own computer (`http://localhost:…`, the
  Mac app) no code is needed. Servers already set up see no change.
- **HTTPS** with Caddy in front: `deploy/Caddyfile` and `deploy/docker-compose.https.yml`, and a new section in
  docs/DEPLOY_LINUX.md (also for Windows and, optionally, the Mac). New setting `trusted_proxies` (config.toml): the
  proxies whose word about the browser is believed. Over HTTPS, browsers are told to stay on HTTPS, and the page's
  own cookies are sent only over HTTPS.
- **Several labs on one machine:** docs/DEPLOY_LINUX.md says how to keep them apart (a container, folders, tokens,
  backup share and workers per lab).
- **Workers ask for their token** instead of taking it on the command line, where it stayed in the shell's history.
  Settings shows the command and the token separately. `--token` and `MISTER_PLIS_WORKER_TOKEN` still work.

## 0.12.1 — 2026-11-13

**Fixed**
- Colleagues reach the server by any of its own names with nothing set, as before 0.12.0: besides its IP addresses
  and the names it gives itself (on a Mac, `<local hostname>.local`, what *Copy Address* gives), it now also knows the
  names the network's DNS gives its addresses (e.g. a university's `mac-studio.biol.uni.example`), and notices a new
  name within five minutes when the Mac is renamed. Only a name nobody gave the computer — a proxy's — needs adding
  on Settings → Server & updates → This server's names.

## 0.12.0 — 2026-11-13

**Security** (docs/SECURITY_AUDIT.md, Phase 1)
- The server answers only to **its own names**: its IP addresses, `localhost`, this computer's names, and the names
  on Settings → Server & updates → **This server's names** (`[server] names` in a lab file, `server_names` in
  config.toml). A web page elsewhere can no longer point a name of its own at the server and use it (DNS rebinding).
  **A server opened by another name** (a proxy's, a name set in the network's DNS) shows how to add it: open it by its
  IP address once, then add the name there.
- **Files people keep** (Time Machine, a job's inputs and results) can no longer run anything in the app's pages:
  pictures, PDF, text, audio and video are shown, sandboxed; anything else — HTML and SVG files among them — is
  downloaded instead of shown.
- No other site can show the app's pages inside its own (clickjacking).
- A link that would run something (`javascript:…`) is never made: not from a feedback's page, an inventory link
  field (refused when saved), a tool catalogue's homepage, or a link in a result.
- **Largest upload** (Settings → Jobs & backup; `[jobs] max_upload_mb`): 2048 MB unless the lab sets another.
- The API's reference (`/api/docs`) is off unless config.toml says `api_docs = 1`.
- A tool source that isn't the lab's own installs its packages only once it is switched on (not when its pin moves),
  only ready-made ones (`--only-binary`), and only packages by name: a requirements file with `-e`, a path, an
  address or `--index-url` is refused.
- Tables exported as Excel or CSV (results, backups, the inventory's lists): text that starts with `=` stays text.
- Importing a backup takes only files that are inside that backup.
- New in `lab_settings.json`: `server_names`, `max_upload_mb` (docs/FORMATS.md); older versions ignore them.

## 0.11.0 — 2026-11-12

**Jobs on other computers**
- **Computers that run jobs** (Settings → Server & updates): another computer on the lab's network — the one with
  Blender and a graphics card, say — can run jobs for this server. Add it there, then start MISTER PLIS on it with
  `python -m mister_plis worker --server … --token …` (the page gives the command). It fetches the tools from the
  server, takes the jobs it can run and sends the results back; no folder has to be shared. docs/WORKERS.md.
- A tool that says what it needs (`Tool(needs=…)`, e.g. Blender render's `program:blender`) goes to a worker that has
  it, as does a tool this server can't run itself; everything else runs on the server, and without a worker
  everything runs there, as before. A job says where it ran ("on blender-pc").
- New: `secrets/workers.json` (the workers' tokens, hashed) and the `worker` of a job in `job.json`; older versions
  read such jobs as before (docs/FORMATS.md §17).

## 0.10.0 — 2026-11-12

**New**
- Settings → Tools: a **private** tool source can be added with **a token of its own**, pasted next to its address. The
  token is kept on the server for that one repository only (it is listed on Settings → Server & updates → GitHub
  access) and is used for nothing else; a source that isn't the lab's own still never gets the server's own tokens.
  This replaces 0.9.1's "lab's own" tick box. A failed fetch of a private repository says whether a token is missing
  or can't read it.

## 0.9.1 — 2026-11-12

**Fixed**
- Settings → Tools: a tool source can be added again as **the lab's own** (a new "trusted" tick box). Before, a source
  added there was always fetched without the server's GitHub token, so the lab's own private repository, once removed,
  couldn't be added back ("could not read Username"). A failed fetch of a private repository now says so. (Replaced in
  0.10.0 by a token for the source.)

## 0.9.0 — 2026-11-12 (the beta)

The first numbered version: everything before it is part of the beta.

**For another lab**
- Each lab sets up its server from its own **lab file**, or on the **setup page** a new server opens by itself: its
  name and language, tool sources, modules and their repositories, folders, label printer. Nothing in the code names
  one lab.
- **Its own logo on its labels**: Settings → Exports & printing, or `[label_printer] logo` in the lab file. A new lab
  prints no logo; our logo now comes only from our lab file.
- **GitHub access** on Settings → Server & updates: a token per owner (or repository), not only the Mac's Keychain.
- **This server's neighbours**: the address of a local model (Ollama) once for the whole lab, `[services]` in the lab
  file. Each server has an id of its own, kept when it moves.

**Where it runs**
- **Linux and Windows** besides the Mac: Docker (`Dockerfile`, `deploy/docker-compose.yml`) or a systemd service —
  docs/DEPLOY_LINUX.md, docs/DEPLOY_WINDOWS.md. The instance's own files can live apart from the code
  (`MISTER_PLIS_HOME`). File names are safe on Windows and network shares.
- **Moving a whole server** to another machine: Settings → Server & updates → Move this server.

**Updates**
- Version numbers that mean something, and this changelog. Settings → Server & updates says how this server is
  updated (from GitHub, or with a new Docker image) and, with a release feed set, what is newer.
- **A snapshot of the lab's settings before every update** (the newest five kept), to restore from the same tab.

**Tools**
- A tool source's packages are installed with the instance (`<data>/tool-packages/`), no longer into MISTER PLIS's own
  Python; packages already installed keep working.
- A tool can say what a computer must have to run it (`needs`, toolkit 1.2), recorded with each job.
- **Browse a catalogue** of tool sources other labs published (Settings → Tools; `[tools] catalogue`), and tool sources
  that come with a release, which a lab can switch off. A source's manifest can say what it is, who keeps it and its
  licence; Settings → Tools shows it.

**Safety**
- A change can only come from the server's own pages: another web site open in a lab member's browser can no longer
  restart the server or cancel a job.
- Every action that changes something is marked as the lab's settings or everyday work, ready for a login.
