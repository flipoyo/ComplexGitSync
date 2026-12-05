"""The closing report of initialise, bootstrap, pull and release load names an old project branch that main lacks."""

from __future__ import annotations

import test_shared_main_branch_trees as shared
from test_shared_main_branch_trees import IDENT, _git

from ComplexGitSync.cli import _shared
from ComplexGitSync.cli.old_main_notice import announce

caw = shared.caw


def _old_line(lib):
    _git(lib, "branch", "cawaqs", "main")
    _git(lib, "checkout", "-q", "cawaqs")
    (lib / "old.txt").write_text("old line\n", encoding="utf-8")
    _git(lib, "add", ".")
    _git(lib, *IDENT, "commit", "-m", "old line")
    _git(lib, "checkout", "-q", "main")


def _state(root, lib):
    return (
        _git(lib, "rev-parse", "cawaqs"), _git(lib, "rev-parse", "main"), _git(lib, "status", "--porcelain"),
        _git(lib, "ls-remote", "origin"), _git(lib, "branch", "--format=%(refname:short)"),
    )


def _check(said, lib):
    assert said.count("holds 1 commit on 'cawaqs'") == 1
    assert said.count(f"git -C {lib} checkout main && git -C {lib} merge cawaqs") == 1
    assert "lib holds" in said


def test_install_commands_name_the_old_line_once_and_touch_nothing(caw, capsys):
    client, root, lib = caw
    client.branch("main")
    _old_line(lib)
    before = _state(root, lib)
    capsys.readouterr()
    for command in ("bootstrap", "initialise"):
        announce(client, command)
        _check(capsys.readouterr().err, lib)
    assert _state(root, lib) == before


def test_pull_and_release_load_name_it_too(caw, capsys, monkeypatch):
    client, root, lib = caw
    client.branch("main")
    _old_line(lib)
    monkeypatch.chdir(root)
    client.pull(root.parent.parent / "cawaqs.cgs")
    before = _state(root, lib)  # the pull itself may move main; the notice must not
    capsys.readouterr()
    for command in ("pull", "release-load"):
        announce(client, command)
        _check(capsys.readouterr().err, lib)
    assert _state(root, lib) == before


def test_another_command_prints_nothing(caw, capsys):
    client, root, lib = caw
    client.branch("main")
    _old_line(lib)
    capsys.readouterr()
    for command in ("status", "push", "checkout"):
        announce(client, command)
    assert capsys.readouterr().err == ""


def test_no_old_branch_or_one_main_holds_prints_nothing(caw, capsys):
    client, root, lib = caw
    client.branch("main")
    capsys.readouterr()
    announce(client, "bootstrap")
    _git(lib, "branch", "cawaqs", "main")
    announce(client, "pull")
    assert capsys.readouterr().err == ""


def test_run_with_logging_ends_with_the_notice(caw, capsys, monkeypatch):
    client, root, lib = caw
    client.branch("main")
    _old_line(lib)
    monkeypatch.chdir(root)
    capsys.readouterr()
    code = _shared._run_with_logging(command_name="pull", source=root / "cawaqs.gts", runner=lambda c, source: 0, client=client)
    err = capsys.readouterr().err
    assert code == 0
    _check(err, lib)
