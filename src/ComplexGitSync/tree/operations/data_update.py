"""data_update — Record the new version of a tracked output while ``add`` stages the tree.

Ring: 2
Contract: for ``add``, asks each data repository's backend, through
    ``DataManager``, which tracked outputs to update, runs the update before
    Git stages anything, and says what Git must stage. It never touches an
    input (private and not writable) and never starts tracking data. With
    paths, every refusal is found before the first update. With none, a
    repository that could not be updated is reported and staging goes on.
Imports: data_command, data_guard, data_manager, data_result, errors, git_repo, git_tree
"""

from __future__ import annotations

import warnings
from collections.abc import Sequence
from typing import TYPE_CHECKING

from ...errors import GitSyncError
from ...git_repo.git_repo import RepoScope, WorkingRepo
from ..data_command import DataCommand, DataContext, DataPhase
from ..data_result import DataPlan
from ..git_tree import WorkingGitTree
from .data_guard import DataGuard

if TYPE_CHECKING:
    from ..data_manager import DataManager


class DataUpdate:
    """The data half of ``add``."""

    def __init__(self, manager: DataManager) -> None:
        self.manager = manager

    def update_tree(self, tree: WorkingGitTree, *, scope: RepoScope) -> dict[str, tuple[str, ...]]:
        """Update every changed tracked output of the outputs in *scope*; notes by ``repo_id``."""
        notes: dict[str, tuple[str, ...]] = {}
        for repo in DataGuard.repos(tree, scope):
            if DataGuard.is_input(repo):
                continue
            done = self.manager.dispatch(DataCommand.ADD, repo, DataContext(), phase=DataPhase.PREPARE_STAGING)
            if done.ok:
                notes[repo.repo_id] = done.diagnostics
                continue
            said = f"data not updated: {DataGuard.said(done)}"
            notes[repo.repo_id] = (said,)
            warnings.warn(f"add: {repo.name}: {said}", stacklevel=2)
        return notes

    def update_paths(
        self, resolved: Sequence[tuple[WorkingRepo, str]],
    ) -> tuple[list[tuple[WorkingRepo, str]], dict[str, tuple[str, ...]]]:
        """Update the tracked outputs *resolved* names; what Git then stages, and the notes by ``repo_id``.

        A path the backend manages is replaced, for Git, by the pointer files
        of the output it belongs to; every other path is handed back as it
        came. Raises before anything is written when a path is refused.
        """
        grouped: dict[str, tuple[WorkingRepo, list[str]]] = {}
        for repo, path in resolved:
            if repo.data is not None:
                grouped.setdefault(repo.repo_id, (repo, []))[1].append(path)
        plans = self._planned(grouped)
        notes: dict[str, tuple[str, ...]] = {}
        for repo_id, (repo, plan) in plans.items():
            if not plan.paths or DataGuard.is_input(repo):
                continue
            context = DataContext(paths=tuple(grouped[repo_id][1]))
            done = self.manager.dispatch(DataCommand.ADD, repo, context, phase=DataPhase.PREPARE_STAGING)
            if not done.ok:
                raise GitSyncError(f"add stopped at {repo.name}: its data was not updated: {DataGuard.said(done)}")
            notes[repo_id] = done.diagnostics
        staged = [(repo, path) for repo, path in resolved
                  if repo.repo_id not in plans or path not in plans[repo.repo_id][1].owned]
        for repo, plan in plans.values():
            held = {path for other, path in staged if other.repo_id == repo.repo_id}
            staged.extend((repo, path) for path in plan.metadata
                          if path not in held and (repo.absolute_path / path).is_file())
        return staged, notes

    def _planned(
        self, grouped: dict[str, tuple[WorkingRepo, list[str]]],
    ) -> dict[str, tuple[WorkingRepo, DataPlan]]:
        """One plan per data repository named; raises, listing every refused path, before anything is written."""
        plans: dict[str, tuple[WorkingRepo, DataPlan]] = {}
        refused: list[str] = []
        for repo_id, (repo, paths) in grouped.items():
            planned = self.manager.plan(DataCommand.ADD, repo, DataContext(paths=tuple(paths)))
            if planned.plan is None:
                refused.append(f"{repo.name}: {DataGuard.said(planned)}")
                continue
            refused.extend(f"{repo.name}: {why}" for why in planned.plan.refused)
            if DataGuard.is_input(repo) and planned.plan.owned:
                refused.append(
                    f"{repo.name}: {', '.join(planned.plan.owned)} is data of an input (private and not "
                    "writable), which cgitsync never adds")
            plans[repo_id] = (repo, planned.plan)
        if refused:
            raise GitSyncError("add refused; nothing was added or staged:\n  " + "\n  ".join(refused))
        return plans


__all__ = ["DataUpdate"]
