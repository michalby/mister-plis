"""Files: writing one so that a reader (or a power cut) never finds it half written: into a temporary file beside it, then
renamed over it.

The temporary name is unique, so two threads writing the same file never write into each other's. ``sync`` (the
default) also flushes the file and its folder to the disk before and after the switch: a settings file is then either
the old one or the new one after a power cut, never an empty one. A file written very often whose loss costs little
(a job's record while it runs) may pass ``sync=False``.

A folder is switched the same way (:func:`swap_folder`): written whole into a ``.partial`` folder beside it, then
renamed into place, the one it replaces set aside first.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
from pathlib import Path


def _sync_folder(folder: Path) -> None:
    if os.name == "nt":  # Windows can't open a folder to flush it (and its renames are written through)
        return
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def write_atomic(path: Path, data: str | bytes, *, private: bool = False, sync: bool = True) -> None:
    """Write ``data`` (text is written as UTF-8, with \\n line ends) to ``path`` in one step. ``private``: readable by
    the server's user only (0600)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    raw = data.encode("utf-8") if isinstance(data, str) else data
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600 if private else 0o666)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            if sync:
                f.flush()
                os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    if private:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    if sync:
        _sync_folder(path.parent)


def write_json_atomic(path: Path, data, *, indent: int | None = 1, private: bool = False, sync: bool = True,
                      default=None) -> None:
    """:func:`write_atomic` of ``data`` as JSON (UTF-8, not escaped)."""
    write_atomic(path, json.dumps(data, indent=indent, ensure_ascii=False, default=default), private=private, sync=sync)


def sha256_of(path: Path) -> str:
    """A file's SHA-256 (hex), read in pieces."""
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def swap_folder(part: Path, dest: Path, old: Path | None = None, *, keep_old: bool = False) -> None:
    """Put the finished folder ``part`` at ``dest``. When ``dest`` exists it is first renamed ``old`` (whatever was at
    ``old`` is removed); that copy is removed once the new one is in place, or kept with ``keep_old``. Without ``old``,
    ``dest`` must not exist (the rename fails otherwise). A switch cut short leaves the previous copy at ``old``."""
    part, dest = Path(part), Path(dest)
    if old is not None and dest.exists():
        old = Path(old)
        shutil.rmtree(old, ignore_errors=True)
        os.replace(dest, old)
    os.replace(part, dest)
    if old is not None and not keep_old:
        shutil.rmtree(old, ignore_errors=True)
