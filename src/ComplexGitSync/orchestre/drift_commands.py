"""drift_commands — the one place a write command asks about branch drift, and `branch adopt`.

Ring: 3
Contract: call ``BranchDrift.guard`` for a write command (the one call, made first, before anything
    touches a repository) and take the live branches back into the snapshot
    (``branch adopt``: a plan that changes nothing, ``--apply`` writes the ``.gts`` and the ledger
    entry). Runs no ``checkout``, ``merge`` or ``push``, and never asks whether the tree is READY.
Imports: branch_adopt, branch_drift, client
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..tree.branch_drift import BranchDrift
from ..tree.operations.branch_adopt import AdoptPlan, BranchAdopt

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .client import ComplexGitSyncClient


class DriftCommands:
    """Branch drift for the client: the guard of the write commands, and the take-back."""

    def __init__(self, client: ComplexGitSyncClient) -> None:
        self.client = client

    def guard(self, command: str) -> None:
        """Refuse *command*, touching nothing, when a repository is off the branch its snapshot records."""
        BranchDrift.guard(self.client.get_dependency_registry(), self.client.git_runner, command)

    def branch_adopt(self, *, apply: bool = False) -> AdoptPlan:
        """The plan to take the live branches back; with *apply*, record them in a new ``.gts`` and the ledger."""
        registry = self.client.get_dependency_registry()
        plan = BranchAdopt.plan(registry, self.client.git_runner)
        if apply:
            plan.apply(registry)
            self.client.write_gts_snapshot(command_origin="branch-adopt")
            self.client._log_event(
                "branch_adopt",
                source="working-tree",
                taken=[drift.repo.name for drift in plan.taken],
                refused=[row.drift.repo.name for row in plan.refused],
            )
        return plan


__all__ = ["DriftCommands"]
