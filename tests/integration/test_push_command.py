"""`cgitsync push` says what it pushed: one event per repository, a true count, an error for one not pushed (PairGateOwnerBypass, P4 and P8)."""

from __future__ import annotations

import json
import stat
from pathlib import Path

from support.trees import VISIT_ORDER, git, loaded, remote_head, three_repo_tree

from ComplexGitSync.cli import main as cli_main
from ComplexGitSync.tree.memory.ledger_store import LedgerStore


def _events(root: Path, name: str) -> list[dict]:
    """The run-log events called *name*, from every log of the workspace."""
    found = []
    for log in sorted((root / ".cgitsync" / "logs").glob("*.log")):
        for line in log.read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("event") == name:
                found.append(event)
    return found


def _refuse_pushes(remote: Path) -> None:
    hook = remote / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho 'rejected by the remote' >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(hook.stat().st_mode | stat.S_IEXEC)


def _written(root: Path) -> tuple[int, int]:
    """How many States and ledger entries the workspace holds."""
    return len(list(root.glob(".cgitsync/**/*.gts"))), len(LedgerStore(root / ".cgitsync" / "lgr").read_all_entries())


def test_a_push_logs_one_event_per_repository_and_counts_what_moved(tmp_path, capsys):
    tree = three_repo_tree(tmp_path)

    code = cli_main(["push", "--gts", str(tree["snapshot"])])

    assert code == 0
    pushed = _events(tree["root"], "push_repo")
    assert [(e["repo"], e["branch"], e["remote"], e["result"]) for e in pushed] == [(n, "main", "origin", "pushed") for n in VISIT_ORDER]
    assert _events(tree["root"], "push_end")[-1]["pushed"] == 3

    cli_main(["push", "--gts", str(tree["snapshot"])])  # nothing left to send: nothing is counted as pushed
    assert _events(tree["root"], "push_end")[-1]["pushed"] == 0
    assert {e["result"] for e in _events(tree["root"], "push_repo")[3:]} == {"up-to-date"}


def test_a_repository_whose_push_is_refused_ends_the_run_in_error_after_the_others_were_pushed(tmp_path, capsys):
    tree = three_repo_tree(tmp_path)
    _refuse_pushes(tree["remote_alpha"])
    before = _written(tree["root"])

    code = cli_main(["push", "--gts", str(tree["snapshot"])])

    captured = capsys.readouterr()
    assert code == 1
    assert "push finished with repositories not pushed (1 of 3 planned)" in captured.err
    assert "alpha" in captured.err and "failed" in captured.err and "pushed: 2." in captured.err
    assert remote_head(tree["remote_beta"]) == git(tree["path_beta"], "rev-parse", "HEAD")
    assert remote_head(tree["remote_demo"]) == git(tree["path_demo"], "rev-parse", "HEAD")
    assert remote_head(tree["remote_alpha"]) != git(tree["path_alpha"], "rev-parse", "HEAD")
    results = {e["repo"]: e["result"] for e in _events(tree["root"], "push_repo")}
    assert results == {"beta": "pushed", "alpha": "failed", "demo": "pushed"}
    assert _events(tree["root"], "push_end")[-1]["pushed"] == 2
    assert _written(tree["root"]) == before  # no State and no ledger entry on that path
    end = _events(tree["root"], "command_end")[-1]
    assert end["status"] == "error" and "alpha" in end["error"]


def test_the_client_keeps_every_outcome_of_a_push_that_did_not_complete(tmp_path):
    import pytest

    from ComplexGitSync.tree.operations.push_outcome import PushNotComplete

    tree = three_repo_tree(tmp_path)
    _refuse_pushes(tree["remote_beta"])
    client = loaded(tree["snapshot"])

    with pytest.raises(PushNotComplete) as refused:
        client.push()

    assert [o.result for o in refused.value.outcomes] == ["failed", "pushed", "pushed"]
    assert [o.result for o in client.last_write_outcomes] == ["failed", "pushed", "pushed"]


def test_push_prints_the_pending_self_history_note_when_no_repository_is_adopted(tmp_path, capsys):
    tree = three_repo_tree(tmp_path)
    pending = tree["root"] / ".cgitsync" / ".self-history"
    pending.mkdir(parents=True)
    (pending / "0123456789ab.toml").write_text("x = 1\n", encoding="utf-8")

    code = cli_main(["push", "--gts", str(tree["snapshot"])])

    out = capsys.readouterr().out
    assert code == 0
    assert "note: 1 self-history record(s) exist only in this Operating Space" in out
    assert "cgitsync self-history adopt" in out


def test_push_prints_no_note_without_pending_records(tmp_path, capsys):
    tree = three_repo_tree(tmp_path)

    cli_main(["push", "--gts", str(tree["snapshot"])])

    assert "self-history record" not in capsys.readouterr().out
