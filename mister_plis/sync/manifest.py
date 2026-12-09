"""What a job's folder holds, file by file (size and SHA-256), so that a copy can be checked before it is used."""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from ..fileio import sha256_of as sha256

FORMAT = "mister-plis-sync-manifest"
VERSION = 1
# Never sent: the record (sent as JSON, each side keeps its own), a v0 record beside it, the tool's scratch folder
SKIP_TOP = {"job.json", "meta.json", "tmp"}
PARTS = ("out", "inputs", "tables")  # the folders a job's files may be in




def build(folder: Path, job_id: str) -> dict:
    files = []
    for p in sorted(folder.rglob("*")) if folder.is_dir() else []:
        if not p.is_file():
            continue
        rel = p.relative_to(folder).as_posix()
        if rel.split("/", 1)[0] in SKIP_TOP or p.name.endswith((".tmp", ".partial")):
            continue
        files.append({"path": rel, "size": p.stat().st_size, "sha256": sha256(p)})
    return {"format": FORMAT, "format_version": VERSION, "job_id": job_id, "files": files}


def safe_path(rel: str) -> str | None:
    """A file's path inside a job's folder, if it is one a job may have (``out/…``, ``inputs/…``, ``tables/…``)."""
    rel = str(rel or "").replace("\\", "/")
    p = PurePosixPath(rel)
    if not rel or p.is_absolute() or any(part in ("", ".", "..") for part in p.parts) or len(p.parts) < 2:
        return None
    if p.parts[0] not in PARTS or ":" in rel or len(rel) > 400:
        return None
    return p.as_posix()


def check(folder: Path, files: list[dict]) -> str:
    """"" if every file of ``files`` is in ``folder`` as listed, else what isn't."""
    for e in files:
        p = folder / str(e.get("path") or "")
        try:
            if p.stat().st_size != e.get("size"):
                return f"{e.get('path')}: wrong size"
        except OSError:
            return f"{e.get('path')}: missing"
        if sha256(p) != e.get("sha256"):
            return f"{e.get('path')}: wrong contents"
    return ""
