"""CommitIntegrity C1-C3: ``commit`` and ``release freeze`` refuse a repository nested in another that no ``.gitmodules`` declares.

Real repositories on local bare remotes: a root and one nested repository the ``.cgs`` declares, which cgitsync keeps out
of the root through ``.gitignore``. A refusal stages nothing and commits nothing in any repository, and ``--human`` does
not skip it.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from ComplexGitSync import ComplexGitSyncClient
from ComplexGitSync.errors import GitSyncError
from ComplexGitSync.orchestre.installer import Installer
from ComplexGitSync.tree.settings import UseCase

ENV = ("-c", "user.email=t@example.test", "-c", "user.name=Tester", "-c", "protocol.file.allow=always")


@pytest.fixture(autouse=True)
def _identity(monkeypatch):
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "Tester")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "t@example.test")


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *ENV, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _seed(tmp_path: Path, name: str) -> Path:
    remote = tmp_path / f"{name}-remote.git"
    _git(tmp_path, "init", "--bare", "-b", "main", remote.as_posix())
    seed = tmp_path / f"{name}-seed"
    seed.mkdir()
    _git(seed, "init", "-b", "main")
    (seed / "README.md").write_text(f"{name}\n", encoding="utf-8")
    _git(seed, "add", "README.md")
    _git(seed, "commit", "-m", "initial")
    _git(seed, "remote", "add", "origin", remote.as_posix())
    _git(seed, "push", "origin", "main")
    return remote


@pytest.fixture
def tree(tmp_path, monkeypatch):
    remotes = {"root": _seed(tmp_path, "root"), "inner": _seed(tmp_path, "inner")}
    cgs = tmp_path / "stray.cgs"
    cgs.write_text(
        """
project = { name = "stray", default_branch = "main" }
repos = [
    { repository = "github:owner/root", relative_path = ".", nested_config = "disabled" },
    { repository = "github:owner/inner", relative_path = "inner", nested_config = "disabled" },
]
""".lstrip(),
        encoding="utf-8",
    )
    monkeypatch.setattr(Installer, "_use_case_of", lambda self, cgshome: UseCase.STANDALONE)
    client = ComplexGitSyncClient()
    monkeypatch.setattr(client, "_build_remote_url", lambda entry: str(remotes[entry.project_name]))
    client.bootstrap(cgs, "stray", cgs_path=tmp_path / "one")
    root = tmp_path / "one" / "stray"
    client.branch("main")
    client.checkout("main")
    return client, root, root / "inner"


def _heads(*repos: Path) -> tuple[str, ...]:
    return tuple(_git(repo, "rev-parse", "HEAD") for repo in repos)


def _add_worktree(root: Path) -> None:
    _git(root, "worktree", "add", "-q", "--detach", ".claude/worktrees/x")


def test_a_worktree_inside_the_root_is_refused_before_staging_and_nothing_is_staged(tree):
    client, root, inner = tree
    _add_worktree(root)
    (root / "code.txt").write_text("a change\n", encoding="utf-8")
    (inner / "other.txt").write_text("a change\n", encoding="utf-8")
    before = _heads(root, inner)

    with pytest.raises(GitSyncError, match=r"stray: .*\.claude/worktrees/x.*git worktree remove \.claude/worktrees/x"):
        client.commit("a change")

    assert _heads(root, inner) == before
    assert _git(root, "diff", "--cached", "--name-only") == ""
    assert _git(inner, "diff", "--cached", "--name-only") == ""


def test_a_gitlink_staged_by_hand_is_refused_with_no_stage_naming_git_rm_cached(tree):
    client, root, _ = tree
    _add_worktree(root)
    _git(root, "add", "-f", ".claude/worktrees/x")

    with pytest.raises(GitSyncError, match=r"git rm --cached \.claude/worktrees/x"):
        client.commit("a gitlink", stage_all=False)


def test_human_does_not_skip_the_guard(tree):
    client, root, _ = tree
    _add_worktree(root)
    _git(root, "add", "-f", ".claude/worktrees/x")

    with pytest.raises(GitSyncError, match=r"git rm --cached"):
        client.commit("a gitlink", stage_all=False, human="the owner")


def test_a_release_freeze_is_refused_before_its_first_commit(tree):
    client, root, inner = tree
    _add_worktree(root)
    (inner / "other.txt").write_text("a change\n", encoding="utf-8")
    before = _heads(root, inner)

    with pytest.raises(GitSyncError, match=r"add preflight failed: .*git worktree remove \.claude/worktrees/x"):
        client.freeze_release("a release")

    # The release runs ``add`` first, which refuses before staging: nothing is staged and nothing is committed.
    assert _heads(root, inner) == before
    assert _git(root, "diff", "--cached", "--name-only") == ""
    assert _git(inner, "diff", "--cached", "--name-only") == ""


def test_add_is_refused_by_name_and_stages_nothing(tree):
    client, root, inner = tree
    _add_worktree(root)
    (inner / "other.txt").write_text("a change\n", encoding="utf-8")

    with pytest.raises(GitSyncError, match=r"add preflight failed: .*git worktree remove \.claude/worktrees/x"):
        client.add()

    assert _git(root, "diff", "--cached", "--name-only") == ""
    assert _git(inner, "diff", "--cached", "--name-only") == ""


def test_a_declared_submodule_commits_as_before(tree, tmp_path):
    client, root, _ = tree
    sub = _seed(tmp_path, "sub")
    _git(root, "submodule", "add", sub.as_posix(), "vendor/sub")
    before = _heads(root)

    client.commit("a submodule")

    assert _heads(root) != before
    assert "160000" in _git(root, "ls-tree", "HEAD", "vendor/sub")


def test_a_tree_whose_nested_repositories_are_ignored_is_unchanged(tree):
    client, root, inner = tree
    (root / "code.txt").write_text("a change\n", encoding="utf-8")
    before = _heads(inner)

    client.commit("a change")

    assert _git(root, "ls-files", "inner") == ""
    assert _heads(inner) == before


def test_a_declared_repository_whose_gitignore_line_is_missing_is_refused_naming_the_line(tree):
    client, root, _ = tree
    (root / ".gitignore").write_text("", encoding="utf-8")
    _git(root, "add", "-f", "inner")

    with pytest.raises(GitSyncError, match=r"\.cgs declares it.*lacks the line '/inner/'"):
        client.commit("a gitlink", stage_all=False)
