"""data_commands — register the data backends, and ask each data remote at the end of an install.

Ring: 3
Contract: ``DataCommands`` registers ``dvc`` with the client's ``DataManager``
    by name and factory, so the backend is imported only when a repository
    declares it. At the end of ``bootstrap`` and ``initialise`` it runs
    ``configure`` and then the online ``inspect`` for every repository that
    declares data, and records one verdict each in ``client.data_reports``. No
    verdict stops an install: the Git tree is finished first (DvcBackend D3).
Imports: client, data_command, data_manager, data_result, git_crypt, git_tree
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from ..git_repo.git_crypt import GitCrypt
from ..tree.data_command import DataCommand, DataContext, DataPhase
from ..tree.data_result import DataResult, DataStatus
from ..tree.git_tree import iter_tree_leaf_first

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..tree.data_manager import DataBackend
    from .client import ComplexGitSyncClient


class DataCommands:
    """The client's data side: which backends exist, and what an install says about the data remotes."""

    def __init__(self, client: ComplexGitSyncClient) -> None:
        self.client = client
        client.orchestre.data_manager.register("dvc", self._dvc_backend)

    def _dvc_backend(self) -> DataBackend:
        from ..tree.dvc_backend import DvcBackend  # here, so a Git-only tree never imports it

        return DvcBackend(git=self.client.git_runner)

    def check_remotes(self, command: DataCommand) -> tuple[DataResult, ...]:
        """Add each missing remote setting, then ask each remote: ``bootstrap``'s and ``initialise``'s last step.

        A tree with no data repository asks nothing and builds no backend.
        """
        registry = self.client.get_dependency_registry()
        repos = [repo for repo in iter_tree_leaf_first(registry) if repo.data is not None]
        manager = self.client.orchestre.data_manager
        online = DataContext(offline=False)
        reports = []
        for repo in repos:
            configured = manager.dispatch(command, repo, online, phase=DataPhase.CONFIGURE)
            if configured.state is DataStatus.UNSUPPORTED:  # no backend: one answer says it, not two
                reports.append(configured)
                continue
            asked = manager.dispatch(command, repo, online, phase=DataPhase.INSPECT)
            if not configured.ok:  # what could not be set up outranks what the question then answered
                asked, configured = configured, asked
            reports.append(replace(asked, diagnostics=tuple(dict.fromkeys(
                (*configured.diagnostics, *asked.diagnostics)))))
        if any(report.state is DataStatus.REMOTE_UNAVAILABLE for report in reports):
            reports = self._with_locked_hint(reports)
        self.client.data_reports = tuple(reports)
        return self.client.data_reports

    def _with_locked_hint(self, reports: list[DataResult]) -> list[DataResult]:
        """An unreachable remote beside a locked git-crypt repository: its SSH snippet may be in there."""
        probe = GitCrypt(self.client.git_runner)
        locked = [repo.name for repo in iter_tree_leaf_first(self.client.get_dependency_registry())
                  if probe.state(repo.absolute_path) == GitCrypt.LOCKED]
        if not locked:
            return reports
        hint = f"if the SSH snippet is kept in {', '.join(locked)}, unlock {', '.join(locked)}"
        return [replace(report, diagnostics=(*report.diagnostics, hint))
                if report.state is DataStatus.REMOTE_UNAVAILABLE else report for report in reports]


__all__ = ["DataCommands"]
