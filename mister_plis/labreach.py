"""Whether this server can reach the repositories a lab names (the setup page's check). mister_plis/labsetup.py still
offers these names."""

from __future__ import annotations

import re

from .config import ROOT

def reach(url: str, token: bool = True, timeout: float = 30) -> dict:
    """Whether a repository can be read from here: {"status": "public" | "token" | "folder" | "unreachable", "note"}.
    ``token``: also try with the server's GitHub token (never for a tool source that isn't trusted)."""
    from . import gitutil

    address = gitutil.address(url)
    folder = gitutil.local_folder(address)
    if folder is not None:
        ok = (folder / ".git").exists() or (folder / "HEAD").is_file()
        return {"status": "folder" if ok else "unreachable",
                "note": "" if ok else f"{folder} isn't a git repository on this computer"}
    plain = ("-c", "credential.helper=", "-c", "core.askPass=")
    code, out = gitutil.run("ls-remote", "--heads", address, cwd=ROOT, timeout=timeout, options=plain)
    if code == 0:
        return {"status": "public", "note": ""}
    if token:
        code, out = gitutil.run("ls-remote", "--heads", address, cwd=ROOT, timeout=timeout, credentials=True)
        if code == 0:
            return {"status": "token", "note": ""}
    last = [line for line in str(out).splitlines() if line.strip()][-1:] or [""]
    if not token:
        return {"status": "unreachable", "note": "it isn't public, or doesn't exist: " + last[0].strip()}
    owner = _owner(address)
    add = (f"add a token for {owner} on Settings → Server & updates → GitHub access" if owner
           else "add a token on Settings → Server & updates → GitHub access")
    return {"status": "unreachable",
            "note": f"no token of this server reaches it ({add}), or it doesn't exist: " + last[0].strip()}


def _owner(address: str) -> str:
    """The owner in a repository's address: https://github.com/smith-lab/x.git or git@github.com:smith-lab/x → smith-lab."""
    m = re.match(r"^(?:https?://(?:[^@/]+@)?[^/]+/|ssh://(?:[^@/]+@)?[^/]+/|[^@\s]+@[^:]+:)([^/]+)/", address.strip())
    return m.group(1) if m else ""


def repositories(lab: dict, forms: list[dict]) -> list[dict]:
    """The repositories a lab names: its tool sources, and the module questions of the kind "repository"."""
    out = [{"what": f"Tool source “{s['name']}”", "url": s["url"], "token": s["trusted"]} for s in lab.get("tool_sources", [])]
    kinds = {(f["id"], q["key"]): q for f in forms for q in f["fields"]}
    for mid, table in lab.get("module", {}).items():
        for k, v in table.items():
            q = kinds.get((mid, k))
            if q and q["kind"] == "repository" and isinstance(v, str) and v.strip():
                out.append({"what": f"{next((f['name'] for f in forms if f['id'] == mid), mid)}: {q['label']}", "url": v.strip(),
                            "token": True})
    return out


def check_access(lab: dict, forms: list[dict]) -> list[dict]:
    """:func:`reach` for every repository the lab names, a few at a time."""
    from concurrent.futures import ThreadPoolExecutor

    repos = repositories(lab, forms)
    with ThreadPoolExecutor(max_workers=4) as pool:
        found = list(pool.map(lambda r: reach(r["url"], r["token"]), repos))
    return [{**r, **f} for r, f in zip(repos, found)]
