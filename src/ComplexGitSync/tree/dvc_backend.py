"""dvc_backend — the ``dvc`` data backend: each phase against the DVC command line.

Ring: 2 (every process goes through ``DataRunner`` or ``GitRunner``)
Contract: ``DvcBackend`` answers the ``DataBackend`` protocol with DVC. No call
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
        answer = self._workspace_status(repo) if offline else self._remote_status(repo, remote)
        return self._with(answer, *notes)

    def plan_add(self, repo: WorkingRepo, paths: tuple[str, ...]) -> DataPlan:
        """``dvc add`` for each path; with none, for each tracked output that changed. Runs nothing."""
        steps = tuple(f"dvc add {path}" for path in paths) or ("dvc add each tracked output that changed",)
        return DataPlan(paths=tuple(paths), steps=steps)

    def plan_remove(self, repo: WorkingRepo, paths: tuple[str, ...]) -> DataPlan:
        """``dvc remove`` for each path's pointer file, which leaves the data on disk. Runs nothing."""
        targets = tuple(path if path.endswith(".dvc") else f"{path}.dvc" for path in paths)
        return DataPlan(paths=targets, steps=tuple(f"dvc remove {target}" for target in targets))

    def prepare_staging(self, repo: WorkingRepo, plan: DataPlan) -> DataResult:
        """Run a plan: ``dvc add``, or ``dvc remove`` for a removal plan."""
        if refused := self._input_refusal(repo, "staging") or self._unusable(repo):
            return refused
        removing = bool(plan.steps) and plan.steps[0].startswith("dvc remove ")
        targets = plan.paths
        if not targets and not removing:
            changed = self._workspace_changes(repo)
            if isinstance(changed, DataResult):
                return changed
            # only a pointer file's own output: never a pipeline's dependency, which is often code Git tracks
            targets = tuple(path for path, word, tracked in changed if tracked and word == "modified")
        if not targets:
            return DataResult(DataStatus.READY, diagnostics=("nothing to add or remove",))
        verb = "remove" if removing else "add"
        run = self._dvc(repo, verb, "--", *targets, timeout=self.runner.TRANSFER_TIMEOUT)
        if not run.ok:
            return self._failed(run, f"dvc {verb}")
        return DataResult(DataStatus.READY, retry_safe=True)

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
        found = self._workspace_status(repo)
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
        """``dvc push`` of what is checked out; any other revision is refused, as ``push`` cannot name one."""
        if refused := self._input_refusal(repo, "publishing") or self._unusable(repo):
            return refused
        if others := [revision for revision in revisions if not self._is_checked_out(repo, revision)]:
            return DataResult(DataStatus.FAILED, diagnostics=(
                f"dvc push sends what is checked out, and {', '.join(others)} is not: nothing was published",))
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
        changed = self.git._query("status", "--porcelain", "--", ":(glob)**/*.dvc", ":(glob)**/dvc.lock",
                                  cwd=repo.absolute_path)
        if changed.returncode != 0 or changed.stdout.strip():
            return DataResult(DataStatus.DIRTY, diagnostics=(
                "DVC pointer files differ from the commit, so the commit's data cannot be checked",))
        remote = self._remote(repo)
        if isinstance(remote, DataResult):
            return remote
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
        run = self._dvc(repo, "status", "--cloud", "--json")
        if run.timed_out:
            return DataResult(DataStatus.REMOTE_UNAVAILABLE, retry_safe=True, diagnostics=(
                *notes, f"the remote '{remote.name}' did not answer within {int(self.runner.QUERY_TIMEOUT)} s"))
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
        return self._files_not_on_remote(repo, notes) or self._by_cloud_word(objects, notes)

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
        return DataResult(state, retry_safe=True, diagnostics=(
            *notes, "the remote answers", f"{len(named)} file(s) {said}: {shown}"))

    def _tracks_data(self, repo: WorkingRepo) -> bool:
        listed = self.git._query("ls-files", "--cached", "--others", "--exclude-standard", "--",
                                 ":(glob)**/*.dvc", ":(glob)**/dvc.lock", cwd=repo.absolute_path)
        # `.dvc` itself matches `*.dvc` as a directory name; only a file inside no `.dvc/` is a pointer
        return any(not line.startswith(".dvc/") and "/.dvc/" not in line for line in listed.stdout.splitlines())

    # -- the workspace ----------------------------------------------------------------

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
