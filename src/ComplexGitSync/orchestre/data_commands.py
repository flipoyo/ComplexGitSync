"""data_commands — register the data backends, and run each command's data steps around Git.

Ring: 3
Contract: ``DataCommands`` registers ``dvc`` with the client's ``DataManager``
    by name and factory, so the backend is imported only when a repository
    declares it, and hands the tree operations their ``DataGuard`` and
    ``DataUpdate``. It reports local data changes before ``initialise`` or
    ``pull`` moves Git, and fetches the data after Git has settled. An install
    from a ``.cgs`` records one verdict per data repository and goes on
    whatever it says (DvcBackend D3). A ``pull`` or a restore that cannot fetch
    raises ``DataNotReadyError`` naming the command to run next; Git is never
    rolled back. It also holds the data steps a ``release freeze`` takes, and
    the data words ``status`` shows. A tree with no data repository asks
    nothing and builds no backend.
Imports: client, data_command, data_manager, data_result, data_spec, errors, git_crypt, git_probes, git_repo, git_tree, gts_document, operating_space, operations, states
"""

from __future__ import annotations

import warnings
from collections.abc import Collection, Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from ..errors import DataNotReadyError
from ..git_repo.data_spec import DataSpec
from ..git_repo.git_crypt import GitCrypt
from ..git_repo.git_repo import RepoScope, WorkingRepo
from ..operating_space.operating_space import OperatingSpace
from ..tree.data_command import DataCommand, DataContext, DataPhase
from ..tree.data_result import DataResult, DataStatus
from ..tree.git_tree import ROOT_REPO_ID, iter_tree_leaf_first
from ..tree.gts_document import GtsDocument
from ..tree.memory.states import MemoryStates
from ..tree.operations import DataGuard, DataUpdate
from .git_probes import GitProbes

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..tree.data_manager import DataBackend
    from .client import ComplexGitSyncClient


class DataCommands:
    """The client's data side: which backends exist, and what each command asks of them around Git."""

    def __init__(self, client: ComplexGitSyncClient) -> None:
        self.client = client
        client.orchestre.data_manager.register("dvc", self._dvc_backend)

    def _dvc_backend(self) -> DataBackend:
        from ..tree.dvc_backend import DvcBackend  # here, so a Git-only tree never imports it

        return DvcBackend(git=self.client.git_runner)

    @property
    def guard(self) -> DataGuard:
        """The checks and the publication of ``push`` and ``release freeze``."""
        return DataGuard(self.client.orchestre.data_manager)

    @property
    def update(self) -> DataUpdate:
        """The data half of ``add``."""
        return DataUpdate(self.client.orchestre.data_manager)

    def holds_data(self) -> bool:
        """Whether any repository of the loaded tree declares data."""
        return bool(DataGuard.repos(self.client.get_dependency_registry()))

    # -- around a command that moves Git ------------------------------------------------

    def before_change(self, command: DataCommand) -> None:
        """Warn, by name, of data that is not saved or cannot be checked, before Git moves. Blocks nothing."""
        manager = self.client.orchestre.data_manager
        for repo in DataGuard.repos(self.client.get_dependency_registry()):
            if not (Path(repo.absolute_path) / ".git").exists():
                continue  # not cloned yet: there is nothing to lose
            context = DataContext(destructive=command.destructive)
            found = manager.dispatch(command, repo, context, phase=DataPhase.PRE_GIT_CHANGE)
            if not found.ok:
                warnings.warn(
                    f"{command.value}: {repo.name}: its data is not saved or could not be checked before "
                    f"Git moves: {DataGuard.said(found)}", stacklevel=2)

    def fetch(
        self, command: DataCommand, *, restore: str | None = None, scope: RepoScope = RepoScope.ALL,
        names: Collection[str] | None = None,
    ) -> tuple[DataResult, ...]:
        """Fetch the data of the final revision, once Git has settled; raise when any of it is missing.

        *restore* names the release or State being restored, which the hint
        then asks to load again. *names* limits the repositories to those a
        restore recorded.
        """
        repos = [repo for repo in DataGuard.repos(self.client.get_dependency_registry(), scope)
                 if names is None or repo.name in names]
        reports = tuple(self._fetch_one(command, repo)[1] for repo in repos)
        self.client.data_reports = reports
        self._require_ready(command, reports, restore)
        return reports

    def check_remotes(self, command: DataCommand, *, restore: str | None = None) -> tuple[DataResult, ...]:
        """An install's last step: add missing remote settings, fetch the data, ask each remote.

        One verdict per data repository, kept in ``client.data_reports``. Only
        a restore (*restore*, the State being loaded) fails on missing data.
        """
        manager = self.client.orchestre.data_manager
        reports, fetches = [], []
        for repo in DataGuard.repos(self.client.get_dependency_registry()):
            configured, fetched = self._fetch_one(command, repo)
            fetches.append(fetched)
            if configured.state is DataStatus.UNSUPPORTED:  # no backend: one answer says it, not two
                reports.append(configured)
                continue
            asked = manager.dispatch(command, repo, DataContext(offline=False), phase=DataPhase.INSPECT)
            reports.append(self._verdict(configured, fetched, asked))
        if any(report.state is DataStatus.REMOTE_UNAVAILABLE for report in reports):
            reports = self._with_locked_hint(reports)
        self.client.data_reports = tuple(reports)
        if restore is not None:
            self._require_ready(command, fetches, restore)
        return self.client.data_reports

    def adopt_declarations(self, document: GtsDocument, names: Collection[str]) -> None:
        """Give each repository of *names* the data the restored State declares for it: the ``.gts`` prevails.

        Without it, a tree loaded before the declaration existed would restore
        the commits and never ask for their data. A repository the State
        records no data for keeps what the tree declares.
        """
        recorded = {str(state["name"]): DataSpec.from_entry(state)
                    for state in document.repo_states if DataSpec.KEY in state and state["name"] in names}
        for repo in self.client.get_dependency_registry().values():
            if repo.name in recorded:
                repo.data = recorded[repo.name]

    def keep_restored_state(self, snapshot_path: Path, tree_root: Path) -> str:
        """The name of the State a restore reads, kept in the workspace so it can be loaded again by it."""
        document = GtsDocument.from_toml(snapshot_path)
        name = document.ensure_snapshot_hash()
        if any("data" in state for state in document.repo_states):
            MemoryStates(tree_root / ".cgitsync").write(name, document.to_toml)
        return name

    # -- release freeze -------------------------------------------------------------------

    def before_freeze(self) -> None:
        """Before the freeze writes anything: no changed data, and every data remote usable."""
        registry = self.client.get_dependency_registry()
        self.guard.assert_unchanged(registry, DataCommand.RELEASE_FREEZE)
        self.guard.assert_available(registry)

    def settle_freeze(self, tag: str, message: str, *, stage_all: bool) -> frozenset[str]:
        """Make the freeze's commits, then publish and verify their data, before any Git push or tag.

        Changed data is asked again first, for what the pull may have brought.
        Returns the ``repo_id`` of each repository whose branch the tagging
        step still has to push (RD8).
        """
        registry = self.client.get_dependency_registry()
        self.guard.assert_unchanged(
            registry, DataCommand.RELEASE_FREEZE,
            done="the commits this freeze made are kept; nothing was published, tagged or pushed")
        scope = GitProbes.scope_for(registry, private=False, command="freeze", default=RepoScope.WRITABLE)
        unpushed = OperatingSpace(registry).commit_release(
            self.client.git_runner, tag, message=message, stage_all=stage_all, scope=scope)
        self.guard.publish_for_release(registry, self.client.git_runner, scope=scope)
        return unpushed

    # -- status ----------------------------------------------------------------------------

    def status_states(self, repos: Sequence[WorkingRepo]) -> tuple[str | None, ...]:
        """One word per repository of *repos*, asked offline; ``None`` for a Git-only one.

        Empty when none holds data, so a Git-only ``status`` is what it was.
        """
        manager = self.client.orchestre.data_manager
        answers = [manager.dispatch(DataCommand.STATUS, repo, phase=DataPhase.INSPECT) for repo in repos]
        if not any(answers):
            return ()
        return tuple(None if answer is None else answer.state.value for answer in answers)

    # -- one repository, and what to say --------------------------------------------------

    def _fetch_one(self, command: DataCommand, repo: WorkingRepo) -> tuple[DataResult, DataResult]:
        """``configure`` then ``materialize``; the second answer is the first when no backend exists."""
        manager = self.client.orchestre.data_manager
        online = DataContext(offline=False)
        configured = manager.dispatch(command, repo, online, phase=DataPhase.CONFIGURE)
        if configured.state is DataStatus.UNSUPPORTED:
            return configured, configured
        return configured, manager.dispatch(command, repo, online, phase=DataPhase.MATERIALIZE)

    @staticmethod
    def _verdict(configured: DataResult, fetched: DataResult, asked: DataResult) -> DataResult:
        """One line for an install: whether the remote answers and the data is present, or what is missing.

        What could not be set up outranks what followed; then a remote that
        cannot be used, as it is the cause of what could not be fetched.
        """
        if not configured.ok:
            worst = configured
        elif fetched.ok or asked.state in (DataStatus.REMOTE_UNAVAILABLE, fetched.state):
            worst = asked
        else:
            worst = fetched
        said = (*configured.diagnostics, *asked.diagnostics, *fetched.diagnostics,
                "data present" if fetched.ok else "data missing: run 'cgitsync pull' once the cause is fixed")
        return replace(worst, diagnostics=tuple(dict.fromkeys(said)))

    def _require_ready(
        self, command: DataCommand, fetches: Sequence[DataResult], restore: str | None,
    ) -> None:
        missing = [answer for answer in fetches if not answer.ok]
        if not missing:
            return
        lines = "\n  ".join(f"{answer.repo}: {DataGuard.said(answer)}" for answer in missing)
        again = "cgitsync pull" if restore is None else f"cgitsync release load {restore}"
        root = self.client.get_dependency_registry().get(ROOT_REPO_ID).absolute_path
        raise DataNotReadyError(
            f"NOT_READY: {command.value} moved Git, which is not rolled back, but data was not fetched:\n  "
            f"{lines}\nOnce the cause is fixed, run '{again}' in {Path(root).as_posix()}."
        )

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
