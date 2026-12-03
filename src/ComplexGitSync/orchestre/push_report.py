"""push_report — what a push logs and says: one event per repository, a true count, the pending-record note.

Ring: 3
Contract: log one ``push_repo`` run-log event per push outcome, count only the repositories whose remote
    moved, record the outcomes a ``PushNotComplete`` carries, and word the note about self-history records
    that exist only in this Operating Space.
Imports: git_tree, outcome, pending_self_history, push_outcome
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from ..errors import GitSyncError
from ..tree.git_tree import ROOT_REPO_ID
from ..tree.memory.pending_self_history import PendingSelfHistory
from ..tree.operations.outcome import RepoOutcome
from ..tree.operations.push_outcome import PushNotComplete

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .client import ComplexGitSyncClient


class PushReport:
    """The run-log side of ``push``, so the count and the events cannot disagree."""

    @staticmethod
    def record(client: ComplexGitSyncClient, outcomes: Sequence[RepoOutcome]) -> int:
        """Log one ``push_repo`` event per outcome and ``push_end`` with the repositories whose remote moved."""
        for outcome in outcomes:
            client._log_event(
                "push_repo",
                repo=outcome.name,
                branch=getattr(outcome, "branch", None),
                remote=getattr(outcome, "remote", "origin"),
                result=getattr(outcome, "result", "pushed" if outcome.acted else "up-to-date"),
                reason=getattr(outcome, "reason", ""),
            )
        pushed = sum(1 for outcome in outcomes if outcome.acted)  # a PushOutcome acts exactly when its result is "pushed"
        client._log_event("push_end", pushed=pushed)
        return pushed

    @staticmethod
    def on_error(client: ComplexGitSyncClient, exc: GitSyncError) -> None:
        """A run that ended in ``PushNotComplete`` keeps its outcomes and logs them; any other error is left alone."""
        if isinstance(exc, PushNotComplete):
            client.last_write_outcomes = exc.outcomes
            PushReport.record(client, exc.outcomes)

    @staticmethod
    def pending_note(client: ComplexGitSyncClient) -> str | None:
        """``PendingSelfHistory.note`` of this workspace: records that exist only here, or ``None``."""
        root = client.get_dependency_registry().get(ROOT_REPO_ID)
        return PendingSelfHistory(root.absolute_path / ".cgitsync").note()


__all__ = ["PushReport"]
