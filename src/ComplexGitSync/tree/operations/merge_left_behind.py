"""merge_left_behind — the private/local repositories a plain ``merge --into`` leaves on their source line.

Ring: 2
Contract: name the private/local repositories whose own ``merge --into`` would act, and word the one line that says so;
    reads nothing but what the caller's status function reads, writes nothing.
Imports: git_repo, git_tree
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from ...git_repo.git_repo import RepoScope
from ..git_tree import iter_tree_leaf_first

if TYPE_CHECKING:
    from ...git_repo.git_repo import WorkingRepo
    from ..git_tree import WorkingGitTree

__all__ = ["LeftBehind"]


class LeftBehind:
    """What a plain ``merge --into`` leaves behind, and the line that says so (D4)."""

    @staticmethod
    def names(tree: WorkingGitTree, acts: Callable[[WorkingRepo], bool]) -> tuple[str, ...]:
        """The ``name`` of each private/local repository for which *acts* is true, leaf-first."""
        return tuple(repo.name for repo in iter_tree_leaf_first(tree, RepoScope.PRIVATE) if acts(repo))

    @staticmethod
    def note(names: Sequence[str], source_branch: str, target_branch: str) -> str:
        """The one line a plain ``merge --into`` prints when *names* stay on their *source_branch* line."""
        return (
            f"note: private/local repositories still on their {source_branch} line: {', '.join(names)}. "
            f"Finish them with: cgitsync merge {source_branch} --into {target_branch} --private "
            "(or pass --all next time)."
        )
