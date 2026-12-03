"""``commit --human [REASON]``: a person commits past the pair gate, and only it (PairGateOwnerBypass, P1).

Real Git on the one-repository DevSpec tree of ``test_commit_message``. The ledger half reads the entry the
command writes, since the reason rides in its ``argv``.
"""

from __future__ import annotations

import inspect
import sys
from pathlib import Path

import pytest
from test_commit_message import _git, _tree
from test_ticket_gate import _GATED, _archive_in

from ComplexGitSync.cli import main as cli_main
from ComplexGitSync.errors import GitSyncError
from ComplexGitSync.tree.human_override import HUMAN_REASON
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

    assert "Gated" in str(refused.value) and "--human" not in str(refused.value)
    assert _git(root, "rev-parse", "HEAD") == before


def test_with_the_flag_the_commit_goes_through_and_says_why_the_gate_was_skipped(tmp_path, capsys):
    client, root = _gated(tmp_path)

    client.commit(MESSAGE, human="hand merge")

    assert "pair gate skipped by a human: hand merge\n" in capsys.readouterr().out
    assert _GATED in _git(root, "show", "--name-only", "--format=", "HEAD")
    assert "hand merge" not in _git(root, "log", "-1", "--format=%B")


@pytest.mark.parametrize("reason", ["", "   ", "\n"])
def test_a_blank_reason_is_refused_before_anything_is_read(tmp_path, reason):
    client, root = _gated(tmp_path)
    before = _git(root, "rev-parse", "HEAD")

    with pytest.raises(GitSyncError, match="--human needs a reason or none"):
        client.commit(MESSAGE, human=reason)

    assert _git(root, "rev-parse", "HEAD") == before


def test_the_message_policy_still_applies_under_the_flag(tmp_path):
    client, root = _gated(tmp_path)
    before = _git(root, "rev-parse", "HEAD")

    with pytest.raises(GitSyncError, match="AgentConduct.md"):
        client.commit("a message with no project prefix", human="hand merge")

    assert _git(root, "rev-parse", "HEAD") == before


def test_nothing_sets_the_override_by_default(tmp_path, monkeypatch):
    from ComplexGitSync.orchestre import ComplexGitSyncClient

    params = inspect.signature(ComplexGitSyncClient.commit).parameters
    assert params["human"].default is None and "owner_override" not in params
    client, _ = _gated(tmp_path)
    with pytest.raises(GitSyncError, match="Gated"):
        client.git(None, "commit", MESSAGE)


def test_the_cli_keeps_the_reason_in_the_run_log_and_in_the_ledger_entry(tmp_path, monkeypatch, capsys):
    client, root = _gated(tmp_path)
    argv = ["commit", MESSAGE, "--human", "hand merge", "--gts", str(tmp_path / "demo.gts")]
    monkeypatch.setattr(sys, "argv", ["cgitsync", *argv])

    code = cli_main(argv)

    assert code == 0
    assert "pair gate skipped by a human: hand merge" in capsys.readouterr().out
    log = "\n".join(path.read_text(encoding="utf-8") for path in (root / ".cgitsync" / "logs").glob("*.log"))
    assert "human" in log and "hand merge" in log
    entries = LedgerStore(root / ".cgitsync" / "lgr").read_all_entries()
    assert entries and "hand merge" in entries[-1].argv and "--human" in entries[-1].argv
    assert "hand merge" not in _git(root, "log", "-1", "--format=%B")


def test_the_cli_refuses_a_blank_reason_and_the_gate_without_it(tmp_path, capsys):
    _, root = _gated(tmp_path)
    snapshot = str(tmp_path / "demo.gts")

    assert cli_main(["commit", MESSAGE, "--human", " ", "--gts", snapshot]) == 1
    assert "--human needs a reason or none" in capsys.readouterr().err
    assert cli_main(["commit", MESSAGE, "--gts", snapshot]) == 1
    err = capsys.readouterr().err
    assert "Launch the orchestrator" in err and "--human" not in err


def test_human_alone_logs_the_default_reason(tmp_path, monkeypatch, capsys):
    client, root = _gated(tmp_path)
    argv = ["commit", MESSAGE, "--human", "--gts", str(tmp_path / "demo.gts")]
    monkeypatch.setattr(sys, "argv", ["cgitsync", *argv])

    assert cli_main(argv) == 0

    assert f"pair gate skipped by a human: {HUMAN_REASON}" in capsys.readouterr().out
    log = "\n".join(path.read_text(encoding="utf-8") for path in (root / ".cgitsync" / "logs").glob("*.log"))
    assert HUMAN_REASON in log
    assert HUMAN_REASON not in _git(root, "log", "-1", "--format=%B")


def test_the_old_flag_is_gone_and_help_still_prints(tmp_path, capsys):
    snapshot = str(tmp_path / "demo.gts")
    with pytest.raises(SystemExit) as exited:
        cli_main(["commit", MESSAGE, "--owner-override", "x", "--gts", snapshot])
    assert exited.value.code == 2
    capsys.readouterr()
    with pytest.raises(SystemExit) as helped:
        cli_main(["commit", "--help"])
    assert helped.value.code == 0
    assert "--human" in capsys.readouterr().out
