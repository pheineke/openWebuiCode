"""undo.py: the changes of an answer, by file tools and commands, are taken back exactly, and nothing else is touched."""
import asyncio
import os
import shutil
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from edu_ki_proxy import auth, sandbox, tools, undo

TURN = "answer-0001"


@pytest.fixture
def work(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(sandbox, "available", lambda: False)
    undo._seen.clear()
    undo._pruned = time.time()
    w = tmp_path / "work"
    (w / "src").mkdir(parents=True)
    (w / "a.txt").write_text("alt\n")
    (w / "src/b.py").write_text("x = 1\n")
    return w


def tool(work, name, turn=TURN, **args):
    with ThreadPoolExecutor(1) as other:             # Playwright's event loop runs in this thread
        meta = other.submit(asyncio.run, tools.run(str(work), name, args, turn=turn)).result()[1]
    return (meta or {}).get("undo")


def snapshot(work):
    return {str(p.relative_to(work)): (p.read_bytes(), p.stat().st_mode) if p.is_file() else None for p in work.rglob("*")}


def test_files_and_commands_back_and_forth(work):
    os.chmod(work / "src/b.py", 0o755)
    before = snapshot(work)
    assert tool(work, "write_file", path="neu/x/c.txt", content="n")["files"] == 1
    tool(work, "edit_file", path="a.txt", old_string="alt", new_string="neu")
    assert tool(work, "bash", command="rm src/b.py; mkdir -p q/r; echo 1 > q/r/z; echo mehr >> a.txt") == {"files": 4, "missed": 0, "blind": False}
    after = snapshot(work)
    assert undo.restore(TURN, str(work))["done"]
    assert snapshot(work) == before
    undo.restore(TURN, str(work), redo=True)
    assert {k: v for k, v in snapshot(work).items() if v} == {k: v for k, v in after.items() if v}


def test_later_changes_are_not_overwritten_unasked(work):
    tool(work, "write_file", path="a.txt", content="modell")
    tool(work, "write_file", path="n.txt", content="neu")
    (work / "a.txt").write_text("von mir")
    r = undo.restore(TURN, str(work))
    assert not r["done"] and r["conflicts"] == ["a.txt"]
    assert (work / "a.txt").read_text() == "von mir" and (work / "n.txt").exists()
    assert undo.restore(TURN, str(work), force=True)["done"]
    assert (work / "a.txt").read_text() == "alt\n" and not (work / "n.txt").exists()


def test_what_the_person_changes_in_between_is_not_the_models(work):
    tool(work, "bash", command="echo 1 > m")
    (work / "a.txt").write_text("von mir")
    tool(work, "bash", command="echo 2 > m2")
    undo.restore(TURN, str(work))
    assert (work / "a.txt").read_text() == "von mir"
    assert not (work / "m").exists() and not (work / "m2").exists()


def test_each_answer_on_its_own(work):
    tool(work, "write_file", path="a.txt", content="1")
    tool(work, "write_file", turn="answer-0002", path="a.txt", content="2")
    assert undo.restore(TURN, str(work))["conflicts"] == ["a.txt"]
    undo.restore("answer-0002", str(work))
    assert (work / "a.txt").read_text() == "1"
    undo.restore(TURN, str(work))
    assert (work / "a.txt").read_text() == "alt\n"


def test_a_link_out_of_the_folder_is_not_followed(work, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "b.py").write_text("fremd")
    tool(work, "write_file", path="src/b.py", content="modell")
    shutil.rmtree(work / "src")
    (work / "src").symlink_to(outside)
    assert undo.restore(TURN, str(work), force=True)["blocked"] == ["src/b.py"]
    assert (outside / "b.py").read_text() == "fremd"


def test_what_cannot_be_kept_is_said(work, monkeypatch):
    monkeypatch.setattr(undo, "MAX_FILE", 10)
    (work / "big").write_text("x" * 50)
    (work / "big2").write_text("y" * 50)
    assert tool(work, "bash", command="echo z >> big; ln -s a.txt link") == {"files": 0, "missed": 2, "blind": False}
    assert undo.info(TURN)["missed"] == ["big", "link"]


def test_a_folder_too_large_is_left_alone(work, monkeypatch):
    monkeypatch.setattr(undo, "MAX_FILES", 1)
    assert tool(work, "bash", command="echo z > neu; rm a.txt") == {"files": 0, "missed": 0, "blind": True}
    undo.restore(TURN, str(work))
    assert (work / "neu").exists()


def test_a_file_not_seen_before_is_never_called_new(work):
    """If the look before a command was incomplete, undoing must not delete what it had missed."""
    seen = undo._scan(work.resolve())
    seen.update(all=False, root=work.resolve(), sigs={})
    del seen["files"]["a.txt"]
    r = undo.after(TURN, seen)
    assert not r or r["files"] == 0


def test_a_failed_command_counts_too(work):
    with pytest.raises(tools.ToolError):
        tool(work, "bash", command="echo teil > t; sleep 5", timeout=1)
    assert undo.count(TURN)["files"] == 1


def test_nothing_changed_leaves_nothing(work):
    tool(work, "bash", command="ls")
    assert undo.info(TURN) is None
    tool(work, "write_file", path="a.txt", content="x")
    tool(work, "write_file", path="a.txt", content="alt\n")
    assert undo.info(TURN) is None


def test_bad_ids(work):
    for bad in ("../../etc/passwd", "", "a/b"):
        with pytest.raises(undo.UndoError):
            undo.restore(bad, str(work))


def test_old_copies_go(work):
    tool(work, "write_file", path="a.txt", content="x")
    f, blobs = undo._file(TURN), undo._dir() / "blobs"
    for p in (f, *blobs.iterdir()):
        os.utime(p, (1, 1))
    undo._seen.clear()
    undo._pruned = 0
    undo._prune()
    assert not f.exists() and not list(blobs.iterdir())
