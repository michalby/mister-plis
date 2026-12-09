"""The lab notebook on the clients that run MISTER PLIS on their own (mister_plis/modules.py, SyncSpec): read-only there too. The server sends the folders it shows (its sparse copy of the vault,
without git) at its commit; a client keeps them and indexes them as the server does."""

from __future__ import annotations

import json

from mister_plis.modules import SyncSpec


def revision(nb) -> str:
    if not nb.enabled or not nb.cloned():
        return ""
    commit = nb._commit() or {}
    return f"{commit.get('commit', '')}:{','.join(nb.folders())}"


def shown_files(nb) -> list[str]:
    """What a client may have: the notes of the folders the lab shows, and the pictures and files they use — never
    another folder of the vault, whatever the server's own copy holds."""
    idx = nb.index
    files = {n.path for n in idx.notes.values()} | set(idx.attachments)
    return sorted(f for f in files if (nb.vault / f).is_file())


def snapshot(nb):
    from mister_plis.sync.server import tar_file

    rev = revision(nb)
    if not rev:
        return None
    mark = json.dumps({"commit": nb._commit(), "folders": nb.folders()}, ensure_ascii=False).encode("utf-8")
    # written to a temporary file (a vault with many pictures is never held in memory); the server sends and removes it
    return rev, tar_file(nb.vault, skip=(), extra={nb.COPY_MARK: mark}, files=shown_files(nb))


def apply_snapshot(nb, rev: str, data) -> None:
    from mister_plis.sync.server import untar_into

    untar_into(data, nb.vault)
    try:
        mark = json.loads((nb.vault / nb.COPY_MARK).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        mark = {}
    if isinstance(mark.get("folders"), list):
        nb._save_settings(folders=[str(f) for f in mark["folders"]])
    nb.index = nb.build_index()


SYNC = SyncSpec(on_client="copy", revision=revision, snapshot=snapshot, apply_snapshot=apply_snapshot)
