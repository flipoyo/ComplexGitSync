"""branch_drift — a repository checked out on another branch than its snapshot records.

Ring: 2 (reads live branches through an injected GitRunner-shaped object)
Contract: given a WorkingGitTree and a runner, name each repository whose checked-out
    branch is not the branch the snapshot records, mark it ``SyncState.BRANCH_DRIFT``,
    and refuse a write command while any exists. The one place that reads drift;
    no command reads it any other way.
Imports: errors, git_repo, git_tree, git_tree_branch

Why this module exists
----------------------
A hand ``git checkout`` in every repository left ``status`` showing the tree
``[ALIGNED]`` on branches none of it was on, and ``push`` counting repositories
it never moved (PairGateOwnerBypass, P5 and P7). Alignment compared the commit;
this compares the branch. The branch is read through
``GitTreeBranches.observed``, which ``status`` already reads once per repository.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..errors import GitSyncError
from ..git_repo.git_branch import targets_tag
from ..git_repo.git_repo import RefKind, RepoScope, SyncState, WorkingRepo
from .git_tree import WorkingGitTree, iter_tree_leaf_first
from .git_tree_branch import GitTreeBranches

if TYPE_CHECKING:
    from ..orchestre import GitRunner


@dataclass(frozen=True, slots=True)
class Drift:
    """One repository not on the branch its snapshot records.

    *live* is ``None`` when the repository is detached; *commit* is its live
    ``HEAD``; *live_on_remote* says the remote-tracking ref of *live* exists.
    """

    repo: WorkingRepo
    recorded: str
    live: str | None
    commit: str | None
    live_on_remote: bool


class BranchDrift:
    """Branch drift of a tree: found, marked, described, refused."""

    @staticmethod
    def nodes(
        tree: WorkingGitTree,
        git_runner: GitRunner,
        *,
        scope: RepoScope = RepoScope.ALL,
        ignore_unreadable: bool = False,
    ) -> list[Drift]:
        """Every repository of *scope* off its recorded branch, leaf-first."""
        branches = GitTreeBranches(tree, git_runner)
        return BranchDrift.from_branches(tree, branches, git_runner, scope=scope, ignore_unreadable=ignore_unreadable)

    @staticmethod
    def from_branches(
        tree: WorkingGitTree,
        branches: GitTreeBranches,
        git_runner: GitRunner,
        *,
        scope: RepoScope = RepoScope.ALL,
        ignore_unreadable: bool = False,
    ) -> list[Drift]:
        """:meth:`nodes` over a :class:`GitTreeBranches` a command already holds, so no branch is read twice."""
        found: list[Drift] = []
        for repo in iter_tree_leaf_first(tree, scope):
            recorded = repo.resolved_ref_name
            if targets_tag(repo) or repo.resolved_ref_kind is not RefKind.BRANCH or not recorded or not repo.absolute_path.is_dir():
                continue
            try:
                live = branches.observed(repo)
            except GitSyncError:
                if ignore_unreadable:
                    continue
                raise
            if live == recorded:
                continue
            found.append(Drift(repo, recorded, live, *BranchDrift._facts(git_runner, repo, live)))
        return found

    @staticmethod
    def _facts(runner: GitRunner, repo: WorkingRepo, live: str | None) -> tuple[str | None, bool]:
        """The live ``HEAD`` and whether *live* is on the remote: read for a drifted repository only."""
        try:
            commit = runner.rev_parse_head(repo.absolute_path)
        except GitSyncError:
            commit = None
        if live is None:
            return commit, False
        try:
            remote = repo.remote_name or "origin"
            return commit, runner.ref_sha(repo.absolute_path, f"refs/remotes/{remote}/{live}") is not None
        except GitSyncError:
            return commit, False

    @staticmethod
    def annotate(
        tree: WorkingGitTree,
        branches: GitTreeBranches,
        git_runner: GitRunner,
        entries: list[WorkingRepo],
        rows: list[tuple[str, ...]],
    ) -> list[tuple[str, ...]]:
        """*rows* of ``status`` (one per entry, SYNC at index 6) with ``[BRANCH-DRIFT] <describe>`` on a drifted node.

        Marks the tree as well, from the branches ``status`` already read.
        """
        drifts = BranchDrift.from_branches(tree, branches, git_runner, ignore_unreadable=True)
        BranchDrift.mark(tree, drifts)
        text = {drift.repo.repo_id: BranchDrift.describe(drift) for drift in drifts}
        return [
            (*row[:6], f"{row[6]} [BRANCH-DRIFT] {text[entry.repo_id]}", *row[7:]) if entry.repo_id in text else row
            for entry, row in zip(entries, rows, strict=True)
        ]

    @staticmethod
    def mark(tree: WorkingGitTree, drifts: list[Drift]) -> None:
        """Set ``BRANCH_DRIFT`` on each drifted repository, free one that no longer drifts, and recompute the tree."""
        drifted = {drift.repo.repo_id for drift in drifts}
        for repo in tree.repos.values():
            if repo.repo_id in drifted:
                repo.sync_state = SyncState.BRANCH_DRIFT
            elif repo.sync_state is SyncState.BRANCH_DRIFT:
                repo.sync_state = SyncState.ALIGNED
        tree.recompute_tree_state()

    @staticmethod
    def describe(drift: Drift) -> str:
        """``br=<recorded>, checked out <live>``, the text a ``[BRANCH-DRIFT]`` row carries."""
        live = drift.live if drift.live is not None else f"(detached at {(drift.commit or '')[:7]})"
        return f"br={drift.recorded}, checked out {live}"

    @staticmethod
    def refuse(drifts: list[Drift], command: str) -> None:
        """Raise the refusal of *command* naming each drifted repository; nothing when there is none."""
        if not drifts:
            return
        lines = [f"{command} refused, nothing was touched: these repositories are not on the branch the snapshot records:"]
        lines.extend(f"  - {drift.repo.name} ({drift.repo.relative_path}): {BranchDrift.describe(drift)}" for drift in drifts)
        lines.append(
            "A branch was changed outside cgitsync. Take the live branches back with 'cgitsync branch adopt' "
            "('--apply' writes it), or check the recorded ones out again with 'cgitsync checkout <branch>'."
        )
        raise GitSyncError("\n".join(lines))

    @staticmethod
    def guard(tree: WorkingGitTree, git_runner: GitRunner, command: str) -> None:
        """The one call a write command makes, before anything touches a repository."""
        drifts = BranchDrift.nodes(tree, git_runner)
        BranchDrift.mark(tree, drifts)
        BranchDrift.refuse(drifts, command)


__all__ = ["BranchDrift", "Drift"]
