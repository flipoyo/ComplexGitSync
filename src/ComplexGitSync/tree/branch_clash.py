"""branch_clash — one repository declared with two different ``default_branch`` values, refused by name (SharedMainBranch SD3).

Ring: 2
Contract: a nested ``.cgs`` that declares a repository the tree already holds at the same path, typing a ``default_branch``
    different from the one already typed for it, is refused before anything is cloned, naming the repository and both files.
    A value that is only the document's filled-in default is not typed.
Imports: git_repo, git_tree, git_tree_branch
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..git_repo.git_branch import DEFAULT_BRANCH, BranchSource
from .git_tree import ROOT_REPO_ID
from .git_tree_branch import GitTreeBranches

if TYPE_CHECKING:
    from pathlib import Path

    from .git_tree import WorkingGitTree

__all__ = ["BranchClash"]


class BranchClash:
    """Why a nested declaration of a held repository is refused, or ``None``."""

    @staticmethod
    def why(registry: WorkingGitTree, path: Path, repo: dict[str, Any], nested_default: str | None, nested_path: Path) -> str | None:
        held = next((e for e in registry.values() if e.absolute_path == path), None)
        root = registry.repos.get(ROOT_REPO_ID)
        typed_new = repo.get("default_branch")
        if held is None or root is None or not typed_new or typed_new == nested_default:
            return None
        resolution = GitTreeBranches(registry).target(held, root.default_branch or DEFAULT_BRANCH)
        typed_held = resolution.declared if resolution.source is BranchSource.REPO_DEFAULT else None
        if not typed_held or typed_held == typed_new:
            return None
        return (
            f"{held.name} at {path} is declared with two different default_branch values: {typed_held!r} in "
            f"{held.source_cgs_path} and {typed_new!r} in {nested_path}. Nothing was cloned. Keep one of them."
        )
