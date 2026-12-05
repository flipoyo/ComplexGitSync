"""RemoteTags.refs (TagPin F4): only a tag the remote holds, by name and object id, is published."""

from __future__ import annotations

import subprocess
from pathlib import Path

from ComplexGitSync.git_repo.remote_tags import RemoteTags
from ComplexGitSync.tree.git_runner import GitRunner


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _clone(tmp_path: Path) -> Path:
    remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "--bare", "-b", "main", remote.as_posix())
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-b", "main")
    _git(work, "config", "user.email", "t@example.test")
    _git(work, "config", "user.name", "Test")
    (work / "a.txt").write_text("a\n", encoding="utf-8")
    _git(work, "add", ".")
    _git(work, "commit", "-m", "first")
    _git(work, "remote", "add", "origin", remote.as_posix())
    _git(work, "push", "-u", "origin", "main")
    return work


def _commit(work: Path, text: str) -> None:
    (work / "a.txt").write_text(text, encoding="utf-8")
    _git(work, "commit", "-am", text)


def test_a_pushed_tag_is_listed_and_an_unpushed_one_is_not(tmp_path):
    work = _clone(tmp_path)
    _git(work, "tag", "pushed")
    _git(work, "push", "origin", "pushed")
    _git(work, "tag", "-a", "annotated", "-m", "x")
    _git(work, "push", "origin", "annotated")
    _git(work, "tag", "local")
    assert RemoteTags.refs(GitRunner(), work) == ["refs/tags/annotated", "refs/tags/pushed"]


def test_a_tag_the_remote_holds_elsewhere_is_not_published(tmp_path):
    work = _clone(tmp_path)
    _git(work, "tag", "moved")
    _git(work, "push", "origin", "moved")
    _commit(work, "b\n")
    _git(work, "tag", "-f", "moved")
    assert RemoteTags.refs(GitRunner(), work) == []


def test_an_unreachable_remote_gives_nothing(tmp_path):
    work = _clone(tmp_path)
    _git(work, "tag", "pushed")
    _git(work, "push", "origin", "pushed")
    _git(work, "remote", "set-url", "origin", (tmp_path / "gone.git").as_posix())
    assert RemoteTags.refs(GitRunner(), work) == []


def test_no_tag_at_all_gives_nothing(tmp_path):
    assert RemoteTags.refs(GitRunner(), _clone(tmp_path)) == []
