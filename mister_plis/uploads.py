"""Uploaded files: each kept in a folder of its own, ``<data>/uploads/<id>/``, until a job takes it or it expires
(:class:`UploadStore`). Split from mister_plis/jobs.py, which still offers these names."""

from __future__ import annotations

import secrets
import shutil
import time
from pathlib import Path
from typing import Callable

from .errors import ToolError
from .inputs import UploadedFile
from .toolkit import safe_filename


def _valid_id(s: str) -> bool:
    """An id the server made (a job's, an upload's): letters, digits and dashes only, so it is safe as a folder name."""
    return bool(s) and all(c.isalnum() or c == "-" for c in s) and len(s) < 64


ORIGINAL_NAME = ".name"  # in an upload's folder: the file's name as it was uploaded, when the stored name differs


def _shown_name(filename: str) -> str:
    """The name to show for an uploaded file: as it was, letters normalised, without folders or control characters."""
    import unicodedata

    name = unicodedata.normalize("NFC", str(filename or "")).replace("\\", "/").rsplit("/", 1)[-1]
    return "".join(c for c in name if c.isprintable()).strip()[:255] or "upload"


class TooLarge(ToolError):
    """An upload larger than the lab allows (``limit``: bytes)."""

    def __init__(self, limit: int):
        super().__init__(f"The file is larger than the {limit // (1024 * 1024)} MB this lab allows.")
        self.limit = limit


class UploadStore:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        # (upload id) → True if the file was put back (from a job that kept a copy of it); set by JobManager
        self.restore: Callable[[str], bool] | None = None

    def save(self, filename: str, stream, limit: int | None = None) -> UploadedFile:
        """Keep an uploaded file; :class:`TooLarge` (nothing kept) when it has more than ``limit`` bytes."""
        uid = secrets.token_hex(8)
        d = self.root / uid
        d.mkdir(parents=True)
        dest = d / safe_filename(filename or "upload")
        size = 0
        with dest.open("wb") as f:
            while chunk := stream.read(1024 * 1024):
                size += len(chunk)
                if limit is not None and size > limit:
                    break
                f.write(chunk)
        if limit is not None and size > limit:
            shutil.rmtree(d, ignore_errors=True)
            raise TooLarge(limit)
        shown = _shown_name(filename)
        if shown != dest.name:  # the name as uploaded ("pomiar 3+4: 5 µl.csv"), for UploadedFile.display_name
            (d / ORIGINAL_NAME).write_text(shown, encoding="utf-8")
        return UploadedFile(uid, dest.name, dest, dest.stat().st_size, shown)

    def get(self, uid: str) -> UploadedFile:
        if not _valid_id(uid):
            raise ToolError("invalid upload id")
        d = self.root / uid

        def files():  # (a name starting with "." is ours: the name as uploaded, a file being put back)
            return [p for p in d.iterdir() if p.is_file() and not p.name.startswith(".")] if d.is_dir() else []

        found = files()
        if not found and self.restore and self.restore(uid):  # expired, but a job kept a copy (re-running it)
            found = files()
        if not found:
            raise ToolError("uploaded file has expired — please upload it again")
        p = found[0]
        try:
            shown = (d / ORIGINAL_NAME).read_text(encoding="utf-8").strip()[:300]
        except OSError:
            shown = ""
        return UploadedFile(uid, p.name, p, p.stat().st_size, shown)

    def cleanup(self, max_age_s: float) -> None:
        cutoff = time.time() - max_age_s
        for d in self.root.iterdir():
            if d.is_dir() and d.stat().st_mtime < cutoff:
                shutil.rmtree(d, ignore_errors=True)
