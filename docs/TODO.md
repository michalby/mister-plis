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
- **Inventory: a client's edit to a row it added, after a merge renumbered that row** (found 2026-12-10, not fixed):
  when the server numbers a client's new row and the next GitHub merge moves it (GitHub added the same number),
  `client-new-rows-given.json` keeps the old number, so a later edit from that client naming it can land on the other
  row's cells where their base values match (often empty). Fix: `_renumber_notes` should rewrite the given numbers too.
- **Lab file and a long lab name:** a `lab_name` over 60 characters in config.toml makes `LabSetup.current()` and the
  lab file's export fail (`labfile._text(60)`); cut it or leave it out with a warning.
- **Clients and a cloud folder** for results (not started; first check what the university allows).
- **Certificate pinning** for a server with Caddy's `tls internal` isn't built: use a certificate the clients trust,
  or plain HTTP on the lab's own network.

## Other repositories

- **mister-plis-client:** signing the Mac and Windows apps (optional; the Mac app is signed ad hoc).
- **mister-plis-client, for the next release (found 2026-12-10, not fixed: no new app version for them alone):**
  `update.rs` `install_or_set_aside` marks the lab server's commit `unavailable` after *any* failed install (a dropped
  download, pip's index unreachable, a full disk), so the app follows the channel instead of its server until the
  server's commit changes; only a 404 from GitHub should set it aside. And `tray.rs` "server" menu item calls
  `/api/client/status` on the UI thread (up to 30 s frozen when MISTER PLIS is slow); wrap it in `std::thread::spawn`
  like the other items.
- **mister-plis-client: watch the first self-update to 0.8.1.** 0.8.1 is released (2026-12-09) for Mac and Windows,
  both builds signed with the release key and listed in `latest.json` (the Windows installer was built on Windows by
  another agent, signed on the Mac). Not yet seen: a 0.8.0 app installing it (*Install and restart*), on a Mac and on
  Windows, and the PDF buttons on Windows (new windows go through WebView2's own popup, `NewWindowResponse::Allow`).
