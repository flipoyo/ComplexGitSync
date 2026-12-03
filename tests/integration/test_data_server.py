"""DvcBackend S3 and S5 on real Git repositories: no address leaves in clear, and an install says what answers.

Local bare remotes; no DVC and no network. The install runs the real ``DvcBackend`` over a runner that
starts nothing, so what an install says about an alias is what the backend says.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from support.fake_data_backend import FakeDataBackend

from ComplexGitSync import ComplexGitSyncClient
from ComplexGitSync.cli import data_notice
from ComplexGitSync.errors import GitSyncError
from ComplexGitSync.git_repo.data_runner import DataRun, DataRunner
from ComplexGitSync.orchestre.installer import Installer
from ComplexGitSync.tree.branch_drift import BranchDrift
from ComplexGitSync.tree.data_result import DataStatus
from ComplexGitSync.tree.dvc_backend import DvcBackend
from ComplexGitSync.tree.settings import UseCase

GIT = ("-c", "user.email=t@example.test", "-c", "user.name=Tester")
ADDRESS = "10.20.30.40"
SERVICE = 'service = { alias = "store-1", path = "/srv/dvc/forcing" }'


@pytest.fixture(autouse=True)
def _identity(monkeypatch):
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "Tester")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "t@example.test")


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *GIT, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _seed(tmp_path: Path, name: str, files: dict[str, str]) -> Path:
    remote = tmp_path / f"{name}-remote.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", remote.as_posix())
    seed = tmp_path / f"{name}-seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    for path, text in files.items():
        (seed / path).parent.mkdir(parents=True, exist_ok=True)
        (seed / path).write_text(text, encoding="utf-8")
    _git(seed, "add", "-A", "-f")
    _git(seed, "commit", "-qm", "initial")
    _git(seed, "push", "-q", remote.as_posix(), "main")
    return remote


def _install(tmp_path: Path, monkeypatch, *, data: str = "", files=None, client=None):
    remotes = {
        "root": _seed(tmp_path, "root", files or {"README.md": "root\n"}),
        "data": _seed(tmp_path, "data", {"README.md": "data\n", ".dvc/config": "", ".dvc/.gitignore": "/config.local\n"}),
    }
    cgs = tmp_path / "twin.cgs"
    cgs.write_text(f"""
project = {{ name = "twin", default_branch = "main" }}
repos = [
    {{ repository = "github:owner/root", relative_path = ".", nested_config = "disabled" }},
    {{ repository = "github:owner/data", relative_path = "data-repo", nested_config = "disabled"{data} }},
]
""", encoding="utf-8")
    monkeypatch.setattr(Installer, "_use_case_of", lambda self, cgshome: UseCase.STANDALONE)
    client = client or ComplexGitSyncClient()
    monkeypatch.setattr(client, "_build_remote_url", lambda entry: str(remotes[entry.project_name]))
    client.bootstrap(cgs, "twin", cgs_path=tmp_path / "one")
    root = tmp_path / "one" / "twin"
    client.branch("main")
    client.checkout("main")
    return client, root


def _write(root: Path, path: str, text: str) -> None:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text, encoding="utf-8")


def _head(root: Path) -> str:
    return _git(root, "rev-parse", "HEAD")


# --- S3: commit and push ------------------------------------------------------------------


@pytest.mark.parametrize(("path", "text"), [
    ("pixi.toml", f'[tasks]\ncopy = "scp x {ADDRESS}:/srv"\n'),
    ("sub dir/other.cgs", f'# the server is {ADDRESS}\n'),
    ("state.gts", f'url = "{ADDRESS}"\n'),
    (".dvc/config", f"['remote \"x\"']\n    host = {ADDRESS}\n"),
    (".dvc/config", "['remote \"x\"']\n    url = ssh://data.provider.example/srv\n"),
])
def test_commit_refuses_an_address_names_the_line_and_never_repeats_it(tmp_path, monkeypatch, path, text):
    client, root = _install(tmp_path, monkeypatch)
    _write(root, path, text)
    before = _head(root)

    with pytest.raises(GitSyncError) as caught:
        client.commit("add a file")

    message = str(caught.value)
    assert f"{path}:{len(text.splitlines())} " in message and "SSH alias" in message
    assert ADDRESS not in message and "provider.example" not in message
    assert _head(root) == before


def test_what_is_not_refused(tmp_path, monkeypatch):
    client, root = _install(tmp_path, monkeypatch)
    _write(root, "pixi.toml", 'homepage = "https://dvc.example.com/doc"\n# HostName 192.0.2.10\n')
    _write(root, ".dvc/config", "['remote \"x\"']\n    url = ssh://store-1/srv/dvc\n")
    _write(root, "notes.md", f"a file this check does not read: {ADDRESS}\n")
    before = _head(root)

    client.commit("add files")
    client.push()

    assert _head(root) != before


def test_push_refuses_a_commit_made_outside_cgitsync_even_after_a_later_one_removed_the_line(tmp_path, monkeypatch):
    client, root = _install(tmp_path, monkeypatch)
    _write(root, "pixi.toml", f"# {ADDRESS}\n")
    _git(root, "add", "pixi.toml")
    _git(root, "commit", "-qm", "outside")
    _write(root, "pixi.toml", "# gone\n")
    _git(root, "commit", "-qam", "removed")

    with pytest.raises(GitSyncError, match=r"in the commits to push: pixi\.toml:1 \(an IPv4 address\)") as caught:
        client.push()
    assert ADDRESS not in str(caught.value)


def test_tag_refuses_to_push_a_commit_that_adds_an_address(tmp_path, monkeypatch):
    client, root = _install(tmp_path, monkeypatch)
    remote = Path(_git(root, "remote", "get-url", "origin"))
    published = _git(remote, "rev-parse", "main")
    _write(root, "pixi.toml", f"# {ADDRESS}\n")
    _git(root, "add", "-A")  # tag wants a clean worktree, the install's own .gitignore included
    _git(root, "commit", "-qm", "outside")

    with pytest.raises(GitSyncError, match=r"tag preflight failed.*pixi\.toml:1 \(an IPv4 address\)") as caught:
        client.tag("v1")

    assert ADDRESS not in str(caught.value)
    assert _git(remote, "rev-parse", "main") == published
    assert _git(remote, "tag", "--list") == "" and _git(root, "tag", "--list") == ""


def test_push_judges_the_branch_it_sends_not_the_one_checked_out(tmp_path, monkeypatch):
    """``push`` sends the branch the tree recorded, whatever plain Git has checked out since."""
    client, root = _install(tmp_path, monkeypatch)
    remote = Path(_git(root, "remote", "get-url", "origin"))
    published = _git(remote, "rev-parse", "main")
    _git(root, "branch", "other")
    _write(root, "pixi.toml", f"# {ADDRESS}\n")
    _git(root, "add", "pixi.toml")
    _git(root, "commit", "-qm", "outside")
    _git(root, "checkout", "-q", "other")
    data = root / "data-repo"
    _git(data, "checkout", "-qb", "twin_other")  # the whole tree switched alike, so no alignment check stops it
    # A tree switched by hand is refused as a whole by the drift guard (P7); this tests what the push
    # operation itself judges, so the guard is held off here.
    monkeypatch.setattr(BranchDrift, "guard", staticmethod(lambda *args, **kwargs: None))

    with pytest.raises(GitSyncError, match=r"in the commits to push: pixi\.toml:1 \(an IPv4 address\)"):
        client.push()

    assert _git(remote, "rev-parse", "main") == published


def test_the_first_commit_of_a_history_no_remote_has_is_read_too(tmp_path, monkeypatch):
    client, root = _install(tmp_path, monkeypatch)
    _git(root, "checkout", "-q", "--orphan", "fresh")
    _write(root, "pixi.toml", f"# {ADDRESS}\n")
    _git(root, "add", "pixi.toml")
    _git(root, "commit", "-qm", "a root commit")

    from ComplexGitSync.git_repo.git_repo import RepoScope
    from ComplexGitSync.tree.operations.address_guard import AddressGuard
    found = AddressGuard.diagnostics(client.get_dependency_registry(), client.git_runner, scope=RepoScope.PROJECT,
                                     staged=False)

    assert len(found) == 1 and "pixi.toml:1 (an IPv4 address)" in found[0].message


def test_a_line_only_another_remote_holds_is_still_new_to_the_one_pushed_to(tmp_path, monkeypatch):
    client, root = _install(tmp_path, monkeypatch)
    mirror = tmp_path / "mirror.git"
    _git(tmp_path, "init", "-q", "--bare", mirror.as_posix())
    _write(root, "pixi.toml", f"# {ADDRESS}\n")
    _git(root, "add", "pixi.toml")
    _git(root, "commit", "-qm", "outside")
    _git(root, "remote", "add", "mirror", mirror.as_posix())
    _git(root, "push", "-q", "mirror", "HEAD:refs/heads/main")

    with pytest.raises(GitSyncError, match="in the commits to push"):
        client.push()


@pytest.mark.parametrize("failing", ["rev-list", "diff"])
def test_a_check_that_cannot_read_the_changes_refuses_them(tmp_path, monkeypatch, failing):
    client, root = _install(tmp_path, monkeypatch)
    _write(root, "code.txt", "x\n")
    real = type(client.git_runner)._query
    from ComplexGitSync.git_repo.git_repo import RepoScope
    from ComplexGitSync.tree.operations.address_guard import AddressGuard
    if failing == "rev-list":
        _git(root, "add", "code.txt")
        _git(root, "commit", "-qm", "one to send")

    def broken(self, *args, cwd=None):
        if failing in args:
            return subprocess.CompletedProcess(args, 128, "", "fatal")
        return real(self, *args, cwd=cwd)

    monkeypatch.setattr(type(client.git_runner), "_query", broken)

    with pytest.raises(GitSyncError, match="could not read the changes"):
        AddressGuard.diagnostics(client.get_dependency_registry(), client.git_runner, scope=RepoScope.PROJECT,
                                 staged=failing == "diff")


def test_an_address_already_pushed_blocks_nothing(tmp_path, monkeypatch):
    client, root = _install(tmp_path, monkeypatch, files={"pixi.toml": f"# {ADDRESS}\n"})
    _write(root, "pixi.toml", f"# {ADDRESS}\n# another line\n")

    client.commit("edit beside it")
    client.push()


def test_a_merge_of_pushed_work_is_not_new(tmp_path, monkeypatch):
    client, root = _install(tmp_path, monkeypatch)
    start = _head(root)
    _git(root, "checkout", "-qb", "other")
    _write(root, "old.cgs", f"# {ADDRESS}\n")
    _git(root, "add", "old.cgs")
    _git(root, "commit", "-qm", "already on the remote")
    _git(root, "push", "-q", "origin", "other")
    _git(root, "checkout", "-q", "main")
    assert _head(root) == start
    _write(root, "mine.txt", "x\n")
    _git(root, "add", "mine.txt")
    _git(root, "commit", "-qm", "mine")
    _git(root, "merge", "-q", "--no-ff", "-m", "merge", "other")

    client.push()


# --- S5: what an install says -------------------------------------------------------------


class _NoProcess(DataRunner):
    """DVC "installed" and nothing started: no remote is configured yet.

    ``ssh -G`` is answered with what the real one prints, so the real parsing reads an address: the documentation
    one with a snippet, and the alias itself without.
    """

    ADDRESS = "192.0.2.10"

    def __init__(self, *, resolves: bool):
        self.resolves, self.listing = resolves, ""

    def dvc_available(self):
        return True

    def _run(self, argv, *, cwd, timeout):
        if argv[0] == "ssh":
            return DataRun(0, f"user dvc\nhostname {self.ADDRESS if self.resolves else argv[-1]}\nport 22\n")
        words = list(argv[4:])
        if words[:2] == ["remote", "add"]:
            self.listing = f".dvc/config.local\tremote.cgitsync.url={words[-1]}\n.dvc/config.local\tcore.remote=cgitsync\n"
        elif words[:2] == ["remote", "modify"]:
            self.listing += ".dvc/config.local\tremote.cgitsync.verify=true\n"
        return DataRun(0, self.listing if words[0] == "config" else "{}")


def _installed_with_dvc(tmp_path, monkeypatch, *, resolves: bool):
    runner = _NoProcess(resolves=resolves)
    client = ComplexGitSyncClient()
    client.orchestre.data_manager.register("dvc", lambda: DvcBackend(runner=runner, git=client.git_runner))
    monkeypatch.setattr(DvcBackend, "_tracks_data", lambda self, repo: True)
    return _install(tmp_path, monkeypatch, data=f', data = {{ backend = "dvc", {SERVICE} }}', client=client)


def _everything_written(root: Path) -> str:
    return "".join(path.read_text(encoding="utf-8", errors="replace")
                   for path in (root / ".cgitsync").rglob("*") if path.is_file())


def test_with_no_snippet_the_install_ends_ready_and_names_the_alias_and_the_include_line(tmp_path, monkeypatch, capsys):
    client, root = _installed_with_dvc(tmp_path, monkeypatch, resolves=False)

    data_notice.announce(client, "bootstrap")
    said = capsys.readouterr().err

    assert client.get_tree_state().lifecycle_state == "READY"
    assert [report.state for report in client.data_reports] == [DataStatus.REMOTE_UNAVAILABLE]
    assert "data: root:data-repo (dvc): REMOTE_UNAVAILABLE" in said
    assert "alias 'store-1'" in said and "Include" in said and "the Git tree is installed" in said
    assert "wrote the default remote 'cgitsync' (alias store-1)" in said


def test_with_the_snippet_the_install_says_the_remote_answers(tmp_path, monkeypatch, capsys):
    client, root = _installed_with_dvc(tmp_path, monkeypatch, resolves=True)

    data_notice.announce(client, "bootstrap")
    said = capsys.readouterr().err

    assert [report.state for report in client.data_reports] == [DataStatus.READY]
    assert "the remote answers" in said and "the Git tree is installed" not in said
    written = said + _everything_written(root)
    assert 'alias = "store-1"' in written  # the State records the alias and the path
    assert _NoProcess.ADDRESS not in written  # ssh -G printed it; nothing kept it
    assert _NoProcess.ADDRESS not in "".join(" ".join(r.diagnostics) for r in client.data_reports)


def test_without_dvc_one_line_says_so_and_the_install_still_finishes(tmp_path, monkeypatch, capsys):
    runner = DataRunner()
    monkeypatch.setattr(runner, "dvc_available", lambda: False)
    client = ComplexGitSyncClient()
    client.orchestre.data_manager.register("dvc", lambda: DvcBackend(runner=runner))
    client, _ = _install(tmp_path, monkeypatch, data=', data = { backend = "dvc" }', client=client)

    # no service is declared, so configure has nothing to set up, and the question is what says DVC is missing
    assert [(r.state, r.step) for r in client.data_reports] == [(DataStatus.UNSUPPORTED, "inspect")]
    data_notice.announce(client, "bootstrap")
    assert capsys.readouterr().err.count("data: root:data-repo") == 1


def test_a_git_only_install_says_nothing_about_data_and_asks_no_backend(tmp_path, monkeypatch, capsys):
    fake = FakeDataBackend()
    client = ComplexGitSyncClient()
    client.orchestre.data_manager.register("dvc", lambda: fake)
    client, _ = _install(tmp_path, monkeypatch, client=client)

    data_notice.announce(client, "bootstrap")

    assert client.data_reports == () and fake.calls == [] and capsys.readouterr().err == ""


def test_an_install_configures_before_it_asks(tmp_path, monkeypatch):
    fake = FakeDataBackend()
    client = ComplexGitSyncClient()
    client.orchestre.data_manager.register("dvc", lambda: fake)
    _install(tmp_path, monkeypatch, data=', data = { backend = "dvc" }', client=client)

    assert fake.methods() == ["configure", "materialize", "inspect"]
    assert fake.calls[-1][2] == {"offline": False}


def test_a_locked_snippet_repository_adds_the_unlock_hint(tmp_path, monkeypatch):
    fake = FakeDataBackend(states={"inspect": DataStatus.REMOTE_UNAVAILABLE})
    client = ComplexGitSyncClient()
    client.orchestre.data_manager.register("dvc", lambda: fake)
    from ComplexGitSync.git_repo.git_crypt import GitCrypt
    monkeypatch.setattr(GitCrypt, "state", lambda self, path: GitCrypt.LOCKED if Path(path).name == "twin" else None)
    client, _ = _install(tmp_path, monkeypatch, data=', data = { backend = "dvc" }', client=client)

    assert client.data_reports[0].diagnostics[-1].endswith("unlock twin")
