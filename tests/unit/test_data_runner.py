"""DvcBackend A1 and A2, with no DVC: the process boundary, and what the backend asks it to run.

No test here starts DVC. The runner is exercised with this interpreter and a fake ``Popen``; the backend
with a recording runner, so every command it builds can be read.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

from ComplexGitSync import ComplexGitSyncClient
from ComplexGitSync.git_repo.data_runner import DataRun, DataRunner
from ComplexGitSync.tree.cgs_format import CgsDocument
from ComplexGitSync.tree.data_command import DataCommand, DataPhase
from ComplexGitSync.tree.data_manager import DataManager
from ComplexGitSync.tree.data_result import DataStatus
from ComplexGitSync.tree.dvc_backend import DvcBackend
from ComplexGitSync.tree.dvc_remote import DvcRemote
from ComplexGitSync.tree.registry import RegistryTranslator

CGS = """
project = "twin"
repos = [
    "gitlab:owner/twin",
    { repository = "gitlab:owner/results", relative_path = "results", data = { backend = "dvc", service = { alias = "store-1", path = "/srv/dvc" } } },
]
"""
LISTING = ".dvc/config\tremote.cgitsync.url=ssh://store-1/srv/dvc\n.dvc/config\tremote.cgitsync.verify=true\n.dvc/config\tcore.remote=cgitsync\n"


def _repo(tmp_path):
    path = tmp_path / "project.cgs"
    path.write_text(CGS, encoding="utf-8")
    repo = RegistryTranslator.from_cgs_document(CgsDocument.from_toml(path), path).get("root:results")
    (tmp_path / "results" / ".dvc").mkdir(parents=True, exist_ok=True)
    repo.absolute_path = tmp_path / "results"
    return repo


class _Recorder(DataRunner):
    """DVC "installed", every process recorded and answered from a table; nothing is started."""

    def __init__(self, answers=None, *, available=True, resolves=True):
        self.answers, self.available, self.resolves = answers or {}, available, resolves
        self.started: list[tuple[list[str], str]] = []

    def dvc_available(self):
        return self.available

    def _run(self, argv, *, cwd, timeout):
        self.started.append((list(argv), str(cwd)))
        verb = argv[4] if argv[1:4] == ["-P", "-m", "dvc"] else argv[0]
        if verb == "config":
            return self.answers.get("config", DataRun(0, LISTING))
        if verb == "--version":
            return DataRun(0, "3.67.1\n")
        return self.answers.get(verb, DataRun(0, "{}"))

    def ssh_alias_resolves(self, alias, *, cwd):
        self.started.append((["ssh", alias], str(cwd)))
        return self.resolves


# --- A1: the process boundary ----------------------------------------------------------------


def test_dvc_is_this_interpreters_and_never_imports_from_the_repository():
    assert DataRunner().dvc_command("status", "--json") == [sys.executable, "-P", "-m", "dvc", "status", "--json"]


def test_a_process_is_an_argument_array_in_an_explicit_directory_with_no_prompt(tmp_path, monkeypatch):
    seen = {}

    class Fake:
        returncode = 0

        def __init__(self, argv, **kwargs):
            seen.update(kwargs, argv=argv)

        def communicate(self, timeout=None):
            seen["timeout"] = timeout
            return b"out", b""

    monkeypatch.setattr(subprocess, "Popen", Fake)

    assert DataRunner().dvc("status", cwd=tmp_path, timeout=7) == DataRun(0, "out", "")
    assert isinstance(seen["argv"], list) and seen["cwd"] == str(tmp_path) and "shell" not in seen
    assert seen["stdin"] == subprocess.DEVNULL and seen["timeout"] == 7
    assert seen["env"]["GIT_TERMINAL_PROMPT"] == "0" and seen["env"]["SSH_ASKPASS_REQUIRE"] == "never"


@pytest.mark.parametrize("flag", ["--force", "-f"])
def test_force_is_refused_before_anything_starts(tmp_path, monkeypatch, flag):
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("a process was started"))
    with pytest.raises(ValueError, match="never passes --force"):
        DataRunner().dvc("checkout", flag, cwd=tmp_path)


def test_a_process_that_passes_its_time_limit_is_stopped(tmp_path):
    run = DataRunner()._run([sys.executable, "-c", "import time; time.sleep(60)"], cwd=tmp_path, timeout=0.3)

    assert run.timed_out and not run.ok


def test_a_cancelled_process_is_stopped_and_the_cancellation_passes_through(tmp_path, monkeypatch):
    stopped = []
    monkeypatch.setattr(DataRunner, "_stop", lambda self, process: stopped.append(process.kill()))
    monkeypatch.setattr(subprocess.Popen, "communicate", lambda self, timeout=None: (_ for _ in ()).throw(KeyboardInterrupt))

    with pytest.raises(KeyboardInterrupt):
        DataRunner()._run([sys.executable, "-c", "pass"], cwd=tmp_path, timeout=5)
    assert len(stopped) == 1


def test_a_missing_program_or_directory_is_an_answer(tmp_path):
    assert not DataRunner()._run(["no-such-program-here"], cwd=tmp_path, timeout=5).ran
    assert not DataRunner()._run([sys.executable, "-c", "pass"], cwd=tmp_path / "gone", timeout=5).ran


@pytest.mark.parametrize(("printed", "resolves"), [
    ("hostname 192.0.2.10\nport 22\n", True),
    ("hostname store-1\n", False),  # ssh echoes an alias it does not know, lowercased
])
def test_ssh_g_answers_only_whether_the_alias_resolves(tmp_path, monkeypatch, printed, resolves):
    asked = []
    monkeypatch.setattr(DataRunner, "_run", lambda self, argv, **kw: asked.append(argv) or DataRun(0, printed))

    assert DataRunner().ssh_alias_resolves("Store-1", cwd=tmp_path) is resolves
    assert asked == [["ssh", "-G", "--", "Store-1"]]


def test_no_ssh_means_the_alias_cannot_be_judged(tmp_path, monkeypatch):
    monkeypatch.setattr(DataRunner, "_run", lambda self, argv, **kw: DataRun(ran=False))
    assert DataRunner().ssh_alias_resolves("store-1", cwd=tmp_path) is None


# --- A2: what the backend builds -------------------------------------------------------------


def test_every_call_is_in_the_repository_and_none_carries_force(tmp_path):
    repo = _repo(tmp_path)
    runner = _Recorder()
    backend = DvcBackend(runner=runner)
    manager = DataManager({"dvc": lambda: backend})

    for command in DataCommand:
        for phase in command.phases:
            manager.dispatch(command, repo, phase=phase)

    assert runner.started
    for argv, cwd in runner.started:
        assert cwd == str(repo.absolute_path)
        assert not {"--force", "-f"} & set(argv)


def test_without_dvc_the_answer_names_the_repository_and_the_environment(tmp_path):
    runner = _Recorder(available=False)
    manager = DataManager({"dvc": lambda: DvcBackend(runner=runner)})

    answer = manager.dispatch(DataCommand.STATUS, _repo(tmp_path), phase=DataPhase.INSPECT)

    assert answer.state is DataStatus.UNSUPPORTED and answer.repo == "root:results"
    assert "'dvc' Pixi environment" in answer.diagnostics[0] and "results" in answer.diagnostics[0]
    assert runner.started == [] and manager.versions() == {"dvc": "none"}


def test_the_version_is_asked_once(tmp_path):
    runner = _Recorder()
    manager = DataManager({"dvc": lambda: DvcBackend(runner=runner)})
    for _ in range(3):
        manager.dispatch(DataCommand.STATUS, _repo(tmp_path), phase=DataPhase.INSPECT)
        assert manager.versions() == {"dvc": "3.67.1"}

    assert [argv[-1] for argv, _ in runner.started].count("--version") == 1


def test_an_unresolved_alias_names_it_and_the_include_line_and_reaches_nothing(tmp_path):
    runner = _Recorder(resolves=False)

    answer = DvcBackend(runner=runner).inspect(_repo(tmp_path), offline=False)

    assert answer.state is DataStatus.REMOTE_UNAVAILABLE
    assert "alias 'store-1'" in answer.diagnostics[-1] and "Include" in answer.diagnostics[-1]
    assert not any("--cloud" in argv for argv, _ in runner.started)


def test_an_offline_inspection_asks_ssh_nothing(tmp_path):
    runner = _Recorder()
    DvcBackend(runner=runner).inspect(_repo(tmp_path), offline=True)
    assert not any(argv[0] == "ssh" or "--cloud" in argv for argv, _ in runner.started)


@pytest.mark.parametrize(("said", "state"), [
    ("ERROR: unexpected error - [Errno 111] Connect call failed ('10.9.8.7', 22)", DataStatus.REMOTE_UNAVAILABLE),
    ("ERROR: Can't remove the following unsaved files without confirmation.", DataStatus.DIRTY),
    ("ERROR: Checkout failed for following targets:", DataStatus.MISSING_CACHE),
    ("ERROR: something new at 10.9.8.7", DataStatus.FAILED),
])
def test_a_failed_transfer_is_named_without_dvcs_own_words(tmp_path, said, state):
    runner = _Recorder({"pull": DataRun(1, "", said)})

    answer = DvcBackend(runner=runner).materialize(_repo(tmp_path), allow_network=True)

    assert answer.state is state and "10.9.8.7" not in " ".join(answer.diagnostics)


def test_a_local_failure_repeats_none_of_dvcs_words(tmp_path):
    runner = _Recorder({"config": DataRun(251, "", "ERROR: bad url ssh://me@host.example.com/x on dataserver7")})

    answer = DvcBackend(runner=runner).inspect(_repo(tmp_path), offline=True)

    said = answer.diagnostics[0]
    assert answer.state is DataStatus.FAILED and "exit 251" in said and "not repeated" in said
    assert "example.com" not in said and "dataserver7" not in said


def test_a_kept_remote_is_reported_with_the_whole_declared_url_through_the_manager(tmp_path):
    """The manager scrubs diagnostics, and cuts a bare absolute path down to its file name."""
    listing = ".dvc/config\tremote.other.url=/elsewhere\n.dvc/config\tcore.remote=other\n"
    manager = DataManager({"dvc": lambda: DvcBackend(runner=_Recorder({"config": DataRun(0, listing)}))})

    answer = manager.dispatch(DataCommand.BOOTSTRAP, _repo(tmp_path), phase=DataPhase.CONFIGURE)

    assert "is not the declared service ssh://store-1/srv/dvc : it is kept" in answer.diagnostics[0]


def test_a_file_by_file_check_that_runs_out_of_time_says_so(tmp_path, monkeypatch):
    runner = _Recorder({"data": DataRun(timed_out=True)})
    monkeypatch.setattr(DvcBackend, "_tracks_data", lambda self, repo: True)

    answer = DvcBackend(runner=runner).inspect(_repo(tmp_path), offline=False)

    assert answer.state is DataStatus.REMOTE_UNAVAILABLE and "time limit" in answer.diagnostics[-1]


def test_the_remote_is_what_the_last_level_says():
    remote = DvcRemote.parse(
        "/home/x/.config/dvc/config\tcore.remote=old\n.dvc/config\tremote.old.url=/a\n"
        ".dvc/config\tremote.new.url=ssh://store-1/srv\n.dvc/config.local\tcore.remote=new\n"
        ".dvc/config.local\tremote.new.port=2222\n")

    assert (remote.name, remote.names, remote.ssh_alias) == ("new", ("new", "old"), "store-1")
    from ComplexGitSync.git_repo.data_spec import DataService
    assert not remote.matches(DataService("store-1", "/srv"))  # a port option redirects the same URL


# --- registration --------------------------------------------------------------------------


def test_the_client_registers_dvc_and_imports_it_only_for_a_data_repository():
    """In a fresh interpreter: this process may already hold the module from another test."""
    code = (
        "import sys\n"
        "from ComplexGitSync import ComplexGitSyncClient\n"
        "from ComplexGitSync.tree.data_command import DataCommand\n"
        "from ComplexGitSync.tree.cgs_format import CgsDocument\n"
        "from ComplexGitSync.tree.registry import RegistryTranslator\n"
        "client = ComplexGitSyncClient()\n"
        "document = CgsDocument.from_dict({'project': 'demo', 'repos': ['github:owner/demo']})\n"
        "client.registry = RegistryTranslator.from_cgs_document(document, 'demo.cgs')\n"
        "assert client._data_commands.check_remotes(DataCommand.BOOTSTRAP) == ()\n"
        "assert client.orchestre.data_manager.versions() == {}\n"
        "assert not [name for name in sys.modules if 'dvc' in name or 'data_runner' in name]\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_the_registered_factory_builds_the_dvc_backend(tmp_path):
    client = ComplexGitSyncClient()
    assert isinstance(client.orchestre.data_manager.backend_for(_repo(tmp_path)), DvcBackend)
