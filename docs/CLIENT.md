# The client app's contract (`SHELL_API = 1`)

*The MISTER PLIS app for Macs and Windows computers lives in its own repository,
[michalby/mister-plis-client](https://github.com/michalby/mister-plis-client): a shell (Tauri 2) that holds Python,
downloads this repository's code (the `stable` or `beta` branch) and runs it on the client. Everything MISTER PLIS does
there — the tools, the sync with the lab's server, the pages — is this repository's (`role = "client"`,
mister_plis/sync/client.py). This page is what the two sides promise each other. Change both
together, and raise `SHELL_API` (in the client's `src-tauri/src/server.rs`) when an older MISTER PLIS couldn't follow.*

## Starting

```
<versions/<commit>/venv>/python -m mister_plis --host 127.0.0.1 --port <a free port>
    current directory:          versions/<commit>/code
    MISTER_PLIS_HOME            the instance folder (config.toml with role = "client", data/, secrets/, logs/)
    MISTER_PLIS_ROLE=client
    MISTER_PLIS_LAUNCH_SECRET   a new random secret each start
    MISTER_PLIS_COMMIT          the commit it runs (there is no git on a client: mister_plis/updater.head_info)
    MISTER_PLIS_COMMIT_DATE     that commit's date, from GitHub (shown in the version footer)
    MISTER_PLIS_SHELL_API=1
    MISTER_PLIS_SHELL_PID       the app's own process id: MISTER PLIS stops when the app is gone (from 0.27.0)
```

The code is GitHub's archive of the commit; its packages are installed from `requirements.lock` with
`--require-hashes`. In the client role MISTER PLIS listens on 127.0.0.1 only, serves no files port, fetches no tool
sources (they come from the lab's server), never runs git (mister_plis/gitutil.run), and needs no lab setup.

## Talking to it

| What | How |
|---|---|
| Ready | `GET /api/version` answers 200 (the only address that needs no secret); `shell_api`: the contracts this MISTER PLIS speaks (`[1]`), and `shell_problem` when `MISTER_PLIS_SHELL_API` isn't one of them (also written to its log) |
| The window | opens `http://127.0.0.1:<port>/?launch=<secret>`: MISTER PLIS sets the secret as a cookie (`mp_launch`, HttpOnly, SameSite=Lax) and redirects to `/`; every later request carries it |
| The app itself | sends the secret as the header `X-MP-Launch` |
| Status (its icon) | `GET /api/client/status` → `{"role": "client", "paired", "server", "lab_name", "person", "device", "last_sync", "last_ok", "last_error", "offline", "offline_why", "online", "busy", "to_send", "waiting", "labels", "queued", "keep_jobs", "keep_gb", "server_version", "server_commit"}` (the version and commit the lab's server runs, as of the last sync; empty until paired; `labels`: label prints waiting, `queued`: everything waiting for the server, from 0.31.0; `offline`: the last sync couldn't reach the server, `offline_why` its reason, from 0.32.2; from 0.37.0: `conflicts` — changes the server didn't take and label prints it refused, waiting for the person; `held` — `{from, labels, changes}` when the client was paired with another lab's server and what it made for the first one waits, unsent; `update_needed` — `"app"` or `"server"` when the two sync in other ways (the server's version and commit are known all the same); `lab` — the lab's profile `{lab_name, language, modules_on}`). The tray says "everything synced" only when `queued`, `conflicts` and `offline` are all nothing |
| Notifications | `GET /api/client/notifications` → `{"items": [{"id", "kind", "at", "title", "body", "level", "link"}]}` (from 0.42.0): what the app hasn't shown yet, from the last hour, as the person chose on Settings → You, each given once and in the lab's language; the app shows them as the computer's own notifications (macOS, Windows, Linux). An older MISTER PLIS answers 404: the app then counts `waiting` going down, as before |
| Sync now | `POST /api/client/sync` |
| Stop | `POST /api/client/quit` `{"force": false}` → 409 while a job runs (the app asks the person), else MISTER PLIS stops within a second; the app kills it after 10 s |

A request without the secret (another program, another user of the computer) gets 403.

## Signing in first

From its first start until it is paired, a client is only its `/sync` page, without the sidebar: the lab server's
address, the person's name and password (from 0.35.0, always asked). Every other page is redirected there, and every
other request is refused (409, `"pair": true`) except `/api/version` and `/api/client/status|discover|pair|quit`
(`BEFORE_PAIRING` in mister_plis/web/middleware.py); after the first pairing the window goes to `/`. After *Stop syncing* the
person's jobs on the computer stay readable (the home page, Jobs & results, a job's page and files), but nothing new runs
until it is paired again. A server not set up yet refuses pairing
(409), and its `hello` says `"set_up": false`; a lab server without its first account refuses it too (403,
`"first_account": true`). Once the lab has accounts, a device paired without one is refused (401); a client
refused with 401 forgets its token (keeping the server's address) and is back at the sign-in.

## Finding the server

The server announces `_mister-plis._tcp` on its local network (mDNS), with `id` (its instance id) and `v` (its
version) in the TXT record (mister_plis/discovery.py; `announce` in config.toml). On a client, `GET /api/client/discover`
→ `{"servers": [{"address", "lab_name", "id", "version", "host"}]}`: only servers that answer `/api/sync/v1/hello` with the
instance id they announced. The *Lab server* page shows them; pairing still needs the person's account. A server on the same computer (`http://127.0.0.1:8000`,
not announced when it listens on 127.0.0.1 only) is asked directly (`discovery.LOCAL_PORTS`).

## Which version runs

While the client is paired, the app installs and runs **the commit the lab's server runs** (`server_commit`, remembered
in `shell.json`), so a client is never older or newer than its server: update the server, and each client follows at its
next sync (the app asks before restarting MISTER PLIS). Before pairing, or when that commit can't be downloaded from
GitHub (a server running unpushed code), it follows the channel chosen in the app (Stable or Beta: the branch of the
same name). While it follows its server, the app's Stable / Beta choice is greyed out. A version whose `shell_api`
doesn't include the app's `SHELL_API` is treated like one that doesn't start: the app goes back to the one before and
offers a newer app (from app 0.8.0, which updates itself from the client repository's signed releases) or, when there
is none yet, asks for a newer installer.

## What a client has, and what it hasn't

In the client role (`mister_plis/role.py`) the routes that change the lab's settings, its accounts and sign-in (`/login`),
its setup (`/setup`), moving a server, the sync API and the devices list don't exist (404), and a module's
`settings_access` routes answer 404 too. The lab's profile — its name, its language (the default for a browser that
hasn't chosen one) and the modules it has on (only those are loaded) — comes with the server's `hello` and each sync,
and is kept in the client's sync state. Feedback written on a client goes onto the lab's server's Feedback list (at once, or with the next sync; until
then it is in the *Lab server* page's queue); the list itself is the server's. Labels and
modules' changes made while paired with one lab's server are held, not sent, after pairing with another: the *Lab
server* page asks whether to send them there or remove them.

## On its own (`role = "standalone"`, from 0.44.0)

The app can also run MISTER PLIS **without a lab server**: it asks at its first start (with a lab's server, or on its
own), keeps that choice in `shell.json` (`"mode": "connected"|"standalone"`; none = connected) and can switch from its
icon's menu. On its own it starts MISTER PLIS the same way, with `MISTER_PLIS_ROLE=standalone`, in a folder of its own,
`instance-standalone/` (`config.toml` with `role = "standalone"`), so each way keeps its own data. It always follows its
channel's branch. A MISTER PLIS that can run on its own lists `"standalone"` in `/api/version`'s `roles` (and says its
`role`); an older one is stopped and the person is told.

What MISTER PLIS does then (mister_plis/role.py: `own_computer`, `tool_downloads`):

- no accounts, no pairing, no lab setup, no git; only the app's window (the launch secret, as on a client); the
  person's name is the one on Settings → You;
- Settings has You, Exports & printing (with the label printer, printed to directly), **Tools & GitHub** (the tool
  sources downloaded from GitHub — the basic tools at their pin, the lab's own added by address and updated by hand —
  and the GitHub tokens) and the tabs of the modules that run there (`Module.standalone`);
- the inventory syncs with the lab's GitHub repository through GitHub's API (modules/inventory/standalone.py): the
  client's copy and queue, with GitHub standing in for the server — each change one commit on GitHub, a cell changed
  there meanwhile kept for the person (keep mine / GitHub's);
- `GET /api/client/status` → `{"role": "standalone", "set_up", "last_sync", "last_error", "offline", "offline_why",
  "queued", "conflicts", …}` (the modules that sync with GitHub, together; the client's other keys empty);
  `POST /api/client/sync` syncs them (409 while none is set up); `/api/client/notifications` and `/api/client/quit` as
  on a client.

## What the app never does

- touch `instance/` beyond writing `config.toml` once: everything the person made is there;
- run git or Docker, or need Python installed on the computer.
