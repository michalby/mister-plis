# Left to do

What is known to be unfinished. Add to it when you leave something undone; take a line out when it is done.

## MISTER PLIS

- **Release keys:** `mister_plis/releasekeys.py` has none yet, so releases and git updates aren't signed. Needs the
  maintainer's key. Even with one, a server updated with git (`updater.sync`, the Mac app's code) trusts whatever is on
  the branch: protecting those needs signed commits or tags from the maintainer and a `git verify-commit` /
  `verify-tag` step before the code is used (with an allowed-signers file shipped in the repository).
- **Simplifications not done yet:** one "managed clone" class in `gitutil` for the four git users (`ToolSources`,
  `Notebook`, `Inventory`, `updater`: each has its own `git` wrapper, `_explain`, fetch with set-url,
  `set_repository`, auto-sync loop); one "write `.partial`, rename, keep `.old`" swap helper (toolsources ×3,
  `sync.server.untar_into`, `sync.client.fetch_job`, notebook `_clone`); splitting `jobs.py` (UploadStore,
  render_outputs), `labsetup.py` (parse / state / apply / reach) and `sync/client.py` (transfer, jobs, tools, the
  three outboxes).
- **Setup code on the Mac app:** a request from 127.0.0.1 counts as the server's own computer, so a forwarder someone
  sets up on that Mac (ssh -L, socat) would let a remote person make the first admin without the code. Needs access to
  the Mac first; left as it is.
- **Clients and a cloud folder** for results (not started; first check what the university allows).
- **Certificate pinning** for a server with Caddy's `tls internal` isn't built: use a certificate the clients trust,
  or plain HTTP on the lab's own network.

## Other repositories

- **mister-plis-client:** signing the Mac and Windows apps (optional; the Mac app is signed ad hoc).
- **mister-plis-client 0.8.1 is committed but not released:** build it (`.dmg`, `-setup.exe`), make the GitHub
  release, run `scripts/update-feed.sh mac` and `… windows` on the Mac (the maintainer types the key's password). Its
  Windows-only code (`#[cfg(windows)]`) wasn't compiled on the Mac: build it on Windows before releasing.
- **mister-plis-client: try the app's self-update with 0.8.1.** 0.8.0 (2026-12-09) is the first signed release
  (`latest.json` for Mac and Windows, checked against the app's key). Computers on 0.7.0 or older install 0.8.0 by
  hand once. Not yet tested: the install step itself (Mac and Windows), with a real 0.8.1 offered to a 0.8.0 app.
