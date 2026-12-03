"""merge_note — the line a plain ``merge --into`` prints about private/local repositories it leaves behind.

Ring: 3
Contract: when a ``merge --into`` run does not hold the private/local repositories (neither ``--private``
    nor ``--all``) and some of them would still act, word the one note that names them and the command that
    finishes them. Reads, writes nothing.
Imports: operations
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..tree.operations import MergeOperation

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .client import ComplexGitSyncClient


class MergeNote:
    """D4: say what a plain ``merge --into`` leaves on its source line."""

    @staticmethod
    def for_run(
        client: ComplexGitSyncClient,
        source_branch: str,
        target_branch: str,
        *,
        private: bool = False,
        all_writable: bool = False,
    ) -> str | None:
        """The note, or ``None`` when the run's scope holds the private/local repositories or none is left behind."""
        if private or all_writable:
            return None
        names = MergeOperation.left_behind(
            client.get_dependency_registry(), client.git_runner, source_branch, target_branch
        )
        return MergeOperation.left_behind_note(names, source_branch, target_branch) if names else None


__all__ = ["MergeNote"]
