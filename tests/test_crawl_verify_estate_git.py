"""Exercise estate-crawler Git checks against actual temporary repositories."""

import importlib.util
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "crawl_verify_estate.py"
SPEC = importlib.util.spec_from_file_location("crawl_verify_estate", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
crawler = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(crawler)


def git(path, *args):
    return subprocess.run(
        ["git", "-C", str(path), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "source"
    path.mkdir()
    git(path, "init", "-q")
    git(path, "config", "user.name", "Test")
    git(path, "config", "user.email", "test@example.invalid")
    (path / "tracked.txt").write_text("original\n")
    git(path, "add", "tracked.txt")
    git(path, "commit", "-qm", "initial")
    return path


def test_clean(repo):
    assert crawler.git_status(repo) == {"clean": True, "output": [], "error": None}


def test_detached_clean(repo):
    git(repo, "checkout", "--detach", "-q", "HEAD")
    assert crawler.git_status(repo)["clean"] is True


@pytest.mark.parametrize("staged", [False, True])
def test_modified(repo, staged):
    (repo / "tracked.txt").write_text("changed\n")
    if staged:
        git(repo, "add", "tracked.txt")
    result = crawler.git_status(repo)
    assert result["clean"] is False
    assert any("tracked.txt" in line for line in result["output"])
    assert result["error"] is None


def test_untracked_despite_local_config(repo):
    git(repo, "config", "status.showUntrackedFiles", "no")
    (repo / "untracked.txt").write_text("new\n")
    result = crawler.git_status(repo)
    assert result["clean"] is False
    assert any("untracked.txt" in line for line in result["output"])


def test_non_repository(tmp_path):
    result = crawler.git_status(tmp_path)
    assert result["clean"] is False
    assert result["error"]


def test_missing_git(repo, monkeypatch):
    monkeypatch.setenv("PATH", "")
    result = crawler.git_status(repo)
    assert result["clean"] is False
    assert result["error"]


def test_linked_worktree_discovery(repo, tmp_path):
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", "--detach", str(linked), "HEAD")
    assert (linked / ".git").is_file()
    projects = crawler.discover_local_projects({"workspace_repositories": ["linked"]}, tmp_path)
    assert any(p["path"] == str(linked.resolve()) for p in projects)
    assert crawler.git_status(linked)["clean"] is True


def test_empty_repository(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    git(empty, "init", "-q")
    assert crawler.git_status(empty)["clean"] is True
