"""branch_adopt — take the live branches back: move the snapshot to the working tree, never the reverse.

Ring: 2
Contract: ``BranchAdopt.plan`` reads every drifted repository through ``BranchDrift.nodes`` and says, per node, whether
    its live branch can be adopted; ``AdoptPlan.apply`` sets each taken node's recorded branch to its live one in
    memory. Runs no ``checkout``, ``merge`` or ``push``, and neither asserts READY nor calls the drift guard, because
    it must work on the very tree the guard refuses.
Imports: branch_drift, git_repo, git_tree, orchestre
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ...git_repo.git_repo import RefKind, RepoScope, SyncState
from ..branch_drift import BranchDrift, Drift

if TYPE_CHECKING:
    from ...orchestre import GitRunner
    from ..git_tree import WorkingGitTree

__all__ = ["AdoptPlan", "AdoptRow", "BranchAdopt"]


@dataclass(frozen=True)
class AdoptRow:
    """One drifted node: whether its live branch is taken, and why not when it is not."""

    drift: Drift
    taken: bool
    reason: str = ""


@dataclass(frozen=True)
class AdoptPlan:
    """What ``branch adopt`` would change, node by node."""

    rows: tuple[AdoptRow, ...]

    @property
    def taken(self) -> tuple[Drift, ...]:
        """The drifts whose live branch becomes the recorded one."""
        return tuple(row.drift for row in self.rows if row.taken)

    @property
    def refused(self) -> tuple[AdoptRow, ...]:
        """The rows that cannot be explained and are not taken."""
        return tuple(row for row in self.rows if not row.taken)

    def apply(self, tree: WorkingGitTree) -> int:
        """Record each taken node's live branch; returns the number of nodes changed. Runs no Git."""
        changed = 0
        for drift in self.taken:
            repo = tree.get(drift.repo.repo_id)
            repo.current_ref_kind = repo.resolved_ref_kind = RefKind.BRANCH
            repo.current_ref_name = repo.resolved_ref_name = drift.live
            repo.commit_sha = drift.commit
            repo.sync_state = SyncState.ALIGNED
            changed += 1
        tree.recompute_tree_state()
        return changed


class BranchAdopt:
    """Plans the take-back of the branches checked out by hand."""

    @staticmethod
    def plan(
        tree: WorkingGitTree,
        git_runner: GitRunner,
        *,
        scope: RepoScope = RepoScope.ALL,
    ) -> AdoptPlan:
        """Read the drifts and sort them into taken and refused rows; changes nothing."""
        rows = []
        for drift in BranchDrift.nodes(tree, git_runner, scope=scope):
            if drift.live is None:
                rows.append(AdoptRow(drift, False, "detached HEAD"))
            elif not drift.live_on_remote:
                rows.append(AdoptRow(drift, False, f"branch '{drift.live}' is not on the remote"))
            else:
                rows.append(AdoptRow(drift, True))
        return AdoptPlan(tuple(rows))
