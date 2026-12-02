"""SharedMainBranch on real repositories, the shape of CaWaQS: a root on ``4X``, a library on ``cawaqs_4X``.

On the project's ``main`` the library is on its own ``main``, shared with every project that uses it, and no
``cawaqs`` or ``cawaqs_main`` branch is made. The old line of ``main`` is reported and never touched. No network:
bare remotes.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from ComplexGitSync import ComplexGitSyncClient
from ComplexGitSync.errors import ConfigValidationError, GitSyncError
from ComplexGitSync.orchestre.installer import Installer
from ComplexGitSync.tree.cgs_format import CgsDocument
from ComplexGitSync.tree.old_main_line import OldMainLine
from ComplexGitSync.tree.settings import UseCase

IDENT = ("-c", "user.email=t@example.test", "-c", "user.name=Tester")


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", "-c", "protocol.file.allow=always", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _seed(tmp_path: Path, name: str, dev_branch: str) -> Path:
    remote = tmp_path / f"{name}-remote.git"
    _git(tmp_path, "init", "--bare", "-b", "main", remote.as_posix())
    seed = tmp_path / f"{name}-seed"
    seed.mkdir()
    _git(seed, "init", "-b", "main")
    (seed / "README.md").write_text(f"{name}\n", encoding="utf-8")
    _git(seed, "add", ".")
    _git(seed, *IDENT, "commit", "-m", "init")
    _git(seed, "remote", "add", "origin", remote.as_posix())
    _git(seed, "push", "origin", "main")
    _git(seed, "checkout", "-b", dev_branch)
    (seed / "dev.txt").write_text("dev work\n", encoding="utf-8")
    _git(seed, "add", ".")
    _git(seed, *IDENT, "commit", "-m", "dev work")
    _git(seed, "push", "origin", dev_branch)
    return remote


@pytest.fixture
def caw(tmp_path, monkeypatch):
    """A tree on ``4X`` whose library is on ``cawaqs_4X``, and the commit-clean root a user starts a merge from."""
    remotes = {"cawaqs": _seed(tmp_path, "cawaqs", "4X"), "lib": _seed(tmp_path, "lib", "cawaqs_4X")}
    spec = tmp_path / "cawaqs.cgs"
    spec.write_text(
        'project = { name = "cawaqs", default_branch = "4X" }\nrepos = [\n'
        '  { repository = "github:o/cawaqs", relative_path = ".", fallback_branch = "main", nested_config = "disabled" },\n'
        '  { repository = "github:o/lib", relative_path = "src/lib", fallback_branch = "main", nested_config = "disabled" },\n]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(Installer, "_use_case_of", lambda self, cgshome: UseCase.STANDALONE)
    client = ComplexGitSyncClient()
    monkeypatch.setattr(client, "_build_remote_url", lambda entry: str(remotes[entry.project_name]))
    client.bootstrap(spec, "cawaqs", cgs_path=tmp_path / "w")
    root = tmp_path / "w" / "cawaqs"
    _git(root, "add", "-A")
    _git(root, *IDENT, "commit", "-m", "install files")
    return client, root, root / "src" / "lib"


def test_a_cgs_that_writes_branch_on_an_entry_is_refused_by_name():
    with pytest.raises(ConfigValidationError, match=r"removed key 'branch'; use 'default_branch'"):
        CgsDocument.from_dict({"project": "demo", "repos": [{"repository": "github:o/demo", "branch": "x"}]}).validate()


def test_the_merge_of_the_development_line_into_main_goes_into_each_libraries_own_main(caw):
    client, root, lib = caw

    client.branch("main")
    plan = {p.name: (p.source, p.target) for p in client.merge_into_plan("4X", "main")}

    assert plan == {"lib": ("cawaqs_4X", "main"), "cawaqs": ("4X", "main")}
    assert _git(lib, "branch", "--format=%(refname:short)").split() == sorted({"cawaqs_4X", "main"})  # no `cawaqs`, no `cawaqs_main`


def test_the_merge_runs_and_leaves_no_project_branch_in_the_library(caw):
    client, root, lib = caw
    client.branch("main")

    client.merge_into("4X", "main")

    assert (lib / "dev.txt").is_file() and _git(lib, "branch", "--show-current") == "main"
    assert not {"cawaqs", "cawaqs_main"} & set(_git(lib, "branch", "--format=%(refname:short)").split())


def test_an_old_project_branch_with_commits_main_lacks_is_reported_and_never_touched(caw):
    client, root, lib = caw
    client.branch("main")
    _git(lib, "branch", "cawaqs", "main")  # the old line of main, before 9.0.0
    _git(lib, "checkout", "-q", "cawaqs")
    (lib / "old.txt").write_text("old line\n", encoding="utf-8")
    _git(lib, "add", ".")
    _git(lib, *IDENT, "commit", "-m", "old line")
    _git(lib, "checkout", "-q", "main")
    tip, main_tip = _git(lib, "rev-parse", "cawaqs"), _git(lib, "rev-parse", "main")

    said = OldMainLine.lines(client.get_dependency_registry(), client.git_runner)

    assert len(said) == 1 and "holds 1 commit on 'cawaqs'" in said[0] and "git -C" in said[0] and "merge cawaqs" in said[0]
    assert (_git(lib, "rev-parse", "cawaqs"), _git(lib, "rev-parse", "main")) == (tip, main_tip)


def test_an_old_project_branch_that_main_already_holds_is_not_reported(caw):
    client, root, lib = caw
    client.branch("main")
    _git(lib, "branch", "cawaqs", "main")

    assert OldMainLine.lines(client.get_dependency_registry(), client.git_runner) == []


# --- MergeIntoOpenLine: the refusal names the command that opens the line ------------------------------------------


def _refusal(client, target):
    with pytest.raises(GitSyncError) as refused:
        client.merge_into("4X", target)
    return str(refused.value)


def test_the_refusal_of_a_line_the_tree_never_opened_names_the_one_command_that_opens_it(caw):
    client, root, lib = caw

    said = _refusal(client, "main")

    assert said.count("cgitsync branch create main") == 1
    assert _git(root, "branch", "--show-current") == "4X"  # nothing moved
    assert "main" not in _git(root, "branch", "--format=%(refname:short)").split()


def test_the_command_the_refusal_names_opens_the_line_and_the_merge_then_runs(caw):
    client, root, lib = caw
    assert "cgitsync branch create main" in _refusal(client, "main")

    client.branch("main")
    client.merge_into("4X", "main")

    assert (lib / "dev.txt").is_file() and _git(root, "branch", "--show-current") == "main"


def test_a_target_the_root_does_not_hold_keeps_the_typing_mistake_wording_and_creates_nothing(caw):
    client, root, lib = caw
    before = _git(lib, "branch", "--format=%(refname:short)")

    said = _refusal(client, "mian")

    assert "branch create" not in said and "typing mistake" in said
    assert _git(lib, "branch", "--format=%(refname:short)") == before


def test_a_root_that_holds_the_remotes_main_still_gets_the_one_command(caw):
    client, root, lib = caw
    _git(root, "fetch", "-q", "origin", "main:refs/remotes/origin/main")  # a clone that holds the remote's main, as a full clone does

    said = _refusal(client, "main")

    assert said.count("cgitsync branch create main") == 1


def test_the_dry_run_prints_the_same_note(caw, capsys):
    from ComplexGitSync.cli.expert import _execute_merge_into

    client, root, lib = caw
    _git(root, "fetch", "-q", "origin", "main:refs/remotes/origin/main")  # the root holds the remote's main, as a full clone does

    _execute_merge_into(
        client, scope_value="writable", source_branch="4X", target_branch="main",
        private=False, all_writable=False, ff_only=False, no_ff=False, dry_run=True,
    )

    assert "'cgitsync branch create main' opens it in every repository" in capsys.readouterr().out
