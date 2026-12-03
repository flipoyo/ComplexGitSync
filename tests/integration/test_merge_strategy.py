"""A side for conflicts in ``merge --into`` and what a plain run leaves behind (PairGateOwnerBypass, lane MERGE).

Real Git throughout, on the two-repository tree of ``test_merge_into``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_merge_into import _git, _loaded, _tree

from ComplexGitSync.errors import GitSyncError
from ComplexGitSync.tree.operations import MergeOperation


def _diverge(repo: Path, target: str, source: str, name: str, text: str | None) -> None:
    """Change *name* on *target* (``None`` deletes it), then return to *source*."""
    _git(repo, "checkout", target)
    if text is None:
        _git(repo, "rm", name)
    else:
        (repo / name).write_text(text, encoding="utf-8")
        _git(repo, "add", name)
    _git(repo, "commit", "-m", f"{name} on {target}")
    _git(repo, "checkout", source)


def _run(client, strategy_option=None):
    return MergeOperation.merge_into_tree(
        client.get_dependency_registry(),
        client.git_runner,
        "feature",
        "main",
        strategy_option=strategy_option,
    )


def _repo(client, name):
    return next(r for r in client.get_dependency_registry().values() if r.name == name)


def test_all_merges_every_private_line_into_its_target_in_one_run(tmp_path):
    tree = _tree(tmp_path)
    _diverge(tree["config"], "demo", "demo_feature", "on-demo.txt", "demo only\n")

    outcomes = _loaded(tree["snapshot"]).merge_into("feature", "main", all_writable=True)

    assert {row.name: (row.source, row.target, row.status) for row in outcomes} == {
        "conf": ("demo_feature", "demo", "merge"),
        "demo": ("feature", "main", "fast-forward"),
    }
    assert _git(tree["config"], "branch", "--show-current") == "demo"
    assert (tree["config"] / "work.txt").is_file() and (tree["config"] / "on-demo.txt").is_file()
    assert _git(tree["root"], "branch", "--show-current") == "main"


def test_a_conflict_is_refused_without_a_strategy_and_settled_with_one(tmp_path):
    tree = _tree(tmp_path)
    _diverge(tree["root"], "main", "feature", "work.txt", "main's version\n")

    with pytest.raises(GitSyncError, match="conflicts"):
        _run(_loaded(tree["snapshot"]))
    assert _git(tree["root"], "branch", "--show-current") == "feature"

    plans = _run(_loaded(tree["snapshot"]), "theirs")

    assert [(p.status, p.strategy_option) for p in plans] == [("merge", "theirs")]
    assert (tree["root"] / "work.txt").read_text(encoding="utf-8") == "feature\n"


def test_ours_keeps_the_target_side(tmp_path):
    tree = _tree(tmp_path)
    _diverge(tree["root"], "main", "feature", "work.txt", "main's version\n")

    _run(_loaded(tree["snapshot"]), "ours")

    assert (tree["root"] / "work.txt").read_text(encoding="utf-8") == "main's version\n"


def test_a_conflict_the_option_cannot_settle_is_still_refused(tmp_path):
    tree = _tree(tmp_path)
    (tree["root"] / "README.md").write_text("changed on feature\n", encoding="utf-8")
    _git(tree["root"], "commit", "-am", "README on feature")
    _diverge(tree["root"], "main", "feature", "README.md", None)

    with pytest.raises(GitSyncError, match="conflicts"):
        _run(_loaded(tree["snapshot"]), "theirs")
    assert _git(tree["root"], "branch", "--show-current") == "feature"


def test_every_plan_of_a_run_carries_the_strategy_and_a_plain_run_carries_none(tmp_path):
    tree = _tree(tmp_path)
    client = _loaded(tree["snapshot"])
    registry = client.get_dependency_registry()

    plan = MergeOperation.merge_into_status(
        _repo(client, "conf"), client.git_runner, "feature", "main", tree=registry, strategy_option="ours"
    )
    [plain] = client.merge_into_plan("feature", "main")

    assert plan.strategy_option == "ours"
    assert plain.strategy_option is None


def test_merge_status_settles_a_conflict_with_a_strategy(tmp_path):
    tree = _tree(tmp_path)
    _diverge(tree["root"], "main", "feature", "work.txt", "main's version\n")
    client = _loaded(tree["snapshot"])
    registry = client.get_dependency_registry()
    root = _repo(client, "demo")
    _git(tree["root"], "checkout", "main")

    plain = MergeOperation.merge_status(root, client.git_runner, "feature", tree=registry)
    theirs = MergeOperation.merge_status(root, client.git_runner, "feature", tree=registry, strategy_option="theirs")

    assert plain[1] == "conflicts"
    assert theirs[1] == "merge"


def test_left_behind_names_the_private_repositories_a_project_run_skips(tmp_path):
    tree = _tree(tmp_path)
    client = _loaded(tree["snapshot"])
    registry, runner = client.get_dependency_registry(), client.git_runner

    assert MergeOperation.left_behind(registry, runner, "feature", "main") == ("conf",)
    assert [row.name for row in client.merge_into("feature", "main")] == ["demo"]
    assert MergeOperation.left_behind(registry, runner, "feature", "main") == ("conf",)
    assert MergeOperation.left_behind_note(("conf",), "feature", "main") == (
        "note: private/local repositories still on their feature line: conf. "
        "Finish them with: cgitsync merge feature --into main --private (or pass --all next time)."
    )

    client.merge_into("feature", "main", private=True)
    assert MergeOperation.left_behind(registry, runner, "feature", "main") == ()
