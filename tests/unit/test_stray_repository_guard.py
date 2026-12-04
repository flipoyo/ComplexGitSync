"""StrayRepositoryGuard: findings, wording, severity and the status lines, on real repositories and a minimal tree."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from ComplexGitSync.errors import GitSyncError
from ComplexGitSync.git_repo.git_repo import RepoScope
from ComplexGitSync.orchestre import GitRunner
from ComplexGitSync.tree.operations import stray_repository_guard as module
from ComplexGitSync.tree.operations.preflight import PreflightSeverity
from ComplexGitSync.tree.operations.stray_repository_guard import StrayRepositoryGuard

ENV = ("-c", "user.email=t@example.test", "-c", "user.name=Tester", "-c", "protocol.file.allow=always")


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *ENV, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """One repository, and the guard's view of a tree made of it."""
    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "a.txt").write_text("a\n", encoding="utf-8")
    _git(tmp_path, "add", "a.txt")
    _git(tmp_path, "commit", "-q", "-m", "initial")
    entry = SimpleNamespace(name="proj", absolute_path=tmp_path)
    tree = SimpleNamespace(repos={"root": entry})
    monkeypatch.setattr(module, "iter_tree_leaf_first", lambda _tree, _scope: iter([entry]))
    return tree, tmp_path


def _nested(root: Path, name: str) -> Path:
    path = root / name
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main")
    return path


def test_a_clean_repository_has_no_finding(repo):
    tree, _ = repo
    assert StrayRepositoryGuard.diagnostics(tree, GitRunner(), scope=RepoScope.ALL) == []


def test_an_untracked_repository_is_one_blocking_finding_naming_the_gitignore_line(repo):
    tree, root = repo
    _nested(root, "inner")

    (found,) = StrayRepositoryGuard.diagnostics(tree, GitRunner(), scope=RepoScope.ALL)

    assert found.severity is PreflightSeverity.BLOCKING_ERROR
    assert found.repo_name == "proj"
    assert found.message == (
        "inner holds a repository that git add --all would record as a gitlink in proj. "
        "Ignore it: add '/inner/' to proj's .gitignore; or move it out."
    )


def test_an_ignored_repository_is_no_finding(repo):
    tree, root = repo
    _nested(root, "inner")
    (root / ".gitignore").write_text("/inner/\n", encoding="utf-8")

    assert StrayRepositoryGuard.diagnostics(tree, GitRunner(), scope=RepoScope.ALL) == []


def test_a_repository_deeper_in_an_untracked_directory_is_found_once(repo):
    tree, root = repo
    _nested(root, "tools/inner")

    (found,) = StrayRepositoryGuard.diagnostics(tree, GitRunner(), scope=RepoScope.ALL)

    assert found.message.startswith("tools/inner holds a repository")


def test_a_worktree_is_named_with_git_worktree_remove(repo):
    tree, root = repo
    _git(root, "worktree", "add", "-q", "--detach", ".claude/worktrees/x")

    (found,) = StrayRepositoryGuard.diagnostics(tree, GitRunner(), scope=RepoScope.ALL)

    assert found.message == (
        ".claude/worktrees/x is a git worktree inside proj, and git add --all would record it as a gitlink. "
        "Run 'git worktree remove .claude/worktrees/x' in proj."
    )


def test_no_stage_reads_the_index_only(repo):
    tree, root = repo
    _nested(root, "inner")

    StrayRepositoryGuard.assert_no_stray_repository(
        tree, GitRunner(), operation_name="commit", scope=RepoScope.ALL, staging=False)
    with pytest.raises(GitSyncError, match="git add --all would record"):
        StrayRepositoryGuard.assert_no_stray_repository(
            tree, GitRunner(), operation_name="commit", scope=RepoScope.ALL, staging=True)


def test_a_gitlink_in_the_index_is_refused_with_git_rm_cached_even_without_staging(repo):
    tree, root = repo
    _nested(root, "inner")
    _git(root / "inner", "commit", "-q", "--allow-empty", "-m", "x")
    _git(root, "add", "inner")

    with pytest.raises(GitSyncError) as raised:
        StrayRepositoryGuard.assert_no_stray_repository(
            tree, GitRunner(), operation_name="commit", scope=RepoScope.ALL, staging=False)

    assert str(raised.value) == (
        "commit preflight failed: proj: inner is recorded as a repository (gitlink) in proj, but its .gitmodules "
        "does not declare it. Run 'git rm --cached inner' in proj, then ignore the path or remove the directory."
    )


def test_a_gitlink_at_a_path_the_cgs_declares_names_the_missing_gitignore_line(repo):
    tree, root = repo
    _nested(root, "inner")
    _git(root / "inner", "commit", "-q", "--allow-empty", "-m", "x")
    _git(root, "add", "inner")
    tree.repos["inner"] = SimpleNamespace(name="inner", absolute_path=root / "inner")

    (found,) = StrayRepositoryGuard.diagnostics(tree, GitRunner(), scope=RepoScope.ALL)

    assert "the .cgs declares it as a nested repository" in found.message
    assert "lacks the line '/inner/'" in found.message


def test_a_declared_submodule_is_no_finding(repo, tmp_path_factory):
    tree, root = repo
    source = tmp_path_factory.mktemp("sub")
    _git(source, "init", "-q", "-b", "main")
    _git(source, "commit", "-q", "--allow-empty", "-m", "x")
    _git(root, "submodule", "add", "-q", source.as_posix(), "vendor/sub")

    assert StrayRepositoryGuard.diagnostics(tree, GitRunner(), scope=RepoScope.ALL) == []


def test_status_lines_name_the_repository_and_the_path(repo):
    tree, root = repo
    _nested(root, "inner")
    client = SimpleNamespace(get_dependency_registry=lambda: tree, git_runner=GitRunner())

    (line,) = StrayRepositoryGuard.status_lines(client)

    assert line.startswith("warning: stray repository in proj: inner holds a repository")


def test_status_lines_are_empty_when_the_guard_cannot_answer():
    def broken():
        raise GitSyncError("no tree")

    client = SimpleNamespace(get_dependency_registry=broken, git_runner=None)

    assert StrayRepositoryGuard.status_lines(client) == []
