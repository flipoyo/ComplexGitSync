"""old_main_line — the old line of ``main`` in a shared repository, reported and never touched (SharedMainBranch S5).

Ring: 2 (reads branches through the runner; writes nothing)
Contract: before 9.0.0 a shared repository of project ``P`` on ``main`` was put on a branch named ``P``. From 9.0.0 it is on
    its own ``main``. A repository that still holds a local branch ``P`` with commits its ``main`` lacks is named, with the
    ``git`` command that would bring them in. Nothing is renamed, deleted, merged or pushed.
Imports: git_repo, git_tree, git_tree_branch
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..git_repo.git_branch import DEFAULT_BRANCH
from .git_tree import iter_tree
from .git_tree_branch import GitTreeBranches

if TYPE_CHECKING:
    from ..orchestre import GitRunner
    from .git_tree import WorkingGitTree

__all__ = ["OldMainLine"]


class OldMainLine:
    """The shared repositories that hold commits on the old line of ``main``."""

    @staticmethod
    def lines(tree: WorkingGitTree, git_runner: GitRunner) -> list[str]:
        """One sentence per shared repository holding commits on ``<project>`` that its ``main`` lacks, with the command to bring them in."""
        branches = GitTreeBranches(tree, git_runner)
        project = branches.project_name
        found: list[str] = []
        for repo in iter_tree(tree):
            path = repo.absolute_path
            if not project or path is None or not path.is_dir() or not branches.guest(repo):
                continue
            if not (git_runner.local_branch_exists(path, project) and git_runner.local_branch_exists(path, DEFAULT_BRANCH)):
                continue
            ahead = git_runner.exclusive_commits(path, project, [DEFAULT_BRANCH])
            if ahead:
                found.append(
                    f"{repo.name} holds {len(ahead)} commit{'s' if len(ahead) > 1 else ''} on {project!r}, the old line of main "
                    f"before 9.0.0, that its main lacks. Nothing was touched. To bring them in: "
                    f"git -C {path} checkout {DEFAULT_BRANCH} && git -C {path} merge {project}"
                )
        return found
