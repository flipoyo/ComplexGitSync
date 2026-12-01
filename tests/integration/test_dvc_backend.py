"""DvcBackend against the real DVC: a tiny DVC repository, a filesystem remote, every phase.

Marked ``dvc`` and skipped where DVC is not installed; the ``dvc`` Pixi environment runs them
(``pixi run -e dvc python -m pytest -m dvc``). No network: the remote is a directory, and the one SSH case
points at a closed port on this machine. DVC's global, system and site directories are moved into
``tmp_path``, so a run reads and writes nothing of the user's.
"""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

from ComplexGitSync.git_repo.data_runner import DataRunner
from ComplexGitSync.tree.cgs_format import CgsDocument
from ComplexGitSync.tree.data_command import DataCommand, DataContext
from ComplexGitSync.tree.data_manager import DataManager
from ComplexGitSync.tree.data_result import DataStatus
from ComplexGitSync.tree.dvc_backend import DvcBackend
from ComplexGitSync.tree.registry import RegistryTranslator

pytestmark = [
    pytest.mark.dvc,
    pytest.mark.skipif(importlib.util.find_spec("dvc") is None, reason="DVC is not in this environment"),
]

SERVICE_URL = "ssh://store-1/srv/dvc/forcing"
GIT = ("-c", "user.email=t@example.test", "-c", "user.name=Tester")


@pytest.fixture(autouse=True)
def _own_dvc_directories(tmp_path, monkeypatch):
    for name in ("GLOBAL_CONFIG", "SYSTEM_CONFIG", "SITE_CACHE"):
        monkeypatch.setenv(f"DVC_{name}_DIR", str(tmp_path / "dvc-home" / name.lower()))


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *GIT, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _dvc(cwd: Path, *args: str) -> None:
    run = DataRunner().dvc(*args, cwd=cwd)
    assert run.ok, run.stderr


def _commit(root: Path, message: str = "change") -> None:
    _git(root, "add", "-A")
    _git(root, "commit", "-m", message)


def _entry(root: Path, *, service: bool = False, flags: str = ""):
    """The tree's entry for the repository at *root*, declared as a data repository."""
    declared = ', service = { alias = "store-1", path = "/srv/dvc/forcing" }' if service else ""
    cgs = root.parent / "project.cgs"
    cgs.write_text(
        'project = "twin"\nrepos = [\n  "gitlab:owner/twin",\n'
        f'  {{ repository = "gitlab:owner/{root.name}", relative_path = "{root.name}", '
        f'data = {{ backend = "dvc"{declared} }}{flags} }},\n]\n', encoding="utf-8")
    entry = RegistryTranslator.from_cgs_document(CgsDocument.from_toml(cgs), cgs).get(f"root:{root.name}")
    entry.absolute_path = root
    return entry


def _repo(tmp_path: Path, *, remote: bool = True) -> Path:
    """A DVC repository tracking ``a.csv``, committed; with a default filesystem remote that checks downloads."""
    root = tmp_path / "results"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _dvc(root, "init", "-q")
    (root / "a.csv").write_text("1\n", encoding="utf-8")
    _dvc(root, "add", "-q", "a.csv")
    if remote:
        (tmp_path / "remote").mkdir()
        _dvc(root, "remote", "add", "-q", "--default", "disk", str(tmp_path / "remote"))
        _dvc(root, "remote", "modify", "-q", "disk", "verify", "true")
    _commit(root, "initial")
    return root


def _snapshot(base: Path) -> dict[str, bytes]:
    return {str(p.relative_to(base)): p.read_bytes() for p in sorted(base.rglob("*")) if p.is_file()}


def _lose_cache(root: Path) -> None:
    subprocess.run(["chmod", "-R", "u+w", str(root / ".dvc" / "cache")], check=True)
    (root / ".dvc" / "cache").rename(root.parent / "lost-cache")


# --- inspect ------------------------------------------------------------------------------


def test_the_offline_inspection_reads_the_workspace(tmp_path):
    root = _repo(tmp_path)
    backend, repo = DvcBackend(), _entry(root)
    assert backend.inspect(repo, offline=True).state is DataStatus.READY

    (root / "a.csv").write_text("2\n", encoding="utf-8")
    changed = backend.inspect(repo, offline=True)
    assert changed.state is DataStatus.DIRTY and "a.csv: modified" in changed.diagnostics

    (root / "a.csv").unlink()  # fetched, then deleted: the cache still holds it, so it is a change
    gone = backend.inspect(repo, offline=True)
    assert gone.state is DataStatus.DIRTY and "a.csv: deleted" in gone.diagnostics

    _lose_cache(root)  # with neither the file nor the cache, it was never fetched: not a change
    assert backend.inspect(repo, offline=True).state is DataStatus.NOT_MATERIALIZED

    (root / "a.csv").write_text("1\n", encoding="utf-8")  # the pointer's own bytes, and no cache
    assert backend.inspect(repo, offline=True).state is DataStatus.MISSING_CACHE

    (root / "a.csv").write_text("2\n", encoding="utf-8")  # a change whose old copy is gone is still a change
    lost = backend.inspect(repo, offline=True)
    assert lost.state is DataStatus.DIRTY and "a.csv: modified" in lost.diagnostics


def test_the_online_inspection_reads_the_remote(tmp_path):
    root = _repo(tmp_path)
    backend, repo = DvcBackend(), _entry(root)

    assert backend.inspect(repo, offline=False).state is DataStatus.DIRTY  # not pushed yet
    assert backend.publish(repo, revisions=()).state is DataStatus.READY
    answer = backend.inspect(repo, offline=False)
    assert answer.state is DataStatus.READY and "the remote answers" in answer.diagnostics

    _lose_cache(root)
    answer = backend.inspect(repo, offline=False)
    assert answer.state is DataStatus.NOT_MATERIALIZED and "the remote answers" in answer.diagnostics


def test_nothing_tracked_never_claims_the_remote_answers(tmp_path):
    root = tmp_path / "results"
    root.mkdir()
    _git(root, "init", "-q")
    _dvc(root, "init", "-q")
    _dvc(root, "remote", "add", "-q", "--default", "disk", str(tmp_path / "nowhere"))

    answer = DvcBackend().inspect(_entry(root), offline=False)

    assert answer.state is DataStatus.UNKNOWN and "the remote was not contacted" in answer.diagnostics[-1]


# --- staging, committing, changing --------------------------------------------------------


def test_prepare_staging_updates_tracked_outputs_tracks_none_and_removes_pointers(tmp_path):
    root = _repo(tmp_path)
    backend, repo = DvcBackend(), _entry(root)
    (root / "a.csv").write_text("changed\n", encoding="utf-8")
    (root / "b.csv").write_text("b\n", encoding="utf-8")

    # a path nothing tracks is Git's: it starts no tracking, and updates no other output
    new = backend.plan_add(repo, ("b.csv",))
    assert (new.paths, new.owned) == ((), ())
    assert backend.prepare_staging(repo, new).state is DataStatus.READY
    assert not (root / "b.csv.dvc").exists()
    assert backend.inspect(repo, offline=True).state is DataStatus.DIRTY

    assert backend.prepare_staging(repo, backend.plan_add(repo, ())).state is DataStatus.READY
    assert backend.inspect(repo, offline=True).state is DataStatus.READY
    assert not (root / "b.csv.dvc").exists()

    _dvc(root, "add", "-q", "b.csv")
    assert backend.prepare_staging(repo, backend.plan_remove(repo, ("b.csv",))).state is DataStatus.READY
    assert not (root / "b.csv.dvc").exists() and (root / "b.csv").read_text(encoding="utf-8") == "b\n"


def test_staging_with_no_path_never_adds_a_pipelines_dependency(tmp_path):
    """A changed dependency is code, often tracked by Git: adding it would hand it to DVC and ignore it."""
    root = _repo(tmp_path)
    (root / "sub").mkdir()
    (root / "sub" / "b.csv").write_text("b\n", encoding="utf-8")
    _dvc(root, "add", "-q", "sub/b.csv")
    (root / "train.sh").write_text("echo one\n", encoding="utf-8")
    (root / "dvc.yaml").write_text("stages:\n  train:\n    cmd: sh train.sh > model\n    deps: [train.sh]\n"
                                   "    outs: [model]\n", encoding="utf-8")
    _dvc(root, "repro", "-q")
    _commit(root)
    (root / "train.sh").write_text("echo two\n", encoding="utf-8")
    (root / "sub" / "b.csv").write_text("changed\n", encoding="utf-8")
    backend, repo = DvcBackend(), _entry(root)

    answer = backend.prepare_staging(repo, backend.plan_add(repo, ()))

    assert not (root / "train.sh.dvc").exists(), answer.describe()
    assert answer.diagnostics == ("data updated: sub/b.csv",)
    # changed code is not data that differs from a pointer
    assert backend.inspect(repo, offline=True).state is DataStatus.READY


def test_pre_git_commit_never_forces_a_changed_output_into_its_pointer(tmp_path):
    root = _repo(tmp_path)
    backend, repo = DvcBackend(), _entry(root)
    assert backend.pre_git_commit(repo, no_stage=False).state is DataStatus.READY

    (root / "a.csv").write_text("changed\n", encoding="utf-8")
    pointer = (root / "a.csv.dvc").read_bytes()
    for no_stage in (True, False):
        answer = backend.pre_git_commit(repo, no_stage=no_stage)
        assert answer.state is DataStatus.DIRTY
    assert "only with --force" in answer.diagnostics[0]
    assert (root / "a.csv.dvc").read_bytes() == pointer


def test_pre_git_change_stops_on_unsaved_data(tmp_path):
    root = _repo(tmp_path)
    backend, repo = DvcBackend(), _entry(root)
    assert backend.pre_git_change(repo, destructive=False).state is DataStatus.READY

    (root / "a.csv").write_text("unsaved\n", encoding="utf-8")
    answer = backend.pre_git_change(repo, destructive=True)

    assert answer.state is DataStatus.DIRTY and "may discard" in answer.diagnostics[0]


# --- materialize ---------------------------------------------------------------------------


def test_materialize_checks_out_from_the_cache_offline_and_pulls_online(tmp_path):
    root = _repo(tmp_path)
    backend, repo = DvcBackend(), _entry(root)
    backend.publish(repo, revisions=())
    (root / "a.csv").unlink()

    assert backend.materialize(repo, allow_network=False).state is DataStatus.READY
    (root / "a.csv").unlink()
    _lose_cache(root)
    assert backend.materialize(repo, allow_network=False).state is DataStatus.MISSING_CACHE
    assert backend.materialize(repo, allow_network=True).state is DataStatus.READY
    assert (root / "a.csv").read_text(encoding="utf-8") == "1\n"


def test_materialize_never_overwrites_a_file_nobody_saved(tmp_path):
    root = _repo(tmp_path)
    backend, repo = DvcBackend(), _entry(root)
    backend.publish(repo, revisions=())
    (root / "a.csv").write_text("nobody saved this\n", encoding="utf-8")

    for allow_network in (False, True):
        assert backend.materialize(repo, allow_network=allow_network).state is DataStatus.DIRTY
    assert (root / "a.csv").read_text(encoding="utf-8") == "nobody saved this\n"


def test_with_verify_a_corrupted_remote_object_makes_materialize_fail(tmp_path):
    root = _repo(tmp_path)
    backend, repo = DvcBackend(), _entry(root)
    backend.publish(repo, revisions=())
    stored = next(path for path in (tmp_path / "remote").rglob("*") if path.is_file())
    stored.chmod(0o600)
    stored.write_text("corrupted\n", encoding="utf-8")
    (root / "a.csv").unlink()
    _lose_cache(root)

    answer = backend.materialize(repo, allow_network=True)

    assert answer.state is DataStatus.MISSING_CACHE
    assert not (root / "a.csv").exists()


# --- publish and verify -------------------------------------------------------------------


def test_verify_release_needs_the_committed_data_on_the_remote(tmp_path):
    root = _repo(tmp_path)
    backend, repo = DvcBackend(), _entry(root)
    head = _git(root, "rev-parse", "HEAD")

    assert backend.verify_release(repo, revision=None).state is DataStatus.DIRTY
    assert backend.publish(repo, revisions=(head,)).state is DataStatus.READY
    assert backend.verify_release(repo, revision=head).state is DataStatus.READY

    (root / "a.csv").write_text("2\n", encoding="utf-8")
    _dvc(root, "add", "-q", "a.csv")
    uncommitted = backend.verify_release(repo, revision=None)
    assert uncommitted.state is DataStatus.DIRTY and "differ from the commit" in uncommitted.diagnostics[0]
    _commit(root)
    for refused in (backend.verify_release(repo, revision=head), backend.publish(repo, revisions=(head,))):
        assert refused.state is DataStatus.FAILED and "checked out" in refused.diagnostics[0]


def test_one_file_of_a_tracked_directory_missing_from_the_remote_is_never_ready(tmp_path):
    """``dvc status -c`` answers ``{}`` here: it trusts the directory's listing."""
    root = _repo(tmp_path)
    (root / "out").mkdir()
    for name in ("one", "two"):
        (root / "out" / name).write_text(f"{name}\n", encoding="utf-8")
    _dvc(root, "add", "-q", "out")
    _commit(root)
    backend, repo = DvcBackend(), _entry(root)
    assert backend.publish(repo, revisions=()).state is DataStatus.READY
    assert backend.verify_release(repo, revision=None).state is DataStatus.READY
    next(p for p in (tmp_path / "remote").rglob("*") if p.is_file() and p.read_bytes() == b"two\n").unlink()
    subprocess.run(["rm", "-rf", str(tmp_path / "dvc-home"), str(root / ".dvc" / "tmp")], check=True)

    for answer in (backend.verify_release(repo, revision=None), backend.inspect(repo, offline=False)):
        assert answer.state is DataStatus.DIRTY, answer
        assert "1 file(s) not on the remote yet: out/two" in answer.diagnostics

    _lose_cache(root)
    lost = backend.verify_release(repo, revision=None)
    assert lost.state is DataStatus.MISSING_CACHE
    assert "1 file(s) neither in this clone nor on the remote: out/two" in lost.diagnostics


def test_outputs_dvc_never_pushes_are_not_reported_missing(tmp_path):
    root = _repo(tmp_path)
    (root / "dvc.yaml").write_text(
        "stages:\n  s:\n    cmd: echo 1 > metrics.json && echo 2 > local.bin\n    outs:\n"
        "      - metrics.json:\n          cache: false\n      - local.bin:\n          push: false\n", encoding="utf-8")
    _dvc(root, "repro", "-q")
    _commit(root)
    backend, repo = DvcBackend(), _entry(root)

    assert backend.publish(repo, revisions=()).state is DataStatus.READY
    assert backend.verify_release(repo, revision=None).state is DataStatus.READY


def test_an_input_is_fetched_and_never_written_to(tmp_path):
    root = _repo(tmp_path)
    repo = _entry(root, flags=", private = true")
    backend = DvcBackend()
    assert repo.effective_private and not repo.effective_writable
    (root / "b.csv").write_text("b\n", encoding="utf-8")
    before = _snapshot(tmp_path / "results"), _snapshot(tmp_path / "remote")

    refused = (backend.prepare_staging(repo, backend.plan_add(repo, ("b.csv",))),
               backend.pre_git_commit(repo, no_stage=False), backend.publish(repo, revisions=()))

    assert all(a.state is DataStatus.FAILED and "is an input" in a.diagnostics[0] for a in refused)
    assert (_snapshot(tmp_path / "results"), _snapshot(tmp_path / "remote")) == before
    (root / "a.csv").unlink()
    assert backend.materialize(repo, allow_network=False).state is DataStatus.READY


def test_a_dry_run_through_the_real_backend_writes_nothing_anywhere(tmp_path):
    root = _repo(tmp_path)
    (root / "a.csv").write_text("changed\n", encoding="utf-8")
    repo = _entry(root, service=True)
    manager = DataManager({"dvc": DvcBackend})
    subprocess.run(["rm", "-rf", str(root / ".dvc" / "tmp"), str(tmp_path / "dvc-home")], check=True)
    before = _snapshot(tmp_path)

    for command in DataCommand:
        for phase in command.phases:
            answer = manager.dispatch(command, repo, DataContext(dry_run=True, offline=False, paths=("a.csv",)),
                                      phase=phase)
            assert answer.state is DataStatus.UNKNOWN, answer.describe()

    assert _snapshot(tmp_path) == before


def test_the_version_is_dvcs_own(tmp_path):
    assert DvcBackend().version().startswith("3.")


# --- S6: the missing remote settings -------------------------------------------------------


def _configs(root: Path) -> dict[str, bytes]:
    return {name: (root / ".dvc" / name).read_bytes() for name in ("config", "config.local")
            if (root / ".dvc" / name).is_file()}


def test_with_no_remote_configure_writes_the_declared_one_to_config_local_only(tmp_path):
    root = _repo(tmp_path, remote=False)
    repo = _entry(root, service=True, flags=", private = true")  # an input too: the file is never committed
    committed = (root / ".dvc" / "config").read_bytes()

    answer = DvcBackend().configure(repo)

    assert answer.state is DataStatus.READY
    assert answer.diagnostics == ("wrote the default remote 'cgitsync' (alias store-1) to .dvc/config.local",)
    local = (root / ".dvc" / "config.local").read_text(encoding="utf-8")
    assert f"url = {SERVICE_URL}" in local and "verify = true" in local and "remote = cgitsync" in local
    assert (root / ".dvc" / "config").read_bytes() == committed
    assert _git(root, "status", "--porcelain") == ""
    assert DvcBackend().configure(repo).diagnostics == ()  # now the declared one: nothing more


def test_the_declared_remote_is_left_alone(tmp_path):
    root = _repo(tmp_path, remote=False)
    _dvc(root, "remote", "add", "-q", "--default", "store", SERVICE_URL)
    _dvc(root, "remote", "modify", "-q", "store", "verify", "true")
    before = _configs(root)

    answer = DvcBackend().configure(_entry(root, service=True))

    assert (answer.state, answer.diagnostics) == (DataStatus.READY, ())
    assert _configs(root) == before


def test_a_different_remote_is_kept_and_reported_without_its_address(tmp_path):
    root = _repo(tmp_path, remote=False)
    _dvc(root, "remote", "add", "-q", "--default", "store", SERVICE_URL)
    # config.local silently overrides the committed config: the remote DVC would use is this one
    _dvc(root, "remote", "add", "-q", "--local", "--default", "mine", "ssh://10.1.2.3/elsewhere")
    _dvc(root, "remote", "modify", "-q", "--local", "mine", "ask_password", "true")
    before = _configs(root)

    answer = DvcBackend().configure(_entry(root, service=True))
    said = " ".join(answer.diagnostics)

    assert answer.state is DataStatus.READY and _configs(root) == before
    assert f"'mine' is not the declared service {SERVICE_URL} : it is kept" in said
    assert "no verify = true" in said and "ask_password" in said
    assert "10.1.2.3" not in said and "elsewhere" not in said


def test_remotes_without_a_default_are_reported_and_nothing_is_written(tmp_path):
    root = _repo(tmp_path, remote=False)
    _dvc(root, "remote", "add", "-q", "other", str(tmp_path / "somewhere"))
    before = _configs(root)

    answer = DvcBackend().configure(_entry(root, service=True))

    assert answer.state is DataStatus.REMOTE_UNAVAILABLE and "none is the default" in answer.diagnostics[0]
    assert _configs(root) == before


def test_nothing_is_written_when_git_does_not_ignore_config_local(tmp_path):
    root = _repo(tmp_path, remote=False)
    (root / ".dvc" / ".gitignore").write_text("/tmp\n/cache\n", encoding="utf-8")
    before = _configs(root)

    answer = DvcBackend().configure(_entry(root, service=True))

    assert answer.state is DataStatus.FAILED and "does not ignore" in answer.diagnostics[0]
    assert _configs(root) == before


def test_a_missing_dvc_directory_is_reported_and_never_borrowed_from_a_parent(tmp_path):
    parent = _repo(tmp_path, remote=False)
    child = parent / "child"
    child.mkdir()
    _git(child, "init", "-q")
    before = _configs(parent)

    answer = DvcBackend().configure(_entry(child, service=True))

    assert answer.state is DataStatus.FAILED and "has no .dvc/ directory" in answer.diagnostics[0]
    assert not (child / ".dvc").exists() and _configs(parent) == before


# --- SSH: nothing DVC prints about a server reaches an answer ------------------------------


def test_an_ssh_remote_that_does_not_answer_is_unavailable_and_no_address_is_repeated(tmp_path, monkeypatch):
    """asyncssh reads ``$HOME/.ssh/config``: the alias points at a closed port here, and DVC's error names it."""
    root = _repo(tmp_path, remote=False)
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "config").write_text(
        "Host store-1\n  HostName 127.0.0.1\n  Port 1\n  User nobody\n  ConnectTimeout 5\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    runner = DataRunner()
    monkeypatch.setattr(runner, "ssh_alias_resolves", lambda alias, cwd: True)  # ssh ignores $HOME
    backend, repo = DvcBackend(runner=runner), _entry(root, service=True)
    assert backend.configure(repo).state is DataStatus.READY

    answers = [backend.inspect(repo, offline=False), backend.publish(repo, revisions=())]
    (root / "a.csv").unlink()
    _lose_cache(root)
    answers.append(backend.materialize(repo, allow_network=True))

    for answer in answers:
        assert answer.state is DataStatus.REMOTE_UNAVAILABLE, answer
        assert "127.0.0.1" not in " ".join(answer.diagnostics)
