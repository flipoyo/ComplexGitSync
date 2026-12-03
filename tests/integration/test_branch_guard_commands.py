"""Every write command refuses a drifted tree, and `branch adopt` takes it back (PairGateOwnerBypass, P6 and P7).

Three real repositories, a bare remote each (``support/trees.py``). One repository is checked out by hand on a
branch the snapshot does not record, and published, so ``branch adopt`` can take it.
"""

from __future__ import annotations

import pytest
from support.trees import ORDER, git, loaded, remote_head, remote_tags, three_repo_tree

from ComplexGitSync.cli import main as cli_main
from ComplexGitSync.errors import GitSyncError

#: The root is on the line `4X`; every other repository is on `<project>_4X`, as the branch-naming contract has it.
LINE = {"demo": "4X", "alpha": "demo_4X", "beta": "demo_4X"}

WRITE_COMMANDS = {
    "commit": lambda client: client.commit("work by hand"),
    "push": lambda client: client.push(),
    "merge": lambda client: client.merge("main"),
    "merge --into": lambda client: client.merge_into("4X", "main"),
    "tag": lambda client: client.tag("v1"),
    "release freeze": lambda client: client.freeze_release("a release by hand"),
}


def _drifted(tmp_path, *, publish: bool = True):
    """A tree whose repositories were all checked out on ``4X`` by hand, as in a hand merge; published unless *publish* is false."""
    tree = three_repo_tree(tmp_path)
    for name in ORDER:
        branch = LINE[name]
        git(tree[f"path_{name}"], "checkout", "-b", branch)
        if publish:
            git(tree[f"path_{name}"], "push", "origin", branch)
    return tree


def _state(tree):
    """Everything a refused command must leave as it was: each HEAD and branch, each remote's HEAD, the tags."""
    return (
        {n: (git(tree[f"path_{n}"], "rev-parse", "HEAD"), git(tree[f"path_{n}"], "branch", "--show-current")) for n in ORDER},
        {n: (remote_head(tree[f"remote_{n}"]), remote_tags(tree[f"remote_{n}"])) for n in ORDER},
        {n: git(tree[f"path_{n}"], "status", "--porcelain") for n in ORDER},
    )


@pytest.mark.parametrize("command", list(WRITE_COMMANDS))
def test_a_write_command_refuses_a_drifted_tree_and_touches_nothing(tmp_path, command):
    tree = _drifted(tmp_path)
    (tree["path_demo"] / "dirty.txt").write_text("a change a commit would take\n", encoding="utf-8")
    before = _state(tree)

    with pytest.raises(GitSyncError) as refused:
        WRITE_COMMANDS[command](loaded(tree["snapshot"]))

    text = str(refused.value)
    assert text.startswith(f"{command} refused, nothing was touched")
    assert all(f"  - {name} " in text for name in ORDER)
    assert "br=main, checked out demo_4X" in text and "br=main, checked out 4X" in text and "cgitsync branch adopt" in text
    assert _state(tree) == before


def test_add_and_status_still_run_on_a_drifted_tree(tmp_path):
    tree = _drifted(tmp_path)
    (tree["path_demo"] / "dirty.txt").write_text("staged\n", encoding="utf-8")
    client = loaded(tree["snapshot"])

    client.add()

    assert "dirty.txt" in git(tree["path_demo"], "diff", "--cached", "--name-only")
    assert "[BRANCH-DRIFT]" in client.status()


def test_branch_adopt_without_apply_shows_the_plan_and_changes_nothing(tmp_path, capsys):
    tree = _drifted(tmp_path)
    snapshots = sorted(p.name for p in tree["root"].glob(".cgitsync/**/*.gts"))
    before = (_state(tree), tree["snapshot"].read_bytes())

    plan = loaded(tree["snapshot"]).branch_adopt()
    code = cli_main(["branch", "adopt", "--gts", str(tree["snapshot"])])

    assert sorted((row.drift.repo.name, row.drift.live, row.taken) for row in plan.rows) == [(n, LINE[n], True) for n in ORDER]
    out = capsys.readouterr().out
    assert code == 0 and "alpha" in out and "would take" in out and "nothing was changed" in out
    assert (_state(tree), tree["snapshot"].read_bytes()) == before
    assert sorted(p.name for p in tree["root"].glob(".cgitsync/**/*.gts")) == snapshots


def test_branch_adopt_apply_writes_a_snapshot_on_which_every_node_is_aligned_again(tmp_path, capsys):
    tree = _drifted(tmp_path)
    before = _state(tree)

    code = cli_main(["branch", "adopt", "--apply", "--gts", str(tree["snapshot"])])

    assert code == 0 and "took" in capsys.readouterr().out
    assert _state(tree) == before  # no checkout, merge or push
    written = max(tree["root"].glob(".cgitsync/**/*.gts"), key=lambda p: p.stat().st_mtime)
    text = loaded(written).status()
    assert "[BRANCH-DRIFT]" not in text and "ready=true" in text
    log = "\n".join(p.read_text(encoding="utf-8") for p in (tree["root"] / ".cgitsync" / "logs").glob("*.log"))
    assert '"event": "branch_adopt"' in log.replace("'", '"') or "branch_adopt" in log


def test_a_detached_node_is_reported_and_not_taken_and_the_run_ends_in_error(tmp_path, capsys):
    tree = three_repo_tree(tmp_path)
    git(tree["path_alpha"], "checkout", "--detach")
    git(tree["path_beta"], "checkout", "-b", "demo_4X")
    git(tree["path_beta"], "push", "origin", "demo_4X")

    code = cli_main(["branch", "adopt", "--apply", "--gts", str(tree["snapshot"])])

    captured = capsys.readouterr()
    assert code == 1
    assert "detached HEAD" in captured.out and "took" in captured.out
    assert "alpha" in captured.err and "not taken" in captured.err
    written = max(tree["root"].glob(".cgitsync/**/*.gts"), key=lambda p: p.stat().st_mtime)
    status = loaded(written).status()
    assert status.count("[BRANCH-DRIFT]") == 1 and "detached" in status  # beta was taken, alpha was not


def test_a_branch_the_remote_lacks_is_not_taken(tmp_path, capsys):
    tree = _drifted(tmp_path, publish=False)
    git(tree["path_demo"], "push", "origin", "4X")  # the root's line is published; the leaves' are not

    code = cli_main(["branch", "adopt", "--apply", "--gts", str(tree["snapshot"])])

    captured = capsys.readouterr()
    assert code == 1 and "branch 'demo_4X' is not on the remote" in captured.out
    assert "alpha" in captured.err and "beta" in captured.err and "demo" not in captured.err.split("not taken")[1]


def test_adopt_needs_no_ready_tree_and_never_calls_the_guard(tmp_path, monkeypatch):
    from ComplexGitSync.tree.branch_drift import BranchDrift

    tree = _drifted(tmp_path)
    called = []
    monkeypatch.setattr(BranchDrift, "guard", staticmethod(lambda *args, **kwargs: called.append(args)))

    client = loaded(tree["snapshot"])
    assert client.branch_adopt().taken and not called


@pytest.mark.parametrize("command", ["commit", "push", "merge", "merge --into", "tag", "release freeze"])
def test_after_branch_adopt_apply_the_command_runs(tmp_path, command):
    tree = _drifted(tmp_path)
    loaded(tree["snapshot"]).branch_adopt(apply=True)
    if command == "commit":
        (tree["path_demo"] / "dirty.txt").write_text("change\n", encoding="utf-8")
    client = loaded(max(tree["root"].glob(".cgitsync/**/*.gts"), key=lambda p: p.stat().st_mtime))

    WRITE_COMMANDS[command](client)

    if command == "commit":
        assert "work by hand" in git(tree["path_demo"], "log", "-1", "--format=%s")
    if command == "tag":
        assert remote_tags(tree["remote_demo"]) == ["v1"]
    if command == "release freeze":
        assert remote_tags(tree["remote_demo"]) == ["demo-1"]


def test_guard_is_called_once_and_first_by_each_command(tmp_path, monkeypatch):
    from ComplexGitSync.tree.branch_drift import BranchDrift

    tree = three_repo_tree(tmp_path)
    seen = []
    monkeypatch.setattr(BranchDrift, "guard", staticmethod(lambda tree_, runner, command: seen.append(command)))
    for name in ("commit", "push", "merge", "merge --into", "tag"):
        try:
            WRITE_COMMANDS[name](loaded(tree["snapshot"]))
        except GitSyncError:
            pass
    assert seen == ["commit", "push", "merge", "merge --into", "tag"]  # one call each, none from a command's inner steps
