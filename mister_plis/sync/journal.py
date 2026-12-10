"""The server's change journal: every change a client may want gets the next number, and a
client asks "what changed since 18 342?". Client clocks are never compared.

``<data>/sync/journal.jsonl``: one JSON object a line, ``{"seq", "at", "kind", "id", "account", "user"}``. ``kind``:
``job`` (a job was made or changed: its record), ``tools`` (the tool sources changed), ``lab`` (the lab's settings a
client uses), ``module:<id>`` (a module's data). The newest :data:`KEEP` lines are kept; a client that asks for older
ones is told to start over (``reset``).
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from ..fileio import write_atomic

KEEP = 50_000
COMPACT_AT = 80_000


class Journal:
    def __init__(self, data_path: Path):
        self.file = data_path / "sync" / "journal.jsonl"
        self.lock = threading.Lock()
        self._entries: list[dict] | None = None
        self.floor = 0  # the oldest number still listed, minus one

    def _load(self) -> list[dict]:
        if self._entries is None:
            entries = []
            try:
                for line in self.file.read_text(encoding="utf-8").splitlines():
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(e, dict) and isinstance(e.get("seq"), int):
                        entries.append(e)
            except OSError:
                pass
            self._entries = entries
            self.floor = entries[0]["seq"] - 1 if entries else 0
        return self._entries

    @property
    def seq(self) -> int:
        with self.lock:
            entries = self._load()
            return entries[-1]["seq"] if entries else self.floor

    def add(self, kind: str, item_id: str = "", account: str = "", user: str = "") -> int:
        with self.lock:
            entries = self._load()
            seq = (entries[-1]["seq"] if entries else self.floor) + 1
            e = {"seq": seq, "at": time.time(), "kind": kind, "id": item_id, "account": account, "user": user}
            entries.append(e)
            self.file.parent.mkdir(parents=True, exist_ok=True)
            with self.file.open("a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
            if len(entries) > COMPACT_AT:
                self._compact(entries)
            return seq

    def _compact(self, entries: list[dict]) -> None:
        kept = entries[-KEEP:]
        write_atomic(self.file, "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in kept))
        self._entries = kept
        self.floor = kept[0]["seq"] - 1

    def since(self, seq: int, mine=lambda e: True, limit: int = 500) -> dict:
        """The entries after ``seq`` that ``mine`` keeps, the newest of each (kind, id) only, at most ``limit``;
        ``reset``: ``seq`` is older than the journal remembers (start over); ``seq``: where to ask from next time."""
        with self.lock:
            entries = self._load()
            last = entries[-1]["seq"] if entries else self.floor
            if seq < self.floor or seq > last:  # older than it remembers, or newer (its file went back: a snapshot)
                return {"reset": True, "seq": last, "entries": []}
            newer = [e for e in entries if e["seq"] > seq]
        page, more = newer[:limit], len(newer) > limit
        latest: dict[tuple, dict] = {}
        for e in page:
            if mine(e):
                latest[(e["kind"], e["id"])] = e
        upto = page[-1]["seq"] if page else last
        return {"reset": False, "seq": upto, "more": more, "entries": sorted(latest.values(), key=lambda e: e["seq"])}
