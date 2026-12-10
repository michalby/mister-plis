"""The sync's merge when both sides changed the repository: never left half-way, merged cells, two new rows under one
number, notes and display settings changed on both sides (a note deleted on one side and changed on the other), the
same cell changed on both sides and rows and columns removed on GitHub (GitHub's kept, the values from here in a note);
and the workbook as people leave it (merged cells, a blank header cell), and an edit form's per-cell base."""

import json

import pytest
from openpyxl import load_workbook

from mister_plis.errors import ToolError
from modules.inventory.service import Book, Inventory
from modules.inventory.tests.test_reagents import XLSX, _cell, _git, make_workbook


@pytest.fixture
def both(tmp_path):
    """The lab's inventory here (sending on) and another clone of its repository (a folder: messages say "in the folder")."""
    remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    other = tmp_path / "other"
    _git(tmp_path, "clone", "-q", str(remote), str(other))
    make_workbook(other)
    _git(other, "add", "-A")
    _git(other, "commit", "-qm", "start")
    _git(other, "push", "-q", "origin", "HEAD:main")
    inv = Inventory(tmp_path / "data", str(remote), "main")
    inv._push_soon = lambda: None  # the tests sync by hand
    assert inv.sync("Ola")["ok"]
    return inv, other


def _github(other, change, msg="on GitHub"):
    """A change made on GitHub: ``change(ws)`` on the reagents sheet, committed and pushed."""
    _git(other, "pull", "-q")
    wb = load_workbook(other / XLSX)
    change(wb["reagents"])
    wb.save(other / XLSX)
    _git(other, "commit", "-qam", msg)
    _git(other, "push", "-q", "origin", "HEAD:main")


def _col(ws, name):
    return [c.value for c in ws[1]].index(name) + 1


def _merging(inv):
    return (inv.repo / ".git" / "MERGE_HEAD").exists()


def test_merged_cells_on_github_and_a_merge_that_fails_half_way(both, monkeypatch):
    inv, other = both
    inv.save({"cas_no": "108-95-2"}, "Ola", "3")

    def merge_cells(ws):  # someone merged phenol's English name with its (empty) CAS number in Excel
        ws.merge_cells(start_row=4, start_column=_col(ws, "name_en"), end_row=4, end_column=_col(ws, "cas_no"))
        ws.cell(row=2, column=_col(ws, "storage_exact_location")).value = "szafa A"
    _github(other, merge_cells)
    # a merge that raises half-way is undone: nothing half-merged is left for the next save to conclude
    monkeypatch.setattr(Inventory, "_merge_workbook", lambda self, path: 1 / 0)
    r = inv.sync("Ola")
    assert not r["ok"] and "nothing was changed here" in r["steps"][-1]["output"] and not _merging(inv)
    assert inv.get("3")["cas_no"] == "108-95-2" and inv.get("1")["storage_exact_location"] is None
    monkeypatch.undo()
    # merged cells are unmerged where a change goes, each keeping what it showed
    r = inv.sync("Ola")
    assert r["ok"], r
    assert inv.get("3")["cas_no"] == "108-95-2" and inv.get("3")["name_en"] == "phenol"
    assert inv.get("1")["storage_exact_location"] == "szafa A" and not _merging(inv)
    _git(other, "pull", "-q")
    assert _cell(other, 3, "cas_no") == "108-95-2"


def test_nothing_is_saved_while_a_merge_is_left_open(both):
    """A merge left open (the server stopped in the middle of one) blocks saving; the next sync undoes it."""
    inv, other = both
    inv.save({"storage_exact_location": "here"}, "Ola", "1")
    _github(other, lambda ws: setattr(ws.cell(row=2, column=_col(ws, "storage_exact_location")), "value", "there"))
    inv.git("fetch", "-q", "origin")
    assert inv.git("merge", "origin/main")[0] != 0 and _merging(inv)  # a conflict, as a crash would leave it
    with pytest.raises(ToolError, match="stopped half-way"):
        inv.save({"cas_no": "x"}, "Ola", "2")
    with pytest.raises(ToolError, match="stopped half-way"):
        inv.add_info("a note", "Ola")
    r = inv.sync("Ola")
    assert r["steps"][0]["name"] == "a sync that had stopped half-way was undone" and not _merging(inv)
    assert r["ok"] and inv.get("1")["storage_exact_location"] == "there"
    inv.save({"cas_no": "x"}, "Ola", "2")  # saving works again


def test_two_new_rows_with_one_number(both):
    inv, other = both
    mine = inv.save({"name_pl": "glicerol"}, "Ola")
    assert mine["id"] == "4"
    from modules.inventory.sync import GIVEN, _read_given, _write_given
    _write_given(inv, {"o1": {"reagents": {"7": "4"}}})  # glicerol was a computer's new row 7: this server gave it 4
    note = inv.add_info("the bottle is almost empty", "Ola", reagent="4")
    _github(other, lambda ws: ws.append([4, "etanol"] + [None] * (ws.max_column - 2)), "add etanol")
    r = inv.sync("Ola")
    assert r["ok"], r
    assert inv.get("4")["name_pl"] == "etanol" and inv.get("5")["name_pl"] == "glicerol"
    out = "\n".join(s["output"] for s in r["steps"])
    assert "label_no 4 “glicerol”, added here, is now label_no 5" in out
    assert _read_given(inv) == {"o1": {"reagents": {"7": "5"}}} and (inv.root / GIVEN).is_file()  # the computer's edits follow it
    # the note sent about it follows it; a note tells the lab, and the history names the row
    assert note["id"] in {i["id"] for i in inv.infos("5")}
    assert any("print it again" in i["text"] for i in inv.infos("5"))
    assert inv.history("5")[0]["subject"].startswith("Merge changes from")
    _git(other, "pull", "-q")
    assert _cell(other, 5, "name_pl") == "glicerol" and _cell(other, 4, "name_pl") == "etanol"


def test_notes_and_display_settings_changed_on_both_sides(both):
    inv, other = both
    i = inv.add_info("two bottles left", "Ola", reagent="1")
    inv.set_columns([], {"quick": ["_to_order"]}, "Ola")
    assert inv.sync("Ola")["ok"]
    _git(other, "pull", "-q")
    inv.set_info(i["id"], "done", "Kasia")
    inv.set_columns([], {"list": ["label_no", "_title"]}, "Ola")
    p = other / "info" / f"{i['id']}.json"
    d = json.loads(p.read_text(encoding="utf-8"))
    p.write_text(json.dumps({**d, "agent_note": "ordered two more"}, indent=1), encoding="utf-8")
    cfg = json.loads((other / "mister_plis.json").read_text(encoding="utf-8"))
    (other / "mister_plis.json").write_text(json.dumps({**cfg, "quick": ["is_borrowed"]}, indent=1), encoding="utf-8")
    _git(other, "commit", "-qam", "an agent")
    _git(other, "push", "-q", "origin", "HEAD:main")
    r = inv.sync("Ola")
    assert r["ok"], r
    note = next(x for x in inv.infos() if x["id"] == i["id"])
    assert note["status"] == "done" and note["done_by"] == "Kasia" and note["agent_note"] == "ordered two more"
    # a conversation: the agent asks on GitHub while a person adds a reply here — both kept, the note open again
    _git(other, "pull", "-q")
    d = json.loads(p.read_text(encoding="utf-8"))
    p.write_text(json.dumps({**d, "status": "question", "thread": [{"id": "q1", "from": "agent", "at": 10.0, "text": "Which bottle?",
                                                                     "ask": {"kind": "yes_no"}}]}, indent=1), encoding="utf-8")
    _git(other, "commit", "-qam", "the agent asks")
    _git(other, "push", "-q", "origin", "HEAD:main")
    inv.reply_info(i["id"], "Ola", text="the new one, in the fridge")
    assert inv.sync("Ola")["ok"]
    note = next(x for x in inv.infos() if x["id"] == i["id"])
    assert [m.get("from") for m in note["thread"]] == ["agent", "person"] and note["status"] == "new"
    cfg = inv.config()
    assert cfg["quick"] == ["is_borrowed"] and cfg["list"] == ["label_no", "_title"]
    # a note deleted on one side and changed on the other: the change wins, with the note's files
    a = inv.add_info("label photo", "Ola", files=[("a.pdf", b"%PDF a")])
    b = inv.add_info("another photo", "Ola", files=[("b.pdf", b"%PDF b")])
    assert inv.sync("Ola")["ok"]
    _git(other, "pull", "-q")
    inv.delete_info(a["id"], "Ola")  # deleted here; the agent asks on GitHub
    pa = other / "info" / f"{a['id']}.json"
    pa.write_text(json.dumps({**json.loads(pa.read_text(encoding="utf-8")), "status": "question", "thread": [
        {"id": "q2", "from": "agent", "at": 20.0, "text": "Which reagent?", "ask": {"kind": "text"}}]}), encoding="utf-8")
    _git(other, "rm", "-rq", f"info/{b['id']}.json", f"info/files/{b['id']}")  # deleted there; a person replies here
    _git(other, "commit", "-qam", "the agent asks; a note deleted")
    _git(other, "push", "-q", "origin", "HEAD:main")
    inv.reply_info(b["id"], "Ola", text="it's the agar")
    r = inv.sync("Ola")
    assert r["ok"] and "kept (deleted on one side, changed on the other)" in "\n".join(x["output"] for x in r["steps"]), r
    kept = {x["id"]: x for x in inv.infos()}
    assert kept[a["id"]]["thread"][0]["text"] == "Which reagent?" and kept[a["id"]]["status"] == "question"
    assert kept[b["id"]]["thread"][0]["text"] == "it's the agar"
    assert inv.info_file(a["id"], "a.pdf")[0].read_bytes() == b"%PDF a" and inv.info_file(b["id"], "b.pdf")[0].read_bytes() == b"%PDF b"
    # any other file changed on both sides: its own message, not "the same cells"
    (inv.repo / "AGENTS.md").write_text("ours\n", encoding="utf-8")
    inv.commit("agents", "Ola")
    _git(other, "pull", "-q")
    (other / "AGENTS.md").write_text("theirs\n", encoding="utf-8")
    _git(other, "commit", "-qam", "agents")
    _git(other, "push", "-q", "origin", "HEAD:main")
    r = inv.sync("Ola")
    assert not r["ok"] and r["steps"][-1]["output"].startswith("Other files were changed") and "AGENTS.md" in r["steps"][-1]["output"]
    assert not _merging(inv)


def test_a_clash_keeps_githubs_value_and_the_one_from_here_in_a_note(both):
    """The agent on GitHub and a person here change the same cells: the sync goes on, GitHub's values are kept, other
    cells changed here are kept too, and a note about the row (for the lab and the agent) holds what was here. The same
    for a row deleted on GitHub or a column removed there."""
    inv, other = both
    inv.save({"producer_1_containers_count": 3, "agent_log": "Ola: one more bottle", "storage_exact_location": "szafa B"}, "Ola", "1")

    def agent(ws):
        ws.cell(row=2, column=_col(ws, "producer_1_containers_count")).value = 1
        ws.cell(row=2, column=_col(ws, "agent_log")).value = "2026-12-09: [note x] producer_1_containers_count 2 → 1"
    _github(other, agent, "the agent")
    r = inv.sync("Ola")
    assert r["ok"], r
    assert "label_no 1: changed here and in the folder, differently" in "\n".join(x["output"] for x in r["steps"])
    row = inv.get("1")
    assert row["producer_1_containers_count"] == 1 and row["agent_log"].startswith("2026-12-09")
    assert row["storage_exact_location"] == "szafa B"  # a cell only changed here: kept
    note, = inv.infos("1")
    assert note["user"] == "MISTER PLIS" and note["status"] == "new" and note["reagent_name"] == "aceton"
    assert "producer_1_containers_count: kept “1”; here it was “3”" in note["text"]
    assert "agent_log: kept “2026-12-09: [note x]" in note["text"] and "here it was “Ola: one more bottle”" in note["text"]
    assert inv.history("1")[0]["subject"].startswith("Merge changes from the folder")
    _git(other, "pull", "-q")  # sent: the agent sees the note, and the cells as GitHub had them
    assert _cell(other, 1, "producer_1_containers_count") == 1 and _cell(other, 1, "storage_exact_location") == "szafa B"
    assert any("here it was “3”" in json.loads(p.read_text(encoding="utf-8"))["text"] for p in (other / "info").glob("*.json"))
    # a row deleted on GitHub (against the rules) and changed here: deleted, what was here in a note
    inv.save({"storage_exact_location": "szafa B"}, "Ola", "2")
    _github(other, lambda ws: ws.delete_rows(3), "agar is gone")
    r = inv.sync("Ola")
    assert r["ok"] and "2" not in {i["id"] for i in inv.items()}, r
    assert "storage_exact_location: the row was deleted in the folder; here it was “szafa B”" in inv.infos("2")[0]["text"]
    # a column removed on GitHub and changed here
    inv.save({"cas_no": "50-00-0"}, "Ola", "3")
    _github(other, lambda ws: ws.delete_cols(_col(ws, "cas_no")), "no CAS numbers")
    r = inv.sync("Ola")
    assert r["ok"] and "cas_no" not in inv.get("3"), r
    assert "cas_no: the column was removed in the folder; here it was “50-00-0”" in inv.infos("3")[0]["text"]


def test_a_blank_header_cell_and_merged_cells_in_the_workbook(inv_here):
    inv = inv_here
    wb = load_workbook(inv.xlsx)
    ws = wb["reagents"]
    ws.insert_cols(3)  # a column with nothing in its header, between name_pl and name_en
    ws.cell(row=2, column=3).value = "stray"
    ws.merge_cells(start_row=3, start_column=_col(ws, "storage_exact_location"), end_row=4, end_column=_col(ws, "storage_exact_location"))
    ws.cell(row=3, column=_col(ws, "storage_exact_location")).value = "szafa wspólna"
    wb.save(inv.xlsx)
    inv.commit("by hand", "t")
    b = Book(inv.xlsx.read_bytes())
    assert "stray" not in b.by_key()["1"].values() and b.by_key()["1"]["name_en"] == "acetone"
    inv.save({"storage_exact_location": "półka 1"}, "Ola", "3")  # a merged cell: no crash
    assert inv.get("3")["storage_exact_location"] == "półka 1" and inv.get("2")["storage_exact_location"] == "szafa wspólna"
    inv.save({"name_en": "acetone (dry)"}, "Ola", "1")
    assert _cell(inv.repo, 1, "name_en") == "acetone (dry)"


def test_an_edit_is_refused_only_for_cells_someone_else_changed(inv_here):
    inv = inv_here
    before = inv.get("1")
    inv.save({"cas_no": "67-64-1 (checked)"}, "Ada", "1")  # meanwhile, another cell
    inv.save({"storage_exact_location": "szafa A"}, "Ola", "1", base={"storage_exact_location": before["storage_exact_location"]})
    assert inv.get("1")["cas_no"] == "67-64-1 (checked)" and inv.get("1")["storage_exact_location"] == "szafa A"
    with pytest.raises(ToolError, match="changed “Exact location” of this reagent"):
        inv.save({"storage_exact_location": "szafa B"}, "Ola", "1", base={"storage_exact_location": before["storage_exact_location"]})


def test_sync_messages_and_checks_are_translated(both):
    """What the sync and the value checks say reaches a Polish page in Polish (pattern keys in locale/pl.py), and the
    status says since when changes wait to be sent (the banner on the inventory pages)."""
    import time

    from mister_plis.i18n import tr, tr_text

    inv, other = both
    with pytest.raises(ToolError) as e:
        inv.save({"producer_1_container_size": "a lot"}, "Ola", "1")
    assert tr(str(e.value), "pl").startswith("„container_size 1” musi być liczbą")
    inv.save({"storage_exact_location": "szafa B"}, "Ola", "3")
    st = inv.status()
    assert st["ahead"] == 1 and 0 < st["waiting_since"] <= time.time()
    _github(other, lambda ws: setattr(ws.cell(row=4, column=_col(ws, "storage_exact_location")), "value", "szafa C"))
    pl = tr_text("\n".join(x["output"] for x in inv.sync("Ola")["steps"]), "pl")
    assert "label_no 3: zmieniony tutaj i w folderze, inaczej. Zostały wartości z folderu" in pl


@pytest.fixture
def inv_here(tmp_path):
    i = Inventory(tmp_path / "data")
    i.ensure()
    make_workbook(i.repo)
    i.commit("start", "t")
    return i


def test_a_git_lock_is_never_taken_for_nothing_changed_and_a_stale_one_is_cleared(both):
    """Another git's lock: a save says it couldn't save (never "nothing changed"), a sync reports the merge it couldn't
    start (never a "merge" commit without GitHub's changes); a lock a killed git left long ago is removed."""
    import os
    import time

    from mister_plis import gitutil

    inv, other = both
    _github(other, lambda ws: setattr(ws.cell(row=2, column=_col(ws, "storage_exact_location")), "value", "there"))
    lock = inv.repo / ".git" / "index.lock"
    lock.write_text("")
    head = inv.git("rev-parse", "HEAD")[1]
    with pytest.raises(ToolError, match="Couldn't save"):
        inv.save({"cas_no": "x"}, "Ola", "2")
    r = inv.sync("Ola")
    assert not r["ok"] and not _merging(inv) and inv.git("rev-parse", "HEAD")[1] == head

    old = time.time() - gitutil.STALE_LOCK_SECONDS - 60
    os.utime(lock, (old, old))
    inv.save({"cas_no": "y"}, "Ola", "2")
    assert not lock.exists() and inv.get("2")["cas_no"] == "y"
    assert "Ola" in inv.git("log", "-1", "--format=%an")[1]
    assert inv.sync("Ola")["ok"] and inv.get("1")["storage_exact_location"] == "there"


def test_a_notes_status_follows_what_each_side_saw_not_the_clocks():
    from modules.inventory.service import _merged_note_status

    q = {"id": "q1", "from": "agent", "at": 5.0, "text": "Which bottle?", "ask": {"kind": "yes_no"}}
    reply = {"id": "r1", "from": "person", "at": 7.0, "text": "the new one"}
    # the agent closed it later by its clock, but never saw the reply made here meanwhile: open again
    here = {"status": "new", "thread": [reply]}
    agent = {"status": "done", "done_at": 99.0, "thread": []}
    assert _merged_note_status(here, agent) == "new"
    # the same for an answer to its question
    here = {"status": "new", "thread": [{**q, "answer": {"value": "yes", "at": 6.0}}]}
    assert _merged_note_status(here, {"status": "done", "done_at": 99.0, "thread": [q]}) == "new"
    # a person who replied and then closed it here: closed
    assert _merged_note_status({"status": "done", "done_at": 8.0, "thread": [reply]}, {"status": "new", "thread": []}) == "done"
    # closed here while the agent asked something there: the question stands
    assert _merged_note_status({"status": "done", "done_at": 8.0, "thread": []}, {"status": "question", "thread": [q]}) == "question"
    # the agent closed it having seen everything: closed
    assert _merged_note_status({"status": "new", "thread": [reply]}, {"status": "done", "done_at": 1.0, "thread": [reply]}) == "done"


def test_a_force_push_on_github_is_followed_not_undone(both):
    """GitHub's history rewritten (a commit taken out with a force-push): the server takes it, makes its own unsent
    change again on top, and never pushes the old history back; the old history is kept under a ref."""
    from mister_plis.i18n import tr_text

    inv, other = both
    _git(other, "pull", "-q")
    (other / "leaked.txt").write_text("secret\n", encoding="utf-8")
    _git(other, "add", "-A")
    _git(other, "commit", "-qm", "oops")
    _git(other, "push", "-q", "origin", "HEAD:main")
    assert inv.sync("Ola")["ok"] and (inv.repo / "leaked.txt").exists()
    _git(other, "reset", "-q", "--hard", "HEAD~1")  # taken out again
    _git(other, "push", "-q", "-f", "origin", "HEAD:main")
    inv.save({"storage_exact_location": "szafa D"}, "Ola", "2")  # made here meanwhile, not sent yet
    r = inv.sync("Ola")
    assert r["ok"], r
    step = next(s for s in r["steps"] if s["name"] == "follow the folder's rewritten history")
    assert "refs/mister-plis/rewritten/" in step["output"] and "Dawna historia" in tr_text(step["output"], "pl")
    assert not (inv.repo / "leaked.txt").exists() and inv.get("2")["storage_exact_location"] == "szafa D"
    _git(other, "pull", "-q")
    assert not (other / "leaked.txt").exists() and _cell(other, 2, "storage_exact_location") == "szafa D"
    assert "oops" not in _git(other, "log", "--format=%s")
