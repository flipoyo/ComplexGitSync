"""`merge --strategy-option` and the note a plain `merge --into` prints (PairGateOwnerBypass, P3), through the command line.

Real Git, on the two-repository tree of ``test_merge_into``: the project on ``feature``/``main`` and its
private/local configuration repository on ``demo_feature``/``demo``.
"""

from __future__ import annotations

from test_merge_into import _git, _loaded, _tree

from ComplexGitSync.cli import main as cli_main

NOTE = (
    "note: private/local repositories still on their feature line: conf. "
    "Finish them with: cgitsync merge feature --into main --private (or pass --all next time)."
)


def _conflict(tree):
    """`work.txt` differs on `main` and on `feature`: a conflict only `-X` can settle."""
    _git(tree["root"], "checkout", "main")
    (tree["root"] / "work.txt").write_text("main's version\n", encoding="utf-8")
    _git(tree["root"], "add", "work.txt")
    _git(tree["root"], "commit", "-m", "work.txt on main")
    _git(tree["root"], "checkout", "feature")


def _run(tree, *args):
    return cli_main(["merge", *args, "--gts", str(tree["snapshot"])])


def test_the_plain_form_and_its_dry_run_name_the_private_repositories_it_leaves_behind(tmp_path, capsys):
    tree = _tree(tmp_path)

    assert _run(tree, "feature", "--into", "main", "--dry-run") == 0
    dry = capsys.readouterr().out
    assert NOTE in dry
    assert _git(tree["config"], "branch", "--show-current") == "demo_feature"  # nothing moved

    assert _run(tree, "feature", "--into", "main") == 0
    assert NOTE in capsys.readouterr().out
    assert _git(tree["root"], "branch", "--show-current") == "main"
    assert _git(tree["config"], "branch", "--show-current") == "demo_feature"  # the plain form's meaning is unchanged


def test_the_note_names_the_command_that_finishes_them_and_it_does(tmp_path, capsys):
    tree = _tree(tmp_path)
    _run(tree, "feature", "--into", "main")
    capsys.readouterr()
    _git(tree["root"], "checkout", "feature")  # the tree is back on the source line, as before the run

    assert _run(tree, "feature", "--into", "main", "--private") == 0

    assert "note: private/local" not in capsys.readouterr().out
    assert _git(tree["config"], "branch", "--show-current") == "demo"


def test_all_and_private_print_no_note(tmp_path, capsys):
    for flag in ("--all", "--private"):
        (tmp_path / flag.strip("-")).mkdir()
        tree = _tree(tmp_path / flag.strip("-"))
        _run(tree, "feature", "--into", "main", flag, "--dry-run")
        assert "note: private/local" not in capsys.readouterr().out


def test_the_all_form_leaves_no_split(tmp_path, capsys):
    tree = _tree(tmp_path)

    assert _run(tree, "feature", "--into", "main", "--all") == 0

    assert _git(tree["root"], "branch", "--show-current") == "main"
    assert _git(tree["config"], "branch", "--show-current") == "demo"
    assert "note: private/local" not in capsys.readouterr().out


def test_a_conflict_blocks_without_a_strategy_and_the_plan_states_it_with_one(tmp_path, capsys):
    tree = _tree(tmp_path)
    _conflict(tree)

    assert _run(tree, "feature", "--into", "main", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "conflicts" in out and "refused=true" in out and "[-X" not in out

    assert _run(tree, "feature", "--into", "main", "--dry-run", "--strategy-option", "theirs") == 0
    out = capsys.readouterr().out
    assert "demo: main <- feature [-X theirs]" in out and "refused=true" not in out

    assert _run(tree, "feature", "--into", "main", "--strategy-option", "theirs") == 0
    assert (tree["root"] / "work.txt").read_text(encoding="utf-8") == "feature\n"


def test_ours_keeps_the_branch_merged_into_and_a_plain_merge_states_the_strategy_per_repository(tmp_path, capsys):
    tree = _tree(tmp_path)
    _conflict(tree)  # the tree is on `feature`; `main` conflicts with it

    assert _run(tree, "main", "--dry-run", "--strategy-option", "ours") == 0
    assert "demo <- main [-X ours]" in capsys.readouterr().out

    assert _run(tree, "main", "--strategy-option", "ours") == 0
    assert (tree["root"] / "work.txt").read_text(encoding="utf-8") == "feature\n"


def test_the_client_passes_the_strategy_to_the_plans_and_the_merge(tmp_path):
    tree = _tree(tmp_path)
    _conflict(tree)
    client = _loaded(tree["snapshot"])

    assert [p.status for p in client.merge_into_plan("feature", "main")] == ["conflicts"]
    plan = client.merge_into_plan("feature", "main", strategy_option="theirs")
    assert [(p.status, p.strategy_option) for p in plan] == [("merge", "theirs")]


def test_strategy_option_and_resolve_do_not_go_together(tmp_path, capsys):
    tree = _tree(tmp_path)

    assert _run(tree, "feature", "--resolve", "--strategy-option", "ours") == 1
    assert "cannot be combined" in capsys.readouterr().err
