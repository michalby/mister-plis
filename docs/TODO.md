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
- **mister-plis-client: the app's update key.** The self-updater (0.8.0) does nothing until the maintainer makes the
  key (`cargo tauri signer generate -w ~/.tauri/mister-plis-client.key`), puts its public key into
  `src-tauri/tauri.conf.json` → `plugins.updater.pubkey`, and releases with `scripts/update-feed.sh` (docs/BUILDING.md
  there). The first version with the key is installed by hand; Windows' install step is untested on a real Windows PC.
