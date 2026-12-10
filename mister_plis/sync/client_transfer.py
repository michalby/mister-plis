"""The sync client's file transfer (mister_plis/sync/client.py): a file sent in pieces that resume after a broken
connection, a file and an archive taken in from the server. Also the errors every part of the client raises."""

from __future__ import annotations

import secrets
from pathlib import Path
from urllib.parse import quote

from ..errors import ToolError

PREFIX = "/api/sync/v1"
CHUNK = 8 * 1024 * 1024  # the size of each piece of an upload


class Offline(Exception):
    """The lab's server can't be reached (no network, not the lab's network, the server is off)."""


class Refused(ToolError):
    """The server refused this computer's token (401): removed, or its person must sign in again."""


def _close(c) -> None:
    close = getattr(c, "close", None)
    if close and c.__class__.__name__ != "TestClient":
        close()


class Transfer:
    """Part of :class:`~mister_plis.sync.client.SyncClient`."""

    # ---- files, in pieces ----
    def upload_file(self, c, key: str, path: Path, size: int, sha: str) -> str:
        """Send one file in pieces, resuming an upload begun before; returns the upload's id on the server."""
        st = self.state()
        known = st["uploads"].get(key)
        info = None
        if known and known.get("sha256") == sha:
            try:
                info = self._call(c, "GET", f"/uploads/{known['id']}")
            except ToolError:
                info = None
        if info is None:
            info = self._call(c, "POST", "/uploads", json={"name": path.name, "size": size, "sha256": sha})
            with self.state_lock:
                st = self.state()
                st["uploads"][key] = {"id": info["id"], "sha256": sha}
                self.save(st)
        offset = info["offset"]
        with path.open("rb") as fh:
            while not info.get("done"):
                fh.seek(offset)
                piece = fh.read(CHUNK)
                try:
                    r = c.request("PUT", f"{PREFIX}/uploads/{info['id']}", params={"offset": offset}, content=piece)
                except Exception as e:
                    raise Offline(str(e)) from e
                if r.status_code == 409:  # the server has a different amount: carry on from there
                    info = r.json()
                    offset = info["offset"]
                    continue
                info = self._answer(r)
                offset = info["offset"]
                if not piece and not info.get("done"):
                    raise ToolError(f"{path.name} changed while it was being sent; it is sent again at the next sync.")
        return info["id"]

    def _download(self, c, job_id: str, rel: str, dest: Path, size: int) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        have = dest.stat().st_size if dest.exists() else 0
        if have == size:
            return
        if have > size:
            dest.unlink()
            have = 0
        headers = {"Range": f"bytes={have}-"} if have else {}
        try:
            with c.stream("GET", f"{PREFIX}/jobs/{job_id}/files/{quote(rel)}", headers=headers) as r:
                if r.status_code >= 400:
                    r.read()
                    self._answer(r)
                mode = "ab" if r.status_code == 206 else "wb"
                with dest.open(mode) as f:
                    for chunk in r.iter_bytes():
                        f.write(chunk)
        except ToolError:
            raise
        except Exception as e:
            raise Offline(str(e)) from e

    def _archive(self, c, path: str, **kw):
        """GET an archive (a tool source, a module's data) into a temporary file beside the client's data, streamed
        (never held in memory). → (the file, the response's headers), or (None, headers) when the server answered
        with JSON instead (nothing new). The caller removes the file."""
        self.dir.mkdir(parents=True, exist_ok=True)
        dest = self.dir / f".download-{secrets.token_hex(6)}.tar.gz"
        try:
            with c.stream("GET", PREFIX + path, **kw) as r:
                if r.status_code >= 400:
                    r.read()
                    self._answer(r)
                if r.headers.get("content-type", "").startswith("application/json"):
                    r.read()
                    return None, r.headers
                with dest.open("wb") as f:
                    for chunk in r.iter_bytes():
                        f.write(chunk)
                return dest, r.headers
        except ToolError:
            dest.unlink(missing_ok=True)
            raise
        except Exception as e:
            dest.unlink(missing_ok=True)
            raise Offline(str(e)) from e
