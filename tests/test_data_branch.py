"""The save/load script, run against a throwaway local repo standing in for GitHub."""
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / ".github" / "data_branch.sh"
pytestmark = pytest.mark.skipif(not (shutil.which("git") and shutil.which("xz") and shutil.which("bash")),
                                reason="needs git, xz and bash")


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def clone(tmp_path):
    git(tmp_path, "init", "-q", "--bare", "remote.git")

    def make(name):
        git(tmp_path, "clone", "-q", "remote.git", name)
        return tmp_path / name
    return make


def script(cwd, cmd):
    return subprocess.run(["bash", str(SCRIPT), cmd], cwd=cwd, capture_output=True, text=True)


def write_db(cwd, value):
    (cwd / "data").mkdir(exist_ok=True)
    con = sqlite3.connect(cwd / "data" / "tracker.db")
    con.execute("CREATE TABLE IF NOT EXISTS t (v TEXT)")
    con.execute("INSERT INTO t VALUES (?)", (value,))
    con.commit()
    con.close()


def values(cwd):
    con = sqlite3.connect(cwd / "data" / "tracker.db")
    rows = [r[0] for r in con.execute("SELECT v FROM t")]
    con.close()
    return rows


def test_moves_plain_database_to_compressed_without_losing_data(clone):
    # what the live branch looks like before this change: a plain tracker.db
    old = clone("old")
    write_db(old, "before")
    (old / "data" / "model.joblib").write_text("model")
    git(old, "checkout", "-q", "-b", "data")
    git(old, "add", "-f", "data")
    git(old, "commit", "-q", "-m", "plain")
    git(old, "push", "-q", "origin", "data")

    a = clone("a")
    assert script(a, "load").returncode == 0
    assert values(a) == ["before"]
    write_db(a, "after")
    r = script(a, "save")
    assert r.returncode == 0, r.stdout + r.stderr
    # a run saves twice, so the second save must work on top of the first
    write_db(a, "graded")
    assert script(a, "save").returncode == 0
    files = git(a, "ls-tree", "-r", "--name-only", git(a, "ls-remote", "origin", "refs/heads/data").split()[0])
    assert files.split() == ["data/model.joblib", "data/tracker.db.xz"]

    b = clone("b")
    assert script(b, "load").returncode == 0
    assert values(b) == ["before", "after", "graded"]
    assert sorted(p.name for p in (b / "data").iterdir()) == ["model.joblib", "tracker.db"]


def test_first_save_and_stale_run_cannot_overwrite(clone, monkeypatch):
    a, b = clone("a"), clone("b")
    assert script(a, "load").returncode == 0 and script(b, "load").returncode == 0
    write_db(a, "a")
    r = script(a, "save")
    assert r.returncode == 0, r.stdout + r.stderr
    write_db(b, "b")  # b loaded before a saved
    assert script(b, "save").returncode == 1
    c = clone("c")
    assert script(c, "load").returncode == 0
    assert values(c) == ["a"]
