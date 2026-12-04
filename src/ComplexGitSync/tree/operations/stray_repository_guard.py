"""stray_repository_guard — Refuse a commit that would record a repository nested in another that no .gitmodules declares.

Ring: 2
Contract: reads, per repository in scope, the index entries of mode 160000 (a gitlink) whose path its own
    ``.gitmodules`` does not declare and, when everything is about to be staged, the untracked, not-ignored
    directories holding a ``.git`` (a worktree included), which ``git add --all`` would turn into a gitlink. Reports
    one blocking diagnostic per path, naming the repository, the path and the command that settles it, never a
    bypass. A repository the ``.cgs`` declares is no exception: its gitlink means its ``.gitignore`` line is missing.
    Reads git only through ``git_runner._query``; when Git cannot answer, it refuses. Writes nothing.
Imports: errors, git_repo, git_tree, orchestre, preflight
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...errors import GitSyncError
from ...git_repo.git_repo import RepoScope
from ..git_tree import WorkingGitTree, iter_tree_leaf_first
from .preflight import Preflight, PreflightDiagnostic, PreflightSeverity

if TYPE_CHECKING:
    from ...orchestre import GitRunner


class StrayRepositoryGuard:
    """The stray-repository check, before anything is staged or committed (CommitIntegrity C1)."""

    _GITLINK = "160000"

    @staticmethod
    def assert_no_stray_repository(
        tree: WorkingGitTree,
        git_runner: GitRunner,
        *,
        operation_name: str,
        scope: RepoScope = RepoScope.ALL,
        staging: bool,
    ) -> None:
        """Raise when a commit would record a stray repository; nothing is staged when one is refused.

        With *staging* (the command is about to run ``git add --all``) an untracked repository is a finding too;
        without it (``--no-stage``) only the index is read. There is no option that skips the check.
        """
        blocking = StrayRepositoryGuard._findings(tree, git_runner, scope=scope, staging=staging)
        if blocking:
            raise GitSyncError(Preflight._format_preflight_error(operation_name, blocking, []))

    @staticmethod
    def diagnostics(
        tree: WorkingGitTree, git_runner: GitRunner, *, scope: RepoScope,
    ) -> list[PreflightDiagnostic]:
        """One blocking diagnostic per stray path: what a full commit would refuse."""
        return StrayRepositoryGuard._findings(tree, git_runner, scope=scope, staging=True)

    @staticmethod
    def status_lines(client: Any) -> list[str]:
        """``status``'s warning line per finding; none when Git cannot answer. Never counts as an error (CD3)."""
        try:
            found = StrayRepositoryGuard.diagnostics(
                client.get_dependency_registry(), client.git_runner, scope=RepoScope.ALL)
        except GitSyncError:
            return []
        return [f"warning: stray repository in {item.repo_name}: {item.message}" for item in found]

    @staticmethod
    def _findings(
        tree: WorkingGitTree, git_runner: GitRunner, *, scope: RepoScope, staging: bool,
    ) -> list[PreflightDiagnostic]:
        declared_by_cgs = {Path(repo.absolute_path).resolve() for repo in tree.repos.values()}
        found: list[PreflightDiagnostic] = []
        for repo in iter_tree_leaf_first(tree, scope):
            root = Path(repo.absolute_path)
            submodules = StrayRepositoryGuard._submodules(git_runner, root)
            gitlinks = StrayRepositoryGuard._gitlinks(git_runner, root)
            messages = [
                StrayRepositoryGuard._gitlink_message(
                    repo.name, path, (root / path).resolve() in declared_by_cgs)
                for path in gitlinks if path not in submodules
            ]
            if staging:
                messages += [
                    StrayRepositoryGuard._untracked_message(repo.name, path, worktree)
                    for path, worktree in StrayRepositoryGuard._untracked(git_runner, root, submodules, gitlinks)
                ]
            found += [PreflightDiagnostic(PreflightSeverity.BLOCKING_ERROR, repo.name, text) for text in messages]
        return found

    @staticmethod
    def _unreadable(root: Path) -> GitSyncError:
        """A check that could not read the repository refuses: it must never pass by failing."""
        return GitSyncError(
            f"could not read '{root}' to check it for nested repositories, so nothing was committed. "
            "Run 'git fsck' in that repository.")

    @staticmethod
    def _submodules(git_runner: GitRunner, root: Path) -> set[str]:
        """The paths the repository's own ``.gitmodules`` declares."""
        if not (root / ".gitmodules").is_file():
            return set()
        answer = git_runner._query("config", "--file", ".gitmodules", "--get-regexp", r"^submodule\..*\.path$", cwd=root)
        if answer.returncode not in (0, 1):
            raise StrayRepositoryGuard._unreadable(root)
        paths = set()
        for line in answer.stdout.splitlines():
            _, _, value = line.partition(" ")
            if value.strip():
                paths.add(value.strip().rstrip("/"))
        return paths

    @staticmethod
    def _gitlinks(git_runner: GitRunner, root: Path) -> list[str]:
        answer = git_runner._query("ls-files", "--stage", "-z", cwd=root)
        if answer.returncode != 0:
            raise StrayRepositoryGuard._unreadable(root)
        links = []
        for entry in answer.stdout.split("\0"):
            head, _, path = entry.partition("\t")
            if path and head.split(" ", 1)[0] == StrayRepositoryGuard._GITLINK:
                links.append(path)
        return links

    @staticmethod
    def _untracked(
        git_runner: GitRunner, root: Path, submodules: set[str], gitlinks: list[str],
    ) -> list[tuple[str, bool]]:
        """``(path, is a worktree)`` of each outermost untracked, not-ignored directory holding a ``.git``."""
        answer = git_runner._query("ls-files", "--others", "--exclude-standard", "--directory", "-z", cwd=root)
        if answer.returncode != 0:
            raise StrayRepositoryGuard._unreadable(root)
        found: list[tuple[str, bool]] = []
        for entry in answer.stdout.split("\0"):
            if not entry.endswith("/"):
                continue
            for path in StrayRepositoryGuard._nested(root, entry.rstrip("/")):
                if path in submodules or any(path.startswith(f"{link}/") for link in gitlinks):
                    continue
                if git_runner._query("check-ignore", "-q", "--", path, cwd=root).returncode == 0:
                    continue
                found.append((path, StrayRepositoryGuard._is_worktree(root / path / ".git")))
        return found

    @staticmethod
    def _nested(root: Path, start: str) -> list[str]:
        """The outermost directories at or under *start* that hold a ``.git``."""
        paths: list[str] = []
        for here, dirs, files in os.walk(root / start):
            if ".git" in dirs or ".git" in files:
                paths.append(Path(here).relative_to(root).as_posix())
                dirs[:] = []
            else:
                dirs.sort()
        return paths

    @staticmethod
    def _is_worktree(dot_git: Path) -> bool:
        """A linked worktree has a ``.git`` file pointing into a ``worktrees/`` directory."""
        if not dot_git.is_file():
            return False
        text = dot_git.read_text(encoding="utf-8", errors="replace").strip().replace("\\", "/")
        return text.startswith("gitdir:") and "/worktrees/" in text

    @staticmethod
    def _gitlink_message(repo: str, path: str, declared_by_cgs: bool) -> str:
        if declared_by_cgs:
            return (
                f"{path} is recorded as a repository (gitlink) in {repo}, but the .cgs declares it as a nested "
                f"repository: {repo}'s .gitignore lacks the line '/{path}/'. Run 'git rm --cached {path}' in "
                f"{repo}, then add '/{path}/' to its .gitignore."
            )
        return (
            f"{path} is recorded as a repository (gitlink) in {repo}, but its .gitmodules does not declare it. "
            f"Run 'git rm --cached {path}' in {repo}, then ignore the path or remove the directory."
        )

    @staticmethod
    def _untracked_message(repo: str, path: str, worktree: bool) -> str:
        if worktree:
            return (
                f"{path} is a git worktree inside {repo}, and git add --all would record it as a gitlink. "
                f"Run 'git worktree remove {path}' in {repo}."
            )
        return (
            f"{path} holds a repository that git add --all would record as a gitlink in {repo}. "
            f"Ignore it: add '/{path}/' to {repo}'s .gitignore; or move it out."
        )


__all__ = ["StrayRepositoryGuard"]
