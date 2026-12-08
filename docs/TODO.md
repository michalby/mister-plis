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
- **mister-plis-client: try the app's self-update with 0.8.1.** 0.8.0 (2026-12-09) is the first signed release
  (`latest.json` for Mac and Windows, checked against the app's key). Computers on 0.7.0 or older install 0.8.0 by
  hand once. Not yet tested: the install step itself (Mac and Windows), with a real 0.8.1 offered to a 0.8.0 app.
