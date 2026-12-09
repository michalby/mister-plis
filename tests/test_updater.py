"""Running another branch: the choice is remembered, bad names and local edits are refused."""

import json

from mister_plis import updater


def test_bad_branch_names_are_refused():
    for name in ("", "-x", "a..b", "a b", "x;rm"):
        assert updater.switch(name)["ok"] is False, name


def test_local_edits_block_a_switch(monkeypatch):
    calls = []

    def fake_git(*args, timeout=60):
        calls.append(args)
        return (0, " M mister_plis/app.py") if args[0] == "status" else (0, "")

    monkeypatch.setattr(updater, "git", fake_git)
    r = updater.switch("time-machine")
    assert r["ok"] is False and "changed on this machine" in r["steps"][0]["name"]
    assert not any(a[0] in ("checkout", "fetch") for a in calls)
    # while another update runs (the nightly one, say), a second one is refused, not run alongside it
    import threading

    held, release = threading.Event(), threading.Event()

    def holder():
        with updater._CHANGING:
            held.set()
            release.wait(5)

    threading.Thread(target=holder).start()
    held.wait(5)
    calls.clear()
    r = updater.sync()
    release.set()
    assert r["ok"] is False and r["steps"][0]["name"] == updater.BUSY_STEP and not calls


def test_chosen_branch_is_followed(monkeypatch, tmp_path):
    monkeypatch.setattr(updater, "_choice_file", lambda: tmp_path / "git_branch.json")
    monkeypatch.setattr(updater.settings, "git_branch", "")
    # not the lab's channel: another test file in this worker may have left it set, and this checkout is on its branch
    monkeypatch.setattr(updater, "channel_branch", lambda: "")
    assert updater.chosen_branch() == "" and updater.upstream() != "origin/test"
    (tmp_path / "git_branch.json").write_text(json.dumps({"branch": "test"}), encoding="utf-8")
    assert updater.chosen_branch() == "test" and updater.upstream() == "origin/test"


def test_branch_list(client):
    d = client.get("/api/system/branches").json()
    assert {"current", "branches", "fetch_ok"} <= set(d)


def test_a_development_server_tells_clients_the_checkout_commit_now(monkeypatch):
    """Under --reload the code follows the checkout, and a commit changes no file to reload on: clients are told the
    commit now (sync hello), not the one at start; a server otherwise tells the commit it started with."""
    from mister_plis import updater

    monkeypatch.setattr(updater, "RUNNING", {**updater.RUNNING, "commit": "a" * 40})
    monkeypatch.setattr(updater, "head_info", lambda ref="HEAD": {"commit": "b" * 40})
    monkeypatch.delenv("MISTER_PLIS_DEV_RELOAD", raising=False)
    assert updater.running_commit() == "a" * 40
    monkeypatch.setenv("MISTER_PLIS_DEV_RELOAD", "1")
    assert updater.running_commit() == "b" * 40


# ---- an update that can't be used is undone; a start that crashes falls back ------------------------------------

def _repo(tmp_path, monkeypatch):
    """A code checkout (cloned from an "origin" on disk) that the updater works in, and its two commits."""
    import subprocess

    def g(cwd, *a):
        return subprocess.run(["git", "-c", "commit.gpgsign=false", "-c", "user.email=t@example.com", "-c", "user.name=t",
                               *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

    origin = tmp_path / "origin"
    origin.mkdir()
    g(origin, "init", "-q", "-b", "main")
    (origin / "requirements.txt").write_text("a\n")
    (origin / "app.py").write_text("v1\n")
    g(origin, "add", "-A")
    g(origin, "commit", "-qm", "v1")
    old = g(origin, "rev-parse", "HEAD")
    code = tmp_path / "code"
    g(tmp_path, "clone", "-q", str(origin), str(code))
    (origin / "requirements.txt").write_text("b\n")
    (origin / "app.py").write_text("v2\n")
    g(origin, "commit", "-qam", "v2")
    new = g(origin, "rev-parse", "HEAD")
    monkeypatch.setattr(updater, "ROOT", code)
    monkeypatch.setattr(updater, "_update_file", lambda: tmp_path / "last_update.json")
    monkeypatch.setattr(updater, "_good_file", lambda: tmp_path / "last_good_commit.json")
    monkeypatch.setattr(updater, "chosen_branch", lambda: "main")
    monkeypatch.setattr(updater, "RUNNING", {"commit": old})
    return code, old, new, g


def test_a_failed_install_or_new_code_that_doesnt_start_is_undone(tmp_path, monkeypatch):
    code, old, new, _ = _repo(tmp_path, monkeypatch)
    monkeypatch.setattr(updater, "_pip_install", lambda how: (1, "no such package"))
    r = updater.sync()
    assert r["ok"] is False and r["undone"] and updater.head_info()["commit"] == old
    assert (code / "app.py").read_text() == "v1\n" and not updater.last_update()

    monkeypatch.setattr(updater, "_pip_install", lambda how: (0, ""))
    monkeypatch.setattr(updater, "_imports_ok", lambda: (False, "SyntaxError"))
    r = updater.sync()
    assert r["ok"] is False and updater.head_info()["commit"] == old
    assert any(s["name"] == "the new code starts" and not s["ok"] for s in r["steps"])

    (code / "app.py").write_text("edited here\n")  # a manual sync never runs over local edits (an undo would lose them)
    r = updater.sync()
    assert r["ok"] is False and "changed on this machine" in r["steps"][0]["name"]
    assert (code / "app.py").read_text() == "edited here\n" and updater.head_info()["commit"] == old
    (code / "app.py").write_text("v1\n")

    monkeypatch.setattr(updater, "_imports_ok", lambda: (True, ""))
    r = updater.sync()
    assert r["ok"] and r["restart"] and updater.head_info()["commit"] == new
    assert updater.last_update()["from"] == old and updater.last_update()["to"] == new

    r = updater.go_back()  # back to the commit before the update
    assert r["ok"] and updater.head_info()["commit"] == old and (code / "app.py").read_text() == "v1\n"


def test_a_start_that_crashes_goes_back_to_the_last_good_code(tmp_path, monkeypatch):
    code, old, new, g = _repo(tmp_path, monkeypatch)
    monkeypatch.setattr(updater, "_pip_install", lambda how: (0, ""))
    monkeypatch.setattr(updater, "_imports_ok", lambda: (True, ""))
    assert updater.fall_back() == ""  # no good code known: nothing to go back to
    updater.mark_good(old)
    assert updater.sync()["ok"] and updater.head_info()["commit"] == new

    (code / "app.py").write_text("edited here\n")  # local edits are never thrown away
    assert updater.fall_back() == "" and updater.head_info()["commit"] == new
    (code / "app.py").write_text("v2\n")
    assert old[:12] in updater.fall_back()
    assert updater.head_info()["commit"] == old and (code / "app.py").read_text() == "v1\n"
    assert updater.fall_back() == ""  # the code is the good one now: nothing more

    (code / "app.py").write_text("mine\n")  # a commit made here (a developer's), never pushed: never reset
    g(code, "commit", "-qam", "mine")
    assert updater.fall_back() == "" and (code / "app.py").read_text() == "mine\n"


def test_a_checkout_follows_the_labs_channel_forward_never_back(tmp_path, monkeypatch):
    """A new Mac app clones stable; a lab on the beta channel moves to beta at its next update (without pinning it as
    a branch of its own), and back to stable only once stable has caught up — never to older code."""
    import subprocess

    from mister_plis import updates

    def g(cwd, *a):
        return subprocess.run(["git", "-c", "commit.gpgsign=false", "-c", "user.email=t@example.com", "-c", "user.name=t",
                               *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

    origin = tmp_path / "origin"
    origin.mkdir()
    g(origin, "init", "-q", "-b", "stable")
    (origin / "app.py").write_text("v1\n")
    g(origin, "add", "-A")
    g(origin, "commit", "-qm", "v1")
    g(origin, "checkout", "-qb", "beta")
    (origin / "app.py").write_text("v2\n")
    g(origin, "commit", "-qam", "v2")
    g(origin, "checkout", "-q", "stable")
    code = tmp_path / "code"
    g(tmp_path, "clone", "-q", str(origin), str(code))  # on stable, as the Mac app's first clone
    monkeypatch.setattr(updater, "ROOT", code)
    monkeypatch.setattr(updater, "_choice_file", lambda: tmp_path / "git_branch.json")
    monkeypatch.setattr(updater, "_update_file", lambda: tmp_path / "last_update.json")
    monkeypatch.setattr(updater.settings, "git_branch", "")
    monkeypatch.setattr(updater, "_imports_ok", lambda: (True, ""))
    channel = {"now": ""}
    monkeypatch.setattr(updates, "chosen_channel", lambda: channel["now"])

    assert updater.chosen_branch() == ""  # no channel chosen: the checkout's own branch, as before
    channel["now"] = "beta"
    assert updater.status()["upstream"] == "origin/beta" and updater.status()["behind"] == 1
    r = updater.sync()
    assert r["ok"] and g(code, "rev-parse", "--abbrev-ref", "HEAD") == "beta" and (code / "app.py").read_text() == "v2\n"
    assert not (tmp_path / "git_branch.json").exists()

    channel["now"] = "stable"  # stable is older: stay on beta and keep following it
    assert updater.chosen_branch() == "" and updater.sync()["ok"]
    assert g(code, "rev-parse", "--abbrev-ref", "HEAD") == "beta"
    g(origin, "merge", "-q", "--ff-only", "beta")  # beta moved to stable
    g(code, "fetch", "-q", "origin")
    assert updater.sync()["ok"] and g(code, "rev-parse", "--abbrev-ref", "HEAD") == "stable"

    g(code, "checkout", "-qb", "mine")  # a developer's own branch is never moved
    assert updater.channel_branch() == ""


def test_no_going_back_to_code_that_cant_read_the_data(monkeypatch):
    """A version whose READS stops below what this one writes is refused before the code on disk changes."""
    calls = []
    older = 'WRITES = {"job": 0}\nREADS = {\n    "job": (0, 0),\n    "accounts": (1, 1),\n}\n'

    def fake_git(*args, timeout=60):
        calls.append(args)
        return (0, older) if args[0] == "show" else (0, "")

    monkeypatch.setattr(updater, "git", fake_git)
    r = updater.go_back("abcdef1")
    assert r["ok"] is False and r["steps"][-1]["output"] == "job"
    assert not any(a[0] in ("reset", "checkout") for a in calls)
    r = updater.switch("older")
    assert r["ok"] is False and r["steps"][-1]["output"] == "job"
    assert not any(a[0] in ("reset", "checkout") for a in calls)
    # a version without the register (or one that reads it all) isn't held back by this check
    assert updater.cant_read("abcdef1") == ["job"]
    monkeypatch.setattr(updater, "git", lambda *a, timeout=60: (128, "") if a[0] == "show" else (0, ""))
    assert updater.cant_read("abcdef1") == []


def test_the_nightly_settings_keep_the_labs_channel_and_feed(tmp_path, monkeypatch):
    """auto_update.json holds the nightly update's keys and the lab's [updates] channel and feed (updates.py): saving
    one never erases the other."""
    from mister_plis import updates

    monkeypatch.setattr(updater.settings, "data_dir", str(tmp_path))
    updates.set_update_settings(channel="stable", feed="https://example.com/feed.json")
    updater.set_auto("night")
    updater._save_auto(last_day="2026-12-09")
    assert updates.update_settings() == {"channel": "stable", "feed": "https://example.com/feed.json"}
    assert updater.auto_settings()["mode"] == "night"
