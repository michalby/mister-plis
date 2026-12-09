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
  wait). The sync client's `install_packages` still removes the old packages before the switch (not `swap_folder`).
- **Setup code on the Mac app:** a request from 127.0.0.1 counts as the server's own computer, so a forwarder someone
  sets up on that Mac (ssh -L, socat) would let a remote person make the first admin without the code. Needs access to
  the Mac first; left as it is.
- **Clients and a cloud folder** for results (not started; first check what the university allows).
- **Certificate pinning** for a server with Caddy's `tls internal` isn't built: use a certificate the clients trust,
  or plain HTTP on the lab's own network.

## Other repositories

- **mister-plis-client:** signing the Mac and Windows apps (optional; the Mac app is signed ad hoc).
- **mister-plis-client 0.8.1 is committed but not released:** the Mac `.dmg` is built (2026-12-09, in
  `src-tauri/target/universal-apple-darwin/release/bundle/dmg/`); still to do: build the `-setup.exe` on Windows, make
  the GitHub release (`stable` has 0.8.1 since 2026-12-09), run `scripts/update-feed.sh mac` and `… windows` on the Mac (the
  maintainer types the key's password). Its Windows-only code passes `cargo clippy --target x86_64-pc-windows-msvc`
  (checked on the Mac with stand-in C headers) but has never run on Windows: try the PDF buttons there too (new
  windows go through WebView2's own popup, `NewWindowResponse::Allow`).
- **mister-plis-client: try the app's self-update with 0.8.1.** 0.8.0 (2026-12-09) is the first signed release
  (`latest.json` for Mac and Windows, checked against the app's key). Computers on 0.7.0 or older install 0.8.0 by
  hand once. Not yet tested: the install step itself (Mac and Windows), with a real 0.8.1 offered to a 0.8.0 app.
