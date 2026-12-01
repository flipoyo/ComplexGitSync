"""dvc_backend — the ``dvc`` data backend: each phase against the DVC command line.

Ring: 2 (every process goes through ``DataRunner`` or ``GitRunner``)
Contract: ``DvcBackend`` answers the ``DataBackend`` protocol with DVC. What
    differs from a pointer is read from ``dvc data status``: ``dvc status`` says
    only "not in cache" for a changed file whose old copy is gone
    (``pre_git_commit``, which no command runs, still reads it). No call
    carries ``--force``. A repository that is private and not writable is an
    input: nothing is staged, committed or published in it. A dry run asks DVC
    for no status and reaches no remote, and an offline question asks DVC for
    none. A message DVC printed is never repeated, because it can name the
    server. ``configure``
    writes a remote only into ``.dvc/config.local``, only when none is set, and
    never changes an existing one.
Imports: data_result, data_runner, dvc_remote, errors, git_repo, git_runner

Imported only when a repository declares ``dvc``: ``DataManager`` is handed a
factory (DataBackendContract D3). ``dvc status`` writes under ``.dvc/tmp``,
which is why a dry run does not ask it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..errors import GitSyncError
from ..git_repo.data_runner import DataRun, DataRunner
from .data_result import DataPlan, DataResult, DataStatus
from .dvc_remote import DvcRemote
from .git_runner import GitRunner

if TYPE_CHECKING:
    from ..git_repo.git_repo import WorkingRepo


class DvcBackend:
    """DVC as a data backend; every method answers a ``DataResult`` and raises for no DVC failure."""

    #: The name ``configure`` gives the remote it writes (owner, 2026-11-30).
    REMOTE_NAME = "cgitsync"
    #: The only file ``configure`` writes: never committed.
    CONFIG_LOCAL = ".dvc/config.local"
    #: DVC's exit code for a configuration it refuses.
    _CONFIG_ERROR = 251
    #: How many changed outputs a diagnostic names.
    _SHOWN = 5
    #: The one step of a plan made with no path: it alone means every changed output, since a plan for
    #: paths nothing tracks also names no output.
    _EVERY = "dvc add each tracked output that changed"

    def __init__(self, runner: DataRunner | None = None, git: GitRunner | None = None) -> None:
        self.runner = runner or DataRunner()
        self.git = git or GitRunner()

    # -- the phases ---------------------------------------------------------------

    def inspect(self, repo: WorkingRepo, *, offline: bool, read_only: bool = False) -> DataResult:
        """The state of the data: of the workspace offline (``dvc status``), of the remote online (``-c``)."""
        if refused := self._unusable(repo):
            return refused
        remote = self._remote(repo)
        if isinstance(remote, DataResult):
            return remote
        notes = self._binding(repo, remote)
        if read_only:
            return DataResult(DataStatus.UNKNOWN, diagnostics=(
                *notes, "dry run: dvc was not asked for its status, which writes under .dvc/tmp"))
        answer = self._data_status(repo) if offline else self._remote_status(repo, remote)
        return self._with(answer, *notes)

    def plan_add(self, repo: WorkingRepo, paths: tuple[str, ...]) -> DataPlan:
        """Which tracked outputs ``add`` updates; it asks Git only, never DVC, and writes nothing.

        With no path: every tracked output that changed. A path that is a
        tracked output, or sits inside one, is DVC's: that output is updated
        and Git does not stage the path. A directory holding tracked outputs
        updates them, and Git stages it as usual. A path nothing tracks is
        Git's: ``add`` never starts tracking data. One Git ignores in a
        repository with a pipeline is refused, as a pipeline output may be.
        """
        if not paths:
            return DataPlan(steps=(self._EVERY,))
        targets = self._targets(repo)
        chosen: list[str] = []
        owned: list[str] = []
        metadata: list[str] = []
        refused: list[str] = []
        for requested in paths:
            path = requested.rstrip("/") or "."
            owner = next((target for target in targets if self._holds(target, path)), None)
            if owner is not None:
                chosen.append(owner)
                owned.append(requested)
                folder = owner.rpartition("/")[0]
                metadata.extend((f"{owner}.dvc", f"{folder}/.gitignore" if folder else ".gitignore"))
                continue
            below = [target for target in targets if self._holds(path, target)]
            chosen.extend(below)
            if not below and self._ignored(repo, path) and self._files(repo, "dvc.yaml"):
                refused.append(
                    f"{requested} is ignored by Git and no .dvc file tracks it. If it is an output of a DVC "
                    "pipeline (dvc.yaml), cgitsync does not record it: run 'dvc repro' or 'dvc commit'")
        chosen = list(dict.fromkeys(chosen))
        return DataPlan(paths=tuple(chosen), steps=tuple(f"dvc add {target}" for target in chosen),
                        owned=tuple(owned), metadata=tuple(dict.fromkeys(metadata)), refused=tuple(refused))

    def plan_remove(self, repo: WorkingRepo, paths: tuple[str, ...]) -> DataPlan:
        """``dvc remove`` for each path's pointer file, which leaves the data on disk. Runs nothing."""
        targets = tuple(path if path.endswith(".dvc") else f"{path}.dvc" for path in paths)
        return DataPlan(paths=targets, steps=tuple(f"dvc remove {target}" for target in targets))

    def prepare_staging(self, repo: WorkingRepo, plan: DataPlan) -> DataResult:
        """Run a plan: ``dvc add`` on each planned output that changed, or ``dvc remove`` for a removal plan.

        ``dvc add`` runs only on an output a ``.dvc`` file already tracks and
        whose data differs, so data nobody fetched is never recorded as new.
        """
        if refused := self._input_refusal(repo, "staging") or self._unusable(repo):
            return refused
        if plan.refused:
            return DataResult(DataStatus.FAILED, diagnostics=plan.refused)
        removing = bool(plan.steps) and plan.steps[0].startswith("dvc remove ")
        targets, notes = plan.paths, []
        if not removing:
            report = self._data_report(repo)
            if isinstance(report, DataResult):
                return report
            changed = [path for path, word in self._workspace_words(report) if word != "deleted"]
            tracked = self._targets(repo)
            wanted = tracked if plan.steps == (self._EVERY,) else plan.paths
            targets = tuple(target for target in wanted if target in changed)
            # a changed output no .dvc file tracks belongs to a pipeline: said, never touched
            if others := [path for path in changed if path not in tracked]:
                notes.append(f"{', '.join(others[: self._SHOWN])}: changed, and no .dvc file tracks it (a "
                             "pipeline output is recorded by 'dvc repro' or 'dvc commit', not by cgitsync)")
        if not targets:
            return DataResult(DataStatus.READY, retry_safe=True, diagnostics=tuple(notes))
        verb = "remove" if removing else "add"
        run = self._dvc(repo, verb, "--", *targets, timeout=self.runner.TRANSFER_TIMEOUT)
        if not run.ok:
            return self._failed(run, f"dvc {verb}")
        done = "no longer tracked" if removing else "data updated"
        return DataResult(DataStatus.READY, retry_safe=True,
                          diagnostics=(f"{done}: {', '.join(targets)}", *notes))

    def pre_git_commit(self, repo: WorkingRepo, *, no_stage: bool) -> DataResult:
        """``dvc commit``, unless ``no_stage`` asks that no pointer file be touched.

        DVC commits a changed output only with ``--force``, which is never
        passed, so a changed output answers ``DIRTY`` and says what records it.
        """
        if refused := self._input_refusal(repo, "committing") or self._unusable(repo):
            return refused
        before = self._workspace_status(repo)
        if no_stage or before.state not in (DataStatus.READY, DataStatus.DIRTY):
            return before
        run = self._dvc(repo, "commit", timeout=self.runner.TRANSFER_TIMEOUT)
        if run.ok:
            return self._workspace_status(repo)
        if before.state is DataStatus.DIRTY:
            return self._with(before, "dvc commit records a changed output only with --force, which cgitsync "
                                      "never passes: record it with 'dvc add <output>'")
        return self._failed(run, "dvc commit")

    def pre_git_change(self, repo: WorkingRepo, *, destructive: bool) -> DataResult:
        """Whether a Git change can follow without losing data DVC has not saved."""
        if refused := self._unusable(repo):
            return refused
        found = self._data_status(repo)
        if found.state in (DataStatus.READY, DataStatus.NOT_MATERIALIZED):
            return DataResult(DataStatus.READY, retry_safe=True)
        if destructive:
            return self._with(found, "the Git change that follows may discard data DVC has not saved")
        return found

    def configure(self, repo: WorkingRepo) -> DataResult:
        """Write the remote a declared service stands for, only when DVC has no remote at all."""
        service = repo.data.service if repo.data is not None else None
        if service is None:
            return DataResult(DataStatus.READY, retry_safe=True)
        if refused := self._unusable(repo):
            return refused
        remote = self._remote(repo)
        if isinstance(remote, DataResult):
            return remote
        if remote.name is not None:
            return DataResult(DataStatus.READY, retry_safe=True,
                              diagnostics=(*self._binding(repo, remote), *remote.warnings()))
        if remote.names:
            return DataResult(DataStatus.REMOTE_UNAVAILABLE, diagnostics=(
                f"DVC has remotes ({', '.join(remote.names)}) and none is the default: nothing was written",))
        if self.git._query("check-ignore", "-q", "--", self.CONFIG_LOCAL, cwd=repo.absolute_path).returncode != 0:
            return DataResult(DataStatus.FAILED, diagnostics=(
                f"Git does not ignore {self.CONFIG_LOCAL} here, so no remote was written",))
        for args in (("remote", "add", "--local", "--default", self.REMOTE_NAME, service.url),
                     ("remote", "modify", "--local", self.REMOTE_NAME, "verify", "true")):
            run = self._dvc(repo, *args)
            if not run.ok:
                return self._failed(run, f"dvc {' '.join(args[:2])}")
        return DataResult(DataStatus.READY, retry_safe=True, diagnostics=(
            f"wrote the default remote '{self.REMOTE_NAME}' (alias {service.alias}) to {self.CONFIG_LOCAL}",))

    def materialize(self, repo: WorkingRepo, *, allow_network: bool) -> DataResult:
        """``dvc pull``, or ``dvc checkout`` from the local cache when the network is not allowed."""
        if refused := self._unusable(repo):
            return refused
        verb = "pull" if allow_network else "checkout"
        run = self._dvc(repo, verb, timeout=self.runner.TRANSFER_TIMEOUT)
        if run.ok:
            return DataResult(DataStatus.READY, retry_safe=True)
        return self._transfer_failure(run, verb, online=allow_network)

    def publish(self, repo: WorkingRepo, *, revisions: tuple[str, ...]) -> DataResult:
        """``dvc push`` of what is checked out; any other revision is refused, as ``push`` cannot name one.

        ``dvc push`` sends what the pointer files on disk name, so one that
        differs from the commit is refused: the commit's own data would stay
        behind. Its exit code proves little, since it is 0 even for an object
        found nowhere: ``verify_release``, which follows it, says whether the
        remote is complete.
        """
        if refused := self._input_refusal(repo, "publishing") or self._unusable(repo):
            return refused
        if others := [revision for revision in revisions if not self._is_checked_out(repo, revision)]:
            return DataResult(DataStatus.FAILED, diagnostics=(
                f"dvc push sends what is checked out, and {', '.join(others)} is not: nothing was published",))
        if revisions and (edited := self._uncommitted_pointers(repo)):
            return DataResult(DataStatus.DIRTY, diagnostics=(
                f"{', '.join(edited[: self._SHOWN])}: differs from the commit, so dvc push would not send the "
                "commit's data: commit the pointers (cgitsync commit), then push; nothing was published",))
        run = self._dvc(repo, "push", timeout=self.runner.TRANSFER_TIMEOUT)
        if run.ok:
            return DataResult(DataStatus.READY, retry_safe=True)
        return self._transfer_failure(run, "push", online=True)

    def verify_release(self, repo: WorkingRepo, *, revision: str | None) -> DataResult:
        """Whether the remote holds every object the checked-out, committed pointers name (``dvc status -c``)."""
        if refused := self._unusable(repo):
            return refused
        if revision is not None and not self._is_checked_out(repo, revision):
            return DataResult(DataStatus.FAILED, diagnostics=(
                f"dvc status can only check what is checked out, and {revision} is not",))
        if self._uncommitted_pointers(repo):
            return DataResult(DataStatus.DIRTY, diagnostics=(
                "DVC pointer files differ from the commit, so the commit's data cannot be checked",))
        remote = self._remote(repo)
        if isinstance(remote, DataResult):
            return remote
        if not self._tracks_data(repo):
            return DataResult(DataStatus.READY, retry_safe=True, diagnostics=(
                "DVC tracks nothing here, so there is no data to check",))
        found = self._remote_status(repo, remote)
        # an object only on the remote is exactly what a release needs: held there
        if found.state is DataStatus.NOT_MATERIALIZED:
            return DataResult(DataStatus.READY, retry_safe=True, diagnostics=found.diagnostics)
        return found

    def version(self) -> str:
        """DVC's own version, or ``none`` when this environment has no DVC."""
        if not self.runner.dvc_available():
            return "none"
        run = self.runner.dvc("--version", cwd=Path.cwd())
        return run.stdout.strip() if run.ok and run.stdout.strip() else "none"

    # -- what every phase asks first ------------------------------------------------

    def _unusable(self, repo: WorkingRepo) -> DataResult | None:
        if not self.runner.dvc_available():
            return DataResult(DataStatus.UNSUPPORTED, diagnostics=(
                f"DVC is not installed in this environment, so nothing was run for {repo.name}: run cgitsync "
                "in its 'dvc' Pixi environment (pixi run -e dvc cgitsync ...)",))
        # Checked here, not left to DVC: it would climb to a parent repository's .dvc/ and act there.
        if not (Path(repo.absolute_path) / ".dvc").is_dir():
            return DataResult(DataStatus.FAILED, diagnostics=(
                f"{repo.name} has no .dvc/ directory: run 'dvc init' in it and commit the result "
                "(cgitsync never does)",))
        return None

    @staticmethod
    def _input_refusal(repo: WorkingRepo, what: str) -> DataResult | None:
        if repo.effective_private and not repo.effective_writable:
            return DataResult(DataStatus.FAILED, diagnostics=(
                f"{repo.name} is private and not writable, so it is an input: {what} in it is refused",))
        return None

    def _dvc(self, repo: WorkingRepo, *args: str, timeout: float | None = None) -> DataRun:
        return self.runner.dvc(*args, cwd=repo.absolute_path,
                               timeout=self.runner.QUERY_TIMEOUT if timeout is None else timeout)

    def _is_checked_out(self, repo: WorkingRepo, revision: str) -> bool:
        asked = self.git._query("rev-parse", "--verify", "--quiet", f"{revision}^{{commit}}", cwd=repo.absolute_path)
        try:
            return asked.returncode == 0 and asked.stdout.strip() == self.git.rev_parse_head(repo.absolute_path)
        except GitSyncError:
            return False

    # -- the remote ------------------------------------------------------------------

    def _remote(self, repo: WorkingRepo) -> DvcRemote | DataResult:
        run = self._dvc(repo, "config", "--list", "--show-origin")
        return DvcRemote.parse(run.stdout) if run.ok else self._failed(run, "dvc config --list")

    @staticmethod
    def _binding(repo: WorkingRepo, remote: DvcRemote) -> tuple[str, ...]:
        """Say when the remote DVC would use is not the declared service; it is kept either way."""
        service = repo.data.service if repo.data is not None else None
        if service is None or remote.name is None or remote.matches(service):
            return ()
        # written as the URL: DataManager's scrubber cuts a bare absolute path down to its file name
        return (f"the DVC remote '{remote.name}' is not the declared service {service.url} : it is kept",)

    def _remote_status(self, repo: WorkingRepo, remote: DvcRemote) -> DataResult:
        if remote.name is None:
            return DataResult(DataStatus.REMOTE_UNAVAILABLE, retry_safe=True,
                              diagnostics=("DVC has no default remote here",))
        notes: list[str] = []
        if alias := remote.ssh_alias:
            resolves = self.runner.ssh_alias_resolves(alias, cwd=repo.absolute_path)
            if resolves is False:
                return DataResult(DataStatus.REMOTE_UNAVAILABLE, retry_safe=True, diagnostics=(
                    f"your SSH configuration does not define the alias '{alias}': add an 'Include <path to the "
                    f"servers.conf that has Host {alias}>' line to ~/.ssh/config",))
            if resolves is None:
                notes.append(f"ssh could not be asked about the alias '{alias}'")
        # it looks at a whole dataset, so it gets a transfer's time: a short limit would refuse a large
        # one every time (owner, 2026-12-01)
        limit = self.runner.TRANSFER_TIMEOUT
        run = self._dvc(repo, "status", "--cloud", "--json", timeout=limit)
        if run.timed_out:
            return DataResult(DataStatus.REMOTE_UNAVAILABLE, retry_safe=True, diagnostics=(
                *notes, f"the remote '{remote.name}' did not answer within {int(limit)} s"))
        if run.returncode == self._CONFIG_ERROR:
            return DataResult(DataStatus.FAILED, diagnostics=(*notes, "DVC refuses its configuration here"))
        objects = self._json(run)
        if objects is None:
            return DataResult(DataStatus.REMOTE_UNAVAILABLE, retry_safe=True, diagnostics=(
                *notes, f"the remote '{remote.name}' did not answer (dvc exit {run.returncode}; its message "
                        "is not shown, because it can hold the server's address)"))
        # With nothing tracked DVC answers {} without opening a connection, which proves nothing about the remote.
        if not self._tracks_data(repo):
            return DataResult(DataStatus.UNKNOWN, diagnostics=(
                *notes, "DVC tracks nothing here yet, so the remote was not contacted"))
        if lacking := self._files_not_on_remote(repo, notes):
            return lacking
        answer = self._by_cloud_word(objects, notes)
        if answer.state is not DataStatus.MISSING_CACHE:
            return answer
        gone = [str(path) for path, word in objects.items() if word == "missing"]
        return DataResult(answer.state, retry_safe=answer.retry_safe,
                          diagnostics=(*answer.diagnostics, *self._pointer_lines(repo, gone)))

    @staticmethod
    def _by_cloud_word(objects: dict[str, Any], notes: list[str]) -> DataResult:
        """What the words of ``dvc status -c`` mean, the worst first."""
        words = set(objects.values())
        for word, state, said in (
            ("missing", DataStatus.MISSING_CACHE, "is neither in this clone nor on the remote"),
            ("new", DataStatus.DIRTY, "is not on the remote yet"),
            ("deleted", DataStatus.NOT_MATERIALIZED, "is on the remote and not in this clone yet"),
        ):
            if word in words:
                count = sum(1 for value in objects.values() if value == word)
                return DataResult(state, retry_safe=True,
                                  diagnostics=(*notes, "the remote answers", f"{count} object(s): {said}"))
        if words:
            return DataResult(DataStatus.UNKNOWN, diagnostics=(*notes, "dvc status answered words this build does not know"))
        return DataResult(DataStatus.READY, retry_safe=True, diagnostics=(*notes, "the remote answers"))

    def _files_not_on_remote(self, repo: WorkingRepo, notes: list[str]) -> DataResult | None:
        """What the remote lacks, file by file, or ``None`` when it lacks nothing.

        ``dvc status -c`` trusts a tracked directory's listing: with one of the
        directory's files gone from the remote it still answers ``{}`` (DVC
        3.67.1). ``dvc data status`` looks at each file.
        """
        run = self._dvc(repo, "data", "status", "--not-in-remote", "--granular", "--json",
                        timeout=self.runner.TRANSFER_TIMEOUT)  # it looks at every file of a dataset
        if run.timed_out:
            return DataResult(DataStatus.REMOTE_UNAVAILABLE, retry_safe=True, diagnostics=(
                *notes, "checking the remote file by file passed its time limit"))
        found = self._json(run)
        if found is None:
            return DataResult(DataStatus.REMOTE_UNAVAILABLE, retry_safe=True, diagnostics=(
                *notes, f"the remote could not be checked file by file (dvc exit {run.returncode}; its message "
                        "is not shown, because it can hold the server's address)"))
        listed = [str(path) for path in found.get("not_in_remote", ())]
        files = [path for path in listed if not path.endswith("/")] or listed
        if not files:
            return None
        nowhere = sorted(set(files) & {str(path) for path in found.get("not_in_cache", ())})
        state, named, said = (
            (DataStatus.MISSING_CACHE, nowhere, "neither in this clone nor on the remote") if nowhere
            else (DataStatus.DIRTY, sorted(files), "not on the remote yet"))
        shown = ", ".join(named[: self._SHOWN])
        lacking = self._pointer_lines(repo, named) if nowhere else ()
        return DataResult(state, retry_safe=True, diagnostics=(
            *notes, "the remote answers", f"{len(named)} file(s) {said}: {shown}", *lacking))

    def _pointer_lines(self, repo: WorkingRepo, files: list[str]) -> tuple[str, ...]:
        """One ``<pointer file>: not in the remote`` line per pointer naming one of *files*."""
        targets = self._targets(repo)
        pointers = (next((f"{target}.dvc" for target in targets if self._holds(target, path.rstrip("/"))),
                         "dvc.lock") for path in files)
        return tuple(f"{pointer}: not in the remote" for pointer in list(dict.fromkeys(pointers))[: self._SHOWN])

    def _tracks_data(self, repo: WorkingRepo) -> bool:
        return bool(self._files(repo, "*.dvc", "dvc.lock"))

    def _files(self, repo: WorkingRepo, *names: str) -> tuple[str, ...]:
        """The files of *repo* matching *names* at any depth, committed or not, DVC's own directory left out."""
        listed = self.git._query("-c", "core.quotepath=false", "ls-files", "--cached", "--others",
                                 "--exclude-standard", "--", *(f":(glob)**/{name}" for name in names),
                                 cwd=repo.absolute_path)
        # `.dvc` itself matches `*.dvc` as a directory name; only a file inside no `.dvc/` is a pointer
        return tuple(line for line in listed.stdout.splitlines()
                     if not line.startswith(".dvc/") and "/.dvc/" not in line)

    def _targets(self, repo: WorkingRepo) -> tuple[str, ...]:
        """What a ``.dvc`` file tracks, as ``dvc add`` names it: each pointer's path without ``.dvc``."""
        return tuple(line.removesuffix(".dvc") for line in self._files(repo, "*.dvc"))

    @staticmethod
    def _holds(parent: str, path: str) -> bool:
        """Whether *path* is *parent* or sits inside it, both relative to the repository."""
        return parent in (".", path) or path.startswith(f"{parent}/")

    def _ignored(self, repo: WorkingRepo, path: str) -> bool:
        return self.git._query("check-ignore", "-q", "--", path, cwd=repo.absolute_path).returncode == 0

    def _uncommitted_pointers(self, repo: WorkingRepo) -> list[str]:
        """The committed pointer files that differ from ``HEAD``; a new one ``HEAD`` never held is not counted."""
        asked = self.git._query("status", "--porcelain", "--", ":(glob)**/*.dvc", ":(glob)**/dvc.lock",
                                cwd=repo.absolute_path)
        if asked.returncode != 0:
            return ["the pointer files (Git could not be asked)"]
        return [line[3:] for line in asked.stdout.splitlines()
                if line[:1] not in ("A", "?") and set(line[:2]) & set("MDRU")]

    # -- the workspace ----------------------------------------------------------------

    def _data_report(self, repo: WorkingRepo) -> dict[str, Any] | DataResult:
        """``dvc data status``: the outputs that differ from their pointers, and those the cache lacks."""
        run = self._dvc(repo, "data", "status", "--json", timeout=self.runner.TRANSFER_TIMEOUT)
        report = self._json(run)
        return self._failed(run, "dvc data status") if report is None else report

    @staticmethod
    def _workspace_words(report: dict[str, Any]) -> list[tuple[str, str]]:
        """``(output, what happened)`` for each output that differs from its pointer on disk."""
        return [(str(path).rstrip("/"), word)
                for word, paths in report.get("uncommitted", {}).items() for path in paths]

    def _data_status(self, repo: WorkingRepo) -> DataResult:
        """The workspace against its pointers: a change first, then data never fetched, then a lost cache.

        A file gone from the workspace while the cache holds its object was
        fetched and then deleted, which is a change; gone from both, it was
        never fetched, which is not. A pipeline whose code changed, with its outputs untouched, is ``READY``:
        no data differs from a pointer.
        """
        report = self._data_report(repo)
        if isinstance(report, DataResult):
            return report
        changes = self._workspace_words(report)
        lost = [str(path).rstrip("/") for path in report.get("not_in_cache", ())]
        absent = [path for path, word in changes if word == "deleted" and path in lost]
        differing = [(path, word) for path, word in changes if not (word == "deleted" and path in lost)]
        if differing:
            state, named = DataStatus.DIRTY, [f"{path}: {word}" for path, word in differing]
        elif absent:
            state, named = DataStatus.NOT_MATERIALIZED, [f"{path}: not in the workspace" for path in absent]
        elif lost:
            state, named = DataStatus.MISSING_CACHE, [f"{path}: not in cache" for path in lost]
        else:
            return DataResult(DataStatus.READY, retry_safe=True)
        shown = named[: self._SHOWN]
        if len(named) > self._SHOWN:
            shown.append(f"and {len(named) - self._SHOWN} more")
        return DataResult(state, retry_safe=True, diagnostics=tuple(shown))

    def _workspace_changes(self, repo: WorkingRepo) -> list[tuple[str, str, bool]] | DataResult:
        """``(path, what happened, is a .dvc file's output)`` for everything ``dvc status`` reports."""
        run = self._dvc(repo, "status", "--json", timeout=self.runner.TRANSFER_TIMEOUT)
        stages = self._json(run)
        if stages is None:
            return self._failed(run, "dvc status")
        changes: list[tuple[str, str, bool]] = []
        for stage, entries in stages.items():
            for entry in entries:
                if not isinstance(entry, dict):
                    changes.append((stage, str(entry), False))
                    continue
                for kind, value in entry.items():
                    output = kind == "changed outs" and stage.endswith(".dvc")
                    named = value.items() if isinstance(value, dict) else [(stage, str(value))]
                    changes.extend((path, word, output) for path, word in named)
        return changes

    def _workspace_status(self, repo: WorkingRepo) -> DataResult:
        changes = self._workspace_changes(repo)
        if isinstance(changes, DataResult):
            return changes
        if not changes:
            return DataResult(DataStatus.READY, retry_safe=True)
        words = {word for _, word, _ in changes}
        if words - {"not in cache", "deleted"}:
            state = DataStatus.DIRTY
        else:
            state = DataStatus.MISSING_CACHE if "not in cache" in words else DataStatus.NOT_MATERIALIZED
        shown = [f"{path}: {word}" for path, word, _ in changes[: self._SHOWN]]
        if len(changes) > self._SHOWN:
            shown.append(f"and {len(changes) - self._SHOWN} more")
        return DataResult(state, retry_safe=True, diagnostics=tuple(shown))

    # -- reading an answer ------------------------------------------------------------

    @staticmethod
    def _json(run: DataRun) -> dict[str, Any] | None:
        if not run.ok:
            return None
        try:
            parsed = json.loads(run.stdout or "{}")
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None

    @staticmethod
    def _failed(run: DataRun, what: str) -> DataResult:
        """A failure of a command meant to stay local. DVC's words are not repeated here either.

        A pipeline with a remote dependency can make even ``dvc status`` connect,
        and a message can name a server in ways no pattern recognises.
        """
        if run.timed_out:
            return DataResult(DataStatus.FAILED, retry_safe=True, diagnostics=(f"{what} passed its time limit",))
        if not run.ran:
            return DataResult(DataStatus.FAILED, diagnostics=(f"{what} could not be started",))
        return DataResult(DataStatus.FAILED, diagnostics=(
            f"{what} failed (exit {run.returncode}); run it in the repository to read DVC's message, which is "
            "not repeated here because it can name a server",))

    def _transfer_failure(self, run: DataRun, verb: str, *, online: bool) -> DataResult:
        """Why a pull, checkout or push failed, in cgitsync's own words: DVC's may hold an address."""
        said = f"{run.stderr}\n{run.stdout}".lower()
        connection = ("failed to connect", "connect call failed", "unexpected error", "failed to download",
                      "failed to upload", "no remote specified")
        if run.timed_out:
            state, why = DataStatus.REMOTE_UNAVAILABLE if online else DataStatus.FAILED, "passed its time limit"
        elif "unsaved files" in said:
            state, why = DataStatus.DIRTY, ("would overwrite files DVC has not saved, and refused "
                                            "(cgitsync never passes --force)")
        elif online and any(mark in said for mark in connection):
            state, why = DataStatus.REMOTE_UNAVAILABLE, "could not use the remote"
        elif "checkout failed" in said or "missing cache files" in said:
            state, why = DataStatus.MISSING_CACHE, (
                "found no good copy of some objects: they are absent, or failed verification")
        else:
            state, why = DataStatus.FAILED, "failed"
        return DataResult(state, retry_safe=state is DataStatus.REMOTE_UNAVAILABLE,
                          diagnostics=(f"dvc {verb} {why} (exit {run.returncode})",))

    @staticmethod
    def _with(answer: DataResult, *more: str) -> DataResult:
        return DataResult(answer.state, retry_safe=answer.retry_safe, diagnostics=(*more, *answer.diagnostics))


__all__ = ["DvcBackend"]
