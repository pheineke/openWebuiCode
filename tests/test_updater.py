"""updater.py: only what has passed the tests (the branch "tested") reaches the people using the app."""
import asyncio
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest

from edu_ki_proxy import updater


def git(folder, *args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    return subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True, text=True, env=env).stdout.strip()


class Repo:
    """The repository on GitHub, a developer's checkout to push from, and the app's."""

    def __init__(self, base, clone_args=()):
        self.hub, self.dev, self.app = base / "hub.git", base / "dev", base / "app"
        git(base, "init", "-q", "--bare", "-b", "main", str(self.hub))
        git(base, "clone", "-q", str(self.hub), str(self.dev))
        git(self.dev, "checkout", "-q", "-B", "main")
        self.commit("eins")
        git(base, "clone", "-q", *clone_args, f"file://{self.hub}", str(self.app))

    def commit(self, name, branch="main"):
        (self.dev / f"{name}.txt").write_text(name)
        git(self.dev, "add", "-A")
        git(self.dev, "commit", "-qm", name)
        git(self.dev, "push", "-q", "--force", "origin", f"HEAD:{branch}")
        return git(self.dev, "rev-parse", "HEAD")

    def passed(self, commit="HEAD"):
        git(self.dev, "push", "-q", "--force", "origin", f"{commit}:refs/heads/tested")

    def head(self):
        return git(self.app, "log", "-1", "--format=%s")


def run(coroutine):
    with ThreadPoolExecutor(1) as other:             # Playwright's event loop runs in this thread
        return other.submit(asyncio.run, coroutine).result()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    r = Repo(tmp_path)
    monkeypatch.setattr(updater, "CHECKOUT", r.app)
    monkeypatch.setattr(updater, "_lock", asyncio.Lock())
    monkeypatch.setattr(updater, "_cache", {"at": 0.0, "status": None})
    return r


def look():
    st = run(updater.status(check=True))
    assert st["error"] is None and st["supported"], st
    return st["behind"], st["waiting"], st["ahead"]


def test_only_up_to_the_tested_commit(repo):
    repo.passed()
    assert look() == (0, 0, 0)
    repo.commit("zwei")
    repo.commit("drei")
    assert look() == (0, 2, 0)
    with pytest.raises(updater.UpdateError, match="Tests noch nicht bestanden"):
        run(updater.update())
    repo.passed("HEAD~1")
    assert look() == (1, 1, 0)
    assert [c["subject"] for c in run(updater.status())["commits"]] == ["zwei"]
    run(updater.update())
    assert repo.head() == "zwei" and look() == (0, 1, 0)
    repo.passed()
    run(updater.update())
    assert repo.head() == "drei" and look() == (0, 0, 0)


def test_a_checkout_newer_than_the_tests_is_left_alone(repo):
    repo.passed()
    repo.commit("zwei")
    git(repo.app, "pull", "-q", "--ff-only")
    assert look() == (0, 0, 0) and repo.head() == "zwei"         # no "own commits", no way back


def test_without_a_mark_the_branch_itself_counts(repo):
    """A fork whose tests do not run."""
    repo.commit("zwei")
    assert look() == (1, 0, 0) and not run(updater.status())["tested"]
    run(updater.update())
    assert repo.head() == "zwei"


def test_another_branch_is_not_held_back(repo):
    repo.passed()
    git(repo.dev, "checkout", "-q", "-b", "dev")
    repo.commit("neu", "dev")
    git(repo.app, "fetch", "-q")
    git(repo.app, "checkout", "-q", "dev")
    repo.commit("neuer", "dev")
    assert look() == (1, 0, 0)


def test_own_commits_and_changes_are_kept(repo):
    repo.commit("zwei")
    repo.passed()
    (repo.app / "eins.txt").write_text("von mir")
    with pytest.raises(updater.UpdateError, match="Geänderte Dateien"):
        run(updater.update())
    git(repo.app, "commit", "-qam", "meins")
    assert look() == (1, 0, 1)
    with pytest.raises(updater.UpdateError, match="eigene Commit"):
        run(updater.update())
    assert repo.head() == "meins"


def test_rewritten_history_waits_for_its_tests(repo):
    repo.commit("zwei")
    repo.passed()
    git(repo.dev, "reset", "-q", "--hard", "HEAD~1")
    repo.commit("anders")                                        # main no longer holds the commit marked as tested
    assert look() == (0, 1, 0)
    repo.passed()
    run(updater.update())
    assert repo.head() == "anders"


def test_a_clone_of_one_branch_learns_of_the_mark(tmp_path, monkeypatch, repo):
    (tmp_path / "single").mkdir()
    r = Repo(tmp_path / "single", ("--single-branch",))
    monkeypatch.setattr(updater, "CHECKOUT", r.app)
    r.passed()
    r.commit("zwei")
    assert look() == (0, 1, 0)


def test_the_settings_say_what_is_waiting(page):
    page.js("""() => { update = {supported: true, behind: 0, ahead: 0, waiting: 2, tested: true, dirty: [], commits: [], more: 0, error: null,
        version: {commit: 'abc1234', date: 1}, branch: 'main', upstream: 'origin/main', checkout: '/x', checked_at: 1}; openSettings('updates'); }""")
    text = page.p.inner_text("#scont")
    assert "Die App ist aktuell." in text and "2 neuere Änderungen haben die automatischen Tests noch nicht bestanden" in text
    assert not page.p.query_selector("#updGo")
