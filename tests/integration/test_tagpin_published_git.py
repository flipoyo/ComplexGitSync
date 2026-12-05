"""TagPin, PUBLISHED lane: a commit a pushed tag holds is published; a tagged entry is not re-aimed.

The installer test needs ``targets_tag`` of the CHECKOUT lane (git_branch.py)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from test_parent_branch import _by_name, _git, _install, _remotes

from ComplexGitSync.git_repo.clone_guard import CloneGuard
from ComplexGitSync.git_repo.git_repo import RefKind, RepoLifecycleState
from ComplexGitSync.orchestre.installer import Installer
from ComplexGitSync.tree.git_runner import GitRunner


def _pushed_clone(tmp_path: Path) -> Path:
    remote = tmp_path / "dep-remote.git"
    _git(tmp_path, "init", "--bare", "-b", "main", remote.as_posix())
    work = tmp_path / "dep"
    work.mkdir()
    _git(work, "init", "-b", "main")
    _git(work, "config", "user.email", "t@example.test")
    _git(work, "config", "user.name", "Test")
    (work / "f.txt").write_text("seed\n", encoding="utf-8")
    _git(work, "add", ".")
    _git(work, "commit", "-m", "seed")
    _git(work, "remote", "add", "origin", remote.as_posix())
    _git(work, "push", "-u", "origin", "main")
    return work


def _extra_commit(work: Path) -> None:
    (work / "f.txt").write_text("more\n", encoding="utf-8")
    _git(work, "commit", "-am", "only here")


def test_a_commit_held_only_by_a_local_unpushed_tag_is_still_refused(tmp_path):
    work = _pushed_clone(tmp_path)
    _git(work, "checkout", "-q", "--detach")
    _extra_commit(work)
    _git(work, "tag", "local-only")
    _git(work, "checkout", "-q", "main")
    runner = GitRunner()
    assert runner.local_only_commit_count(work, "refs/tags/local-only") == 1
    _git(work, "checkout", "-q", "--detach", "local-only")
    assert "1 commit" in (CloneGuard.block_reason(work, runner) or "")


def test_a_commit_held_by_a_pushed_tag_counts_as_published(tmp_path):
    work = _pushed_clone(tmp_path)
    _git(work, "checkout", "-q", "--detach")
    _extra_commit(work)
    _git(work, "tag", "v1")
    _git(work, "push", "origin", "v1")
    runner = GitRunner()
    assert runner.local_only_commit_count(work, "HEAD") == 0
    assert CloneGuard.block_reason(work, runner) is None


def _reaim(client, registry, entry):
    return Installer._reaim_parents(SimpleNamespace(client=client), {entry.repo_id}, set())


def test_a_tagged_entry_is_not_reaimed_on_the_projects_branch(tmp_path, monkeypatch):
    client, registry, _ = _install(tmp_path, monkeypatch, _remotes(tmp_path))
    lib = _by_name(registry)["lib"]
    lib.target_ref_kind, lib.target_ref_name, lib.pinned_tag = RefKind.TAG, "v1", "v1"
    lib.repo_lifecycle_state = RepoLifecycleState.READY
    assert _reaim(client, registry, lib) is False
    assert (lib.target_ref_kind, lib.target_ref_name) == (RefKind.TAG, "v1")


def test_an_entry_only_moved_onto_a_tag_is_still_reaimed(tmp_path, monkeypatch):
    client, registry, _ = _install(tmp_path, monkeypatch, _remotes(tmp_path))
    lib = _by_name(registry)["lib"]
    lib.target_ref_kind, lib.target_ref_name = RefKind.TAG, "v1"
    lib.repo_lifecycle_state = RepoLifecycleState.READY
    assert _reaim(client, registry, lib) is True


def test_the_same_entry_on_a_branch_is_still_reaimed(tmp_path, monkeypatch):
    client, registry, _ = _install(tmp_path, monkeypatch, _remotes(tmp_path))
    lib = _by_name(registry)["lib"]
    lib.target_ref_kind, lib.target_ref_name = RefKind.BRANCH, "elsewhere"
    lib.repo_lifecycle_state = RepoLifecycleState.READY
    assert _reaim(client, registry, lib) is True
    assert lib.target_ref_name == "demo_dev"
