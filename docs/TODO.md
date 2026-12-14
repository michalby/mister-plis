# Left to do

What is known to be unfinished. Add to it when you leave something undone; take a line out when it is done.

## MISTER PLIS

- **Release keys:** `mister_plis/releasekeys.py` has none yet, so releases and git updates aren't signed. Needs the
  maintainer's key. Even with one, a server updated with git (`updater.sync`, the Mac app's code) trusts whatever is on
  the branch: protecting those needs signed commits or tags from the maintainer and a `git verify-commit` /
  `verify-tag` step before the code is used (with an allowed-signers file shipped in the repository).
- **Simplifications left on purpose (0.46.1):** `ToolSources` and `updater` don't use `gitutil.ManagedClone` (many
  repositories with per-source tokens / the code checkout; no `_explain`, `set_repository` or auto-sync loop of their
  own), and the notebook's and the inventory's `set_repository` stay separate (the inventory refuses while changes
  wait).
- **Setup code on the Mac app:** a request from 127.0.0.1 counts as the server's own computer, so a forwarder someone
  sets up on that Mac (ssh -L, socat) would let a remote person make the first admin without the code. Needs access to
  the Mac first; left as it is.
- **Receipt printer (branch `thermal-printer`, 0.48.0, not merged):** protocols printed on a thermal receipt printer
  over IPP (network, or USB through the serial tunnel), with each reagent's inventory number and place. Tested only
  against a fake IPP printer and a pty, not the real ESP32 printer (separate repository
  `esp32-ipp-thermal-printer`). Merge into `beta` once the maintainer has tried it on the hardware.
- **Clients and a cloud folder** for results (not started; first check what the university allows).
- **Certificate pinning** for a server with Caddy's `tls internal` isn't built: use a certificate the clients trust,
  or plain HTTP on the lab's own network.

## Other repositories

- **mister-plis-client:** signing the Mac and Windows apps (optional; the Mac app is signed ad hoc).
- **mister-plis-client 0.8.2 for Windows:** 0.8.2 (2026-12-10) is released for Macs only: its GitHub release has the
  `.dmg` and the signed Mac update, and `latest.json` lists only `darwin-*`, so Windows apps stay on 0.8.1 and the
  latest release has no `-setup.exe` for new Windows installs (0.8.1's release has one). To do: build
  `MISTER-PLIS_0.8.2_x64-setup.exe` on Windows, attach it to the v0.8.2 release, copy it to the Mac and run
  `./scripts/update-feed.sh windows` there (docs/BUILDING.md).
- **mister-plis-client: watch the first self-update to 0.8.1.** 0.8.1 is released (2026-12-09) for Mac and Windows,
  both builds signed with the release key and listed in `latest.json` (the Windows installer was built on Windows by
  another agent, signed on the Mac). Not yet seen: a 0.8.0 app installing it (*Install and restart*), on a Mac and on
  Windows, and the PDF buttons on Windows (new windows go through WebView2's own popup, `NewWindowResponse::Allow`).
