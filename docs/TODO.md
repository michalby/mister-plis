# Left to do

What is known to be unfinished. Add to it when you leave something undone; take a line out when it is done.

## MISTER PLIS

- **Release keys:** `mister_plis/releasekeys.py` has none yet, so releases and git updates aren't signed. Needs the
  maintainer's key.
- **Clients and a cloud folder** for results (not started; first check what the university allows).
- **Certificate pinning** for a server with Caddy's `tls internal` isn't built: use a certificate the clients trust,
  or plain HTTP on the lab's own network.

## Other repositories

- **mister-plis-client:** signing the Mac and Windows apps (optional; the Mac app is signed ad hoc).
- **mister-plis-client: the first self-updating release.** The release key exists (the maintainer's Mac,
  `~/.tauri/`, backed up in Passwords) and its public half is in the app. Left: build 0.8.0 on both systems, release
  it, run `scripts/update-feed.sh mac|windows` (docs/BUILDING.md there), and install 0.8.0 by hand once everywhere.
  The install step itself is untested (Mac and Windows): try it with 0.8.1.
