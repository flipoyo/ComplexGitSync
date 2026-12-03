"""``commit --owner-override "<reason>"``: the owner commits past the pair gate, and only it (PairGateOwnerBypass, P1).

Real Git on the one-repository DevSpec tree of ``test_commit_message``. The ledger half reads the entry the
command writes, since the reason rides in its ``argv``.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from test_commit_message import _git, _tree
from test_ticket_gate import _GATED, _archive_in

from ComplexGitSync.cli import main as cli_main
from ComplexGitSync.errors import GitSyncError
from ComplexGitSync.tree.memory.ledger_store import LedgerStore

MESSAGE = "ComplexGitSync-3.3.0 Archives the Gated ticket by hand."


def _gated(tmp_path: Path):
    """A DevSpec tree with a ticket in its archive that no record counts for, and a workspace folder for the ledger."""
    client, root = _tree(tmp_path, devspec=True)
    archive = _archive_in(root)
    (archive / _GATED).write_text("# Gated\n")
    (root / ".cgitsync").mkdir()
    (root / ".gitignore").write_text(".cgitsync/\n")
    return client, root


def test_without_the_flag_the_gate_refuses_and_never_names_the_flag(tmp_path):
    client, root = _gated(tmp_path)
    before = _git(root, "rev-parse", "HEAD")

    with pytest.raises(GitSyncError) as refused:
        client.commit(MESSAGE)

    assert "Gated" in str(refused.value) and "--owner-override" not in str(refused.value)
    assert _git(root, "rev-parse", "HEAD") == before


def test_with_the_flag_the_commit_goes_through_and_says_why_the_gate_was_skipped(tmp_path, capsys):
    client, root = _gated(tmp_path)

    client.commit(MESSAGE, owner_override="hand merge")

    assert "pair gate skipped by the owner: hand merge\n" in capsys.readouterr().out
    assert _GATED in _git(root, "show", "--name-only", "--format=", "HEAD")
    assert "hand merge" not in _git(root, "log", "-1", "--format=%B")


@pytest.mark.parametrize("reason", ["", "   ", "\n"])
def test_a_blank_reason_is_refused_before_anything_is_read(tmp_path, reason):
    client, root = _gated(tmp_path)
    before = _git(root, "rev-parse", "HEAD")

    with pytest.raises(GitSyncError, match="--owner-override needs a reason"):
        client.commit(MESSAGE, owner_override=reason)

    assert _git(root, "rev-parse", "HEAD") == before


def test_the_message_policy_still_applies_under_the_flag(tmp_path):
    client, root = _gated(tmp_path)
    before = _git(root, "rev-parse", "HEAD")

    with pytest.raises(GitSyncError, match="AgentConduct.md"):
        client.commit("a message with no project prefix", owner_override="hand merge")

    assert _git(root, "rev-parse", "HEAD") == before


def test_nothing_sets_the_override_by_default(tmp_path, monkeypatch):
    import inspect

    from ComplexGitSync.orchestre import ComplexGitSyncClient

    assert inspect.signature(ComplexGitSyncClient.commit).parameters["owner_override"].default is None
    client, _ = _gated(tmp_path)
    with pytest.raises(GitSyncError, match="Gated"):
        client.git(None, "commit", MESSAGE)


def test_the_cli_keeps_the_reason_in_the_run_log_and_in_the_ledger_entry(tmp_path, monkeypatch, capsys):
    client, root = _gated(tmp_path)
    argv = ["commit", MESSAGE, "--owner-override", "hand merge", "--gts", str(tmp_path / "demo.gts")]
    monkeypatch.setattr(sys, "argv", ["cgitsync", *argv])

    code = cli_main(argv)

    assert code == 0
    assert "pair gate skipped by the owner: hand merge" in capsys.readouterr().out
    log = "\n".join(path.read_text(encoding="utf-8") for path in (root / ".cgitsync" / "logs").glob("*.log"))
    assert "owner_override" in log and "hand merge" in log
    entries = LedgerStore(root / ".cgitsync" / "lgr").read_all_entries()
    assert entries and "hand merge" in entries[-1].argv and "--owner-override" in entries[-1].argv
    assert "hand merge" not in _git(root, "log", "-1", "--format=%B")


def test_the_cli_refuses_a_blank_reason_and_the_gate_without_it(tmp_path, capsys):
    _, root = _gated(tmp_path)
    snapshot = str(tmp_path / "demo.gts")

    assert cli_main(["commit", MESSAGE, "--owner-override", " ", "--gts", snapshot]) == 1
    assert "--owner-override needs a reason" in capsys.readouterr().err
    assert cli_main(["commit", MESSAGE, "--gts", snapshot]) == 1
    err = capsys.readouterr().err
    assert "Launch the orchestrator" in err and "--owner-override" not in err
