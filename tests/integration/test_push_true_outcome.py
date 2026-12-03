"""PairGateOwnerBypass P4: a push says what it did, with real Git.

Three repositories, a bare remote each (``support/trees.py``). The drift refusal is another lane's;
here the operation layer reports the true outcome of every planned repository.
"""

from __future__ import annotations

import pytest
from support.trees import VISIT_ORDER, git, loaded, remote_head, three_repo_tree

from ComplexGitSync.errors import GitSyncError
from ComplexGitSync.tree.operations.preflight import Preflight
from ComplexGitSync.tree.operations.push import PushOperation
from ComplexGitSync.tree.operations.push_outcome import PushNotComplete


def test_a_push_with_something_to_send_is_pushed_and_one_with_nothing_is_up_to_date(tmp_path):
    tree = three_repo_tree(tmp_path)
    client = loaded(tree["snapshot"])
    client.push()
    assert [o.result for o in client.last_write_outcomes] == ["pushed"] * 3

    again = loaded(tree["snapshot"])
    again.push()
    assert [o.result for o in again.last_write_outcomes] == ["up-to-date"] * 3
    assert not any(o.acted for o in again.last_write_outcomes)
    assert all(o.branch == "main" and o.remote == "origin" for o in again.last_write_outcomes)


def test_a_hand_checkout_after_bootstrap_is_refused_by_the_drift_guard_and_no_remote_moves(tmp_path):
    tree = three_repo_tree(tmp_path)
    before = {name: remote_head(tree[f"remote_{name}"]) for name in VISIT_ORDER}
    for name in VISIT_ORDER:
        git(tree[f"path_{name}"], "checkout", "-b", "4X")

    with pytest.raises(GitSyncError, match="push refused, nothing was touched"):
        loaded(tree["snapshot"]).push()

    assert {name: remote_head(tree[f"remote_{name}"]) for name in VISIT_ORDER} == before


def test_past_preflight_a_recorded_branch_that_is_not_checked_out_is_skipped_never_pushed(tmp_path, monkeypatch):
    """The operation layer on its own: the report stays true even when nothing refuses first."""
    tree = three_repo_tree(tmp_path)
    before = {name: remote_head(tree[f"remote_{name}"]) for name in VISIT_ORDER}
    for name in VISIT_ORDER:
        git(tree[f"path_{name}"], "checkout", "-b", "4X")
    client = loaded(tree["snapshot"])
    monkeypatch.setattr(Preflight, "run_preflight_checks", staticmethod(lambda *args, **kwargs: None))

    with pytest.raises(PushNotComplete) as refused:
        PushOperation.push_tree(client.get_dependency_registry(), client.git_runner)

    outcomes = refused.value.outcomes
    assert [o.result for o in outcomes] == ["skipped"] * 3
    assert not any(o.acted for o in outcomes)
    assert all("recorded branch 'main' is not the checked-out branch '4X'" in o.reason for o in outcomes)
    assert "pushed: 0." in str(refused.value) and "(3 of 3 planned)" in str(refused.value)
    assert {name: remote_head(tree[f"remote_{name}"]) for name in VISIT_ORDER} == before
