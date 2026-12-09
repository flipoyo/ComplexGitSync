"""Unit tests for ``branch_drift`` and the ``.gts`` 1.2 schema (PairGateOwnerBypass, P5 and F4)."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from ComplexGitSync.errors import GitSyncError, UnsupportedSnapshotFormatError
from ComplexGitSync.git_repo.git_repo import (
    AccessProtocol,
    DiscoveryState,
    GitProvider,
    NodeType,
    RefKind,
    RepoLifecycleState,
    SyncState,
    WorkingRepo,
)
from ComplexGitSync.tree.branch_drift import BranchDrift
from ComplexGitSync.tree.git_tree import WorkingGitTree
from ComplexGitSync.tree.gts_document import GtsDocument
from ComplexGitSync.tree.registry import RegistryTranslator


class _Runner:
    """The three reads ``branch_drift`` makes, counted."""

    def __init__(self, branches: dict[Path, str | None], remote: set[str], unreadable: set[Path] | None = None):
        self.branches = branches
        self.remote = remote
        self.unreadable = unreadable or set()
        self.reads: list[Path] = []

    def current_branch(self, repo_path: Path | str) -> str | None:
        self.reads.append(Path(repo_path))
        if Path(repo_path) in self.unreadable:
            raise GitSyncError("unreadable")
        return self.branches.get(Path(repo_path))

    def rev_parse_head(self, repo_path: Path | str) -> str:
        return "1234567890abcdef"

    def ref_sha(self, repo_path: Path | str, ref: str) -> str | None:
        return "abc" if ref.removeprefix("refs/remotes/origin/") in self.remote else None


def _entry(repo_id: str, name: str, node_type: NodeType, parent_id: str | None, path: Path) -> WorkingRepo:
    return WorkingRepo(
        repo_id=repo_id,
        name=name,
        node_type=node_type,
        parent_id=parent_id,
        absolute_path=path,
        relative_path=Path(".") if parent_id is None else Path(name),
        current_ref_kind=RefKind.BRANCH,
        current_ref_name="main",
        target_ref_kind=RefKind.BRANCH,
        target_ref_name="main",
        resolved_ref_kind=RefKind.BRANCH,
        resolved_ref_name="main",
        commit_sha="abc123",
        repo_lifecycle_state=RepoLifecycleState.READY,
        sync_state=SyncState.ALIGNED,
        discovery_state=DiscoveryState.RESOLVED,
        is_reachable=True,
        gitprovider=GitProvider.GITHUB,
        project_owner_name="owner",
        project_name=name,
        access_protocol=AccessProtocol.SSH,
        default_branch="main",
        remote_name="origin",
    )


@pytest.fixture
def tree(tmp_path: Path) -> WorkingGitTree:
    registry = WorkingGitTree()
    root = _entry("root", "Demo", NodeType.ROOT, None, tmp_path)
    registry.add(root)
    registry.add(_entry("root:docs", "docs", NodeType.LEAF, "root", tmp_path / "docs"))
    registry.add(_entry("root:src", "src", NodeType.LEAF, "root", tmp_path / "src"))
    for repo in registry.values():
        repo.absolute_path.mkdir(parents=True, exist_ok=True)
    registry.recompute_tree_state()
    return registry


def _runner(tree: WorkingGitTree, **live: str | None) -> _Runner:
    branches: dict[Path, str | None] = {repo.absolute_path: "main" for repo in tree.values()}
    for name, branch in live.items():
        branches[tree.get(f"root:{name}" if name != "root" else "root").absolute_path] = branch
    return _Runner(branches, remote={"feature"})


def test_aligned_tree_has_no_drift(tree):
    assert BranchDrift.nodes(tree, _runner(tree)) == []


def test_a_hand_checkout_is_a_drift_of_that_node_alone(tree):
    drifts = BranchDrift.nodes(tree, _runner(tree, docs="feature"))
    assert [d.repo.repo_id for d in drifts] == ["root:docs"]
    drift = drifts[0]
    assert (drift.recorded, drift.live, drift.commit, drift.live_on_remote) == ("main", "feature", "1234567890abcdef", True)
    assert BranchDrift.describe(drift) == "br=main, checked out feature"


def test_detached_head_is_a_drift_and_is_described(tree):
    drifts = BranchDrift.nodes(tree, _runner(tree, docs=None))
    assert drifts[0].live is None and not drifts[0].live_on_remote
    assert BranchDrift.describe(drifts[0]) == "br=main, checked out (detached at 1234567)"


def test_a_recorded_tag_is_never_a_drift(tree):
    tree.get("root:docs").resolved_ref_kind = RefKind.TAG
    tree.get("root:docs").resolved_ref_name = "v1"
    assert BranchDrift.nodes(tree, _runner(tree, docs="feature")) == []


def test_one_branch_read_per_repository(tree):
    runner = _runner(tree, docs="feature")
    BranchDrift.nodes(tree, runner)
    assert len(runner.reads) == len(tree.repos)


def test_unreadable_repository_raises_unless_ignored(tree):
    runner = _runner(tree)
    runner.unreadable = {tree.get("root:docs").absolute_path}
    with pytest.raises(GitSyncError):
        BranchDrift.nodes(tree, runner)
    assert BranchDrift.nodes(tree, runner, ignore_unreadable=True) == []


def test_mark_sets_the_state_the_tree_is_not_ready_and_a_later_mark_frees_it(tree):
    assert tree.is_ready()
    BranchDrift.mark(tree, BranchDrift.nodes(tree, _runner(tree, docs="feature")))
    assert tree.get("root:docs").sync_state is SyncState.BRANCH_DRIFT
    assert tree.get("root").sync_state is SyncState.ALIGNED
    assert not tree.is_ready()
    BranchDrift.mark(tree, [])
    assert tree.get("root:docs").sync_state is SyncState.ALIGNED
    assert tree.is_ready()


def test_refuse_names_each_node_and_the_way_out(tree):
    drifts = BranchDrift.nodes(tree, _runner(tree, docs="feature", src=None))
    with pytest.raises(GitSyncError) as raised:
        BranchDrift.refuse(drifts, "release freeze")
    message = str(raised.value)
    assert message.startswith("release freeze refused, nothing was touched: these repositories are not on the branch the snapshot records:\n")
    assert "  - docs (docs): br=main, checked out feature" in message
    assert "  - src (src): br=main, checked out (detached at 1234567)" in message
    assert "cgitsync branch adopt" in message and "cgitsync checkout <branch>" in message
    BranchDrift.refuse([], "push")


def test_guard_passes_a_clean_tree_then_marks_and_refuses(tree):
    BranchDrift.guard(tree, _runner(tree), "commit")
    with pytest.raises(GitSyncError, match="push refused"):
        BranchDrift.guard(tree, _runner(tree, docs="feature"), "push")
    assert tree.get("root:docs").sync_state is SyncState.BRANCH_DRIFT


# --- the .gts 1.2 ---------------------------------------------------------------------------------


def _document(tree: WorkingGitTree) -> GtsDocument:
    return RegistryTranslator.to_gts_document(tree, command_origin="load", source_cgs_path=None)


def test_a_written_snapshot_is_current_and_keeps_a_drifted_node(tree):
    BranchDrift.mark(tree, BranchDrift.nodes(tree, _runner(tree, docs="feature")))
    document = _document(tree)
    assert document.read("document.schema_version") == "1.5"
    assert GtsDocument.CURRENT_SCHEMA_VERSION == "1.5"
    reloaded = RegistryTranslator.from_gts_document(GtsDocument.from_dict(document.to_dict()))
    assert reloaded.get("root:docs").sync_state is SyncState.BRANCH_DRIFT
    assert not reloaded.is_ready()


def test_a_1_1_snapshot_loads_and_no_state_hash_moves(tree):
    document = _document(tree)
    data = copy.deepcopy(document.to_dict())
    assert data["document"].pop("schema_version") == "1.5"
    old = GtsDocument.from_dict(data)  # no schema_version: a 1.1 document
    assert old.compute_snapshot_hash() == document.compute_snapshot_hash() == document.snapshot_hash
    assert RegistryTranslator.from_gts_document(old).is_ready()


def test_a_newer_schema_is_refused_by_name(tree):
    data = copy.deepcopy(_document(tree).to_dict())
    data["document"]["schema_version"] = "1.6"
    with pytest.raises(UnsupportedSnapshotFormatError, match=r"schema 1\.6.*newer ComplexGitSync"):
        GtsDocument.from_dict(data)


def test_an_unknown_sync_state_is_refused_by_name_not_a_value_error(tree):
    data = copy.deepcopy(_document(tree).to_dict())
    data["repo_state"][0]["sync_state"] = "TELEPORTED"
    with pytest.raises(UnsupportedSnapshotFormatError, match=r"'TELEPORTED'.*newer ComplexGitSync"):
        RegistryTranslator.from_gts_document(GtsDocument(data))
