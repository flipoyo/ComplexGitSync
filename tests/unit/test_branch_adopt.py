"""Tests for tree/operations/branch_adopt.py (needs the DRIFT lane's tree/branch_drift.py)."""

from __future__ import annotations

from pathlib import Path

from ComplexGitSync.git_repo.git_repo import (
    NodeType,
    RefKind,
    RepoLifecycleState,
    SyncState,
    WorkingRepo,
)
from ComplexGitSync.tree.branch_drift import Drift
from ComplexGitSync.tree.git_tree import WorkingGitTree
from ComplexGitSync.tree.operations.branch_adopt import AdoptPlan, AdoptRow, BranchAdopt


def _repo(repo_id: str, parent: str | None, path: Path) -> WorkingRepo:
    return WorkingRepo(
        repo_id=repo_id,
        name=repo_id,
        node_type=NodeType.ROOT if parent is None else NodeType.LEAF,
        parent_id=parent,
        absolute_path=path,
        relative_path=Path("."),
        current_ref_kind=RefKind.BRANCH,
        current_ref_name="4X",
        resolved_ref_kind=RefKind.BRANCH,
        resolved_ref_name="4X",
        commit_sha="old",
        repo_lifecycle_state=RepoLifecycleState.READY,
        sync_state=SyncState.BRANCH_DRIFT,
    )


class _Runner:
    """Every read the real BranchDrift and GitTreeBranches make: branch, HEAD, remote-tracking ref."""

    def __init__(self, live: dict[Path, str | None], remote: set[tuple[Path, str]] = frozenset()):
        self.live = live
        self.remote = remote

    def current_branch(self, repo_path):
        return self.live[Path(repo_path)]

    def rev_parse_head(self, repo_path):
        return f"sha-{Path(repo_path).name}"

    def ref_sha(self, repo_path, ref):
        branch = ref.removeprefix("refs/remotes/origin/")
        return "x" if (Path(repo_path), branch) in self.remote else None


def _tree(tmp_path: Path) -> WorkingGitTree:
    tree = WorkingGitTree()
    tree.add(_repo("root", None, tmp_path))
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        tree.add(_repo(name, "root", tmp_path / name))
    return tree


def _plan(tree: WorkingGitTree, tmp_path: Path) -> AdoptPlan:
    runner = _Runner(
        {tmp_path: "4X", tmp_path / "a": "main", tmp_path / "b": None},
        {(tmp_path / "a", "main")},
    )
    return BranchAdopt.plan(tree, runner)


def test_plan_takes_a_branch_on_the_remote_and_refuses_a_detached_head(tmp_path):
    plan = _plan(_tree(tmp_path), tmp_path)
    assert [d.repo.repo_id for d in plan.taken] == ["a"]
    assert [r.reason for r in plan.refused] == ["detached HEAD"]


def test_plan_refuses_a_branch_absent_from_the_remote(tmp_path):
    tree = _tree(tmp_path)
    runner = _Runner({tmp_path: "4X", tmp_path / "a": "wip", tmp_path / "b": "4X"})
    plan = BranchAdopt.plan(tree, runner)
    assert plan.taken == ()
    assert plan.refused[0].reason == "branch 'wip' is not on the remote"


def test_plan_changes_nothing(tmp_path):
    tree = _tree(tmp_path)
    _plan(tree, tmp_path)
    assert tree.get("a").resolved_ref_name == "4X"
    assert tree.get("a").sync_state == SyncState.BRANCH_DRIFT


def test_apply_records_the_live_branch_of_taken_nodes_only(tmp_path):
    tree = _tree(tmp_path)
    assert _plan(tree, tmp_path).apply(tree) == 1
    a, b = tree.get("a"), tree.get("b")
    assert (a.current_ref_name, a.resolved_ref_name, a.commit_sha) == ("main", "main", "sha-a")
    assert a.resolved_ref_kind == RefKind.BRANCH
    assert a.sync_state == SyncState.ALIGNED
    assert (b.resolved_ref_name, b.sync_state) == ("4X", SyncState.BRANCH_DRIFT)


def test_empty_plan_applies_to_zero(tmp_path):
    tree = _tree(tmp_path)
    plan = BranchAdopt.plan(tree, _Runner({tmp_path: "4X", tmp_path / "a": "4X", tmp_path / "b": "4X"}))
    assert plan.rows == () and plan.apply(tree) == 0


def test_row_defaults_to_no_reason(tmp_path):
    tree = _tree(tmp_path)
    assert AdoptRow(Drift(tree.get("a"), "4X", "m", "c", True), True).reason == ""
