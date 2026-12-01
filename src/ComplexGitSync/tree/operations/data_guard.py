"""data_guard — Refuse a push or a release that would name data nobody can fetch.

Ring: 2
Contract: asks each data repository, through ``DataManager``, the questions a
    push and a ``release freeze`` need answered. Changed data (offline, every
    data repository, inputs included): a push warns for an output and refuses
    for an input, a freeze refuses both, and a check that cannot run is never
    counted as clean. The remote (online): a push is refused before any
    repository moves when a pointer names an object neither the cache nor the
    remote holds, and a freeze when any data repository cannot be used. Then it
    publishes an output's data and verifies the remote holds it before its
    refs, and verifies every data repository of a freeze. An input (private and not writable) is never
    published. A Git-only repository is never asked anything.
Imports: data_command, data_manager, data_result, errors, git_repo, git_tree, orchestre, outcome, partial_failure
"""

from __future__ import annotations

import warnings
from typing import TYPE_CHECKING

from ...errors import GitSyncError
from ...git_repo.git_repo import RepoScope, WorkingRepo
from ..data_command import DataCommand, DataContext, DataPhase
from ..data_result import DataResult, DataStatus
from ..git_tree import WorkingGitTree, iter_tree_leaf_first
from .outcome import RepoOutcome
from .partial_failure import TreePartialFailure, TreeSweep

if TYPE_CHECKING:
    from ...orchestre import GitRunner
    from ..data_manager import DataManager


class DataGuard:
    """The data checks around ``push`` and ``release freeze``, and the publication between them."""

    #: Offline states in which no data differs from its pointer: never fetched is not a change.
    UNCHANGED = (DataStatus.READY, DataStatus.NOT_MATERIALIZED, DataStatus.MISSING_CACHE)
    #: Online states a freeze may start from. ``DIRTY`` is data its publication still has to send,
    #: ``UNKNOWN`` a repository that tracks nothing yet; ``verify`` decides both after the commits.
    STARTABLE = (DataStatus.READY, DataStatus.NOT_MATERIALIZED, DataStatus.DIRTY, DataStatus.UNKNOWN)
    #: What a freeze that stops after its commits adds to the partial-failure report.
    FREEZE_HINT = (
        "No release was tagged, pushed to Git or recorded. The commits this freeze made are kept; "
        "data already uploaded stays on the data remote."
    )

    def __init__(self, manager: DataManager) -> None:
        self.manager = manager

    @staticmethod
    def repos(tree: WorkingGitTree, scope: RepoScope = RepoScope.ALL) -> list[WorkingRepo]:
        """The repositories of *tree* that declare data, leaf-first."""
        return [repo for repo in iter_tree_leaf_first(tree, scope) if repo.data is not None]

    @staticmethod
    def is_input(repo: WorkingRepo) -> bool:
        """A private, read-only repository: its data is fetched, never added, committed or published."""
        return repo.effective_private and not repo.effective_writable

    @staticmethod
    def said(result: DataResult) -> str:
        """*result* in a few words: its state, then what the backend reported."""
        return "; ".join((result.state.value, *result.diagnostics))

    # -- changed data, offline -----------------------------------------------------

    def assert_unchanged(
        self, tree: WorkingGitTree, command: DataCommand,
        *, done: str = "nothing was published, committed, tagged or pushed",
    ) -> None:
        """No data may differ from its pointer, an output on ``push`` aside.

        Every data repository is asked, whatever the command's write scope. A
        refusal stops the whole command, names each repository and file, and
        says with *done* what the command had written by then.
        """
        refused: list[str] = []
        warned: list[str] = []
        for repo in self.repos(tree):
            found = self.manager.dispatch(command, repo, DataContext(), phase=DataPhase.INSPECT)
            if found.state in self.UNCHANGED:
                continue
            kind = "input" if self.is_input(repo) else "output"
            line = f"{repo.name} ({kind}): {self.said(found)}"
            (warned if command is DataCommand.PUSH and kind == "output" else refused).append(line)
        if refused:
            raise GitSyncError(
                f"{command.value} refused; {done}. "
                "Data differs from its pointer, or could not be checked:\n  " + "\n  ".join(refused)
                + "\nRecord a changed output with 'cgitsync add' then 'cgitsync commit'. 'add' records no "
                "deletion: bring a deleted file back with 'dvc checkout <file>'. An input is never recorded "
                "here, so put its data back the same way."
            )
        for line in warned:
            warnings.warn(
                f"{command.value}: data not recorded, the committed version is what is published: {line}. "
                "To record a change: 'cgitsync add', then 'cgitsync commit'. A deleted file comes back "
                "with 'dvc checkout <file>'.", stacklevel=2)

    # -- the remote, online --------------------------------------------------------

    def ask_remote(self, repo: WorkingRepo, command: DataCommand) -> DataResult:
        """Add a missing remote setting, then ask what the remote lacks."""
        online = DataContext(offline=False)
        configured = self.manager.dispatch(command, repo, online, phase=DataPhase.CONFIGURE)
        if configured.state is DataStatus.UNSUPPORTED:
            return configured
        asked = self.manager.dispatch(command, repo, online, phase=DataPhase.INSPECT)
        return asked if configured.ok else configured

    def assert_pushable(self, tree: WorkingGitTree, *, scope: RepoScope) -> None:
        """Before any repository is pushed: every object an output's pointers name must exist somewhere.

        ``dvc push`` exits 0 for an object found nowhere. This stops such a
        pointer while nothing has moved. A remote that cannot be used here is
        left to ``publish`` and ``verify``, which then hold back that
        repository's refs.
        """
        refused = []
        for repo in self.repos(tree, scope):
            if self.is_input(repo):
                continue
            found = self.ask_remote(repo, DataCommand.PUSH)
            if found.state is DataStatus.MISSING_CACHE:
                refused.append(f"{repo.name}: {self.said(found)}")
        if refused:
            raise GitSyncError(
                "push refused; no repository was pushed. A pointer names data that is not in the remote:\n  "
                + "\n  ".join(refused)
                + "\nFetch or restore that data and push again, or commit a pointer to data you hold."
            )

    def assert_available(self, tree: WorkingGitTree) -> None:
        """Before a freeze commits anything: every data repository's remote must be usable."""
        refused = []
        for repo in self.repos(tree):
            found = self.ask_remote(repo, DataCommand.RELEASE_FREEZE)
            if found.state not in self.STARTABLE or (found.state is DataStatus.DIRTY and self.is_input(repo)):
                refused.append(f"{repo.name}: {self.said(found)}")
        if refused:
            raise GitSyncError(
                "release freeze refused; nothing was committed, tagged or pushed. "
                "A data repository is not available:\n  " + "\n  ".join(refused)
            )

    # -- publication ------------------------------------------------------------------

    def publish(self, repo: WorkingRepo, command: DataCommand, revision: str) -> None:
        """Send the data *revision* names, before its refs; raise when it did not go."""
        context = DataContext(offline=False, revisions=(revision,))
        sent = self.manager.dispatch(command, repo, context, phase=DataPhase.PUBLISH)
        if not sent.ok:
            raise GitSyncError(
                f"{repo.name}: its data was not published, so its refs were not pushed: {self.said(sent)}")

    def verify(self, repo: WorkingRepo, command: DataCommand, revision: str) -> None:
        """Raise unless the remote holds every object *revision*, which is checked out, names.

        After ``publish`` and before the refs: ``dvc push`` exits 0 for an
        object found nowhere, and the check before the push may not have run
        (a remote that did not answer, or passed its time limit).
        """
        context = DataContext(offline=False, revision=revision)
        held = self.manager.dispatch(command, repo, context, phase=DataPhase.VERIFY_RELEASE)
        if not held.ok:
            raise GitSyncError(
                f"{repo.name}: its data is not verified on the remote, so its refs were not pushed: "
                f"{self.said(held)}")

    def publish_for_release(self, tree: WorkingGitTree, git_runner: GitRunner, *, scope: RepoScope) -> None:
        """On the final commits: publish each output in *scope*, then verify every data repository.

        Raises :class:`~.partial_failure.TreePartialFailure` at the first that
        fails, naming the repositories verified and those never asked.
        """

        def settle(repo: WorkingRepo) -> RepoOutcome:
            published = scope.includes(repo) and not self.is_input(repo)
            if published:
                self.publish(repo, DataCommand.RELEASE_FREEZE, "HEAD")
            self.verify(repo, DataCommand.RELEASE_FREEZE, git_runner.rev_parse_head(repo.absolute_path))
            return RepoOutcome(name=repo.name, acted=published,
                               detail="data published and verified" if published else "data verified")

        try:
            TreeSweep.run("release freeze", self.repos(tree), settle, retry="cgitsync release freeze")
        except TreePartialFailure as failure:
            raise failure.with_hint(self.FREEZE_HINT) from failure


__all__ = ["DataGuard"]
