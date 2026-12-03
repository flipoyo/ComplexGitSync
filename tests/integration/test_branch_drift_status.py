"""``status`` after a hand ``git checkout``: the node is ``[BRANCH-DRIFT]``, the tree is not READY (PairGateOwnerBypass, P5)."""

from __future__ import annotations

from test_close_branch import _git, _loaded, _two_repo_workspace

from ComplexGitSync.git_repo.git_repo import SyncState
from ComplexGitSync.tree.branch_drift import BranchDrift


def test_status_shows_the_drifted_node_alone_and_the_tree_is_not_ready(tmp_path):
    tree = _two_repo_workspace(tmp_path)
    assert "ready=true" in _loaded(tree["snapshot"]).status()

    _git(tree["config"], "checkout", "-b", "by-hand")
    client = _loaded(tree["snapshot"])
    text = client.status()

    drift_lines = [line for line in text.splitlines() if "[BRANCH-DRIFT]" in line]
    assert len(drift_lines) == 1 and ".conf" in drift_lines[0]
    assert "[BRANCH-DRIFT] br=demo, checked out by-hand" in drift_lines[0]
    assert "unmeasured=1" in text
    assert "ready=false" in text
    registry = client.get_dependency_registry()
    assert [r.sync_state for r in registry.values() if r.sync_state is SyncState.BRANCH_DRIFT] == [SyncState.BRANCH_DRIFT]
    assert BranchDrift.nodes(registry, client.git_runner)[0].live == "by-hand"


def test_a_tree_on_its_recorded_branches_is_not_marked(tmp_path):
    tree = _two_repo_workspace(tmp_path)
    assert "[BRANCH-DRIFT]" not in _loaded(tree["snapshot"]).status()
