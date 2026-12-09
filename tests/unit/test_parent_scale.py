"""ParentScale: what a tree only reads under a nested Parent is named at that Parent's scale (ParentScaleBranch)."""

from __future__ import annotations

from pathlib import Path

from ComplexGitSync.git_repo.git_branch import BranchSource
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
from ComplexGitSync.tree.git_tree import WorkingGitTree, propagate_privacy, propagated_flags
from ComplexGitSync.tree.git_tree_branch import GitTreeBranches
from ComplexGitSync.tree.mount_guard import MountGuard
from ComplexGitSync.tree.parent_scale import ParentScale, ScaleParent


def _cgs(path: Path, project: str, branch: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f'project = {{ name = "{project}", default_branch = "{branch}" }}\n'
        f'repos = [{{ repository = "github:owner/{project}", relative_path = ".", nested_config = "disabled" }}]\n',
        encoding="utf-8",
    )
    return path


def _entry(repo_id: str, parent: str | None, base: Path, *, branch: str = "main", private: bool = False, writable: bool = False, spec: Path | None = None) -> WorkingRepo:
    name = repo_id.split(":")[-1]
    return WorkingRepo(
        repo_id=repo_id, name=name, node_type=NodeType.ROOT if parent is None else NodeType.LEAF, parent_id=parent,
        absolute_path=base / name, relative_path=Path(name), current_ref_kind=RefKind.BRANCH, current_ref_name=branch,
        target_ref_kind=RefKind.BRANCH, target_ref_name=branch, resolved_ref_kind=RefKind.BRANCH, resolved_ref_name=branch,
        commit_sha="abc", repo_lifecycle_state=RepoLifecycleState.DECLARED, sync_state=SyncState.ALIGNED,
        discovery_state=DiscoveryState.RESOLVED, is_reachable=True, gitprovider=GitProvider.GITHUB, project_owner_name="owner",
        project_name=name, access_protocol=AccessProtocol.SSH, default_branch=branch, remote_name="origin",
        private=private, writable=writable, source_cgs_path=spec,
    )


def _tree(tmp_path: Path, *, tag: str | None = None) -> WorkingGitTree:
    """htbs (root) > cawaqs (private, read-only, spec of project cawaqs on 4X) > libs, mounts, and inner (a Parent of project inner)."""
    root_spec = _cgs(tmp_path / "htbs.cgs", "htbs", "X")
    cawaqs_spec = _cgs(tmp_path / "cawaqs" / "cawaqs.cgs", "cawaqs", "4X")
    inner_spec = _cgs(tmp_path / "inner" / "inner.cgs", "inner", "main")
    tree = WorkingGitTree()
    root = _entry("root", None, tmp_path, branch="X", spec=root_spec)
    root.project_name = root.name = "htbs"
    tree.add(root)
    cawaqs = _entry("cawaqs", "root", tmp_path, branch="4X", private=True, spec=cawaqs_spec)
    cawaqs.pinned_tag = tag
    tree.add(cawaqs)
    tree.add(_entry("lib", "cawaqs", tmp_path, branch="4X", spec=cawaqs_spec))
    tree.add(_entry("mount", "cawaqs", tmp_path, private=True, writable=True, spec=cawaqs_spec))
    tree.add(_entry("dist", "cawaqs", tmp_path, private=True, spec=cawaqs_spec))
    tree.add(_entry("inner", "cawaqs", tmp_path, branch="4X", spec=inner_spec))
    tree.add(_entry("innerlib", "inner", tmp_path, spec=inner_spec))
    tree.add(_entry("docs", "root", tmp_path, branch="X", spec=root_spec))
    propagate_privacy(tree)
    return tree


def _branches(tree: WorkingGitTree) -> dict[str, str | None]:
    return {r.repo_id: GitTreeBranches(tree).target(r, "X").name for r in tree.values()}


def test_a_read_only_parent_reads_its_subtree_at_its_own_scale(tmp_path):
    tree = _tree(tmp_path)

    assert ParentScale.of(tree, tree.repos["lib"]) == ScaleParent("cawaqs", "cawaqs", "4X")
    names = _branches(tree)
    assert names["lib"] == "cawaqs_4X"  # the guest rule, at the Parent's project
    assert names["mount"] == "cawaqs_4X"  # its private/local agentic mount, never a twin
    assert names["dist"] == "main"  # a private/distant mount keeps its declared default
    assert names["cawaqs"] == "4X" and names["root"] == "X"
    assert GitTreeBranches(tree).target(tree.repos["lib"], "X").source is BranchSource.PARENT_SCALE


def test_the_tree_branch_and_the_level_never_move_a_scale_entry(tmp_path):
    tree = _tree(tmp_path)
    branches = GitTreeBranches(tree)

    assert branches.target(tree.repos["lib"], "feature", level="feature").name == "cawaqs_4X"
    assert branches.target(tree.repos["docs"], "feature", level="feature").name == "htbs_feature"  # what the tree writes, as before


def test_a_parent_is_not_in_its_own_subtree_and_the_root_and_plain_leaves_are_not_scaled(tmp_path):
    tree = _tree(tmp_path)

    assert [ParentScale.of(tree, tree.repos[i]) for i in ("root", "cawaqs", "docs")] == [None, None, None]


def test_a_tag_pins_the_parent_so_nothing_under_it_is_read_at_its_scale(tmp_path):
    tree = _tree(tmp_path, tag="cawaqs-1.0.0")

    assert not MountGuard.is_scale_parent(tree, tree.repos["cawaqs"])
    assert ParentScale.of(tree, tree.repos["lib"]) is None
    assert GitTreeBranches(tree).target(tree.repos["lib"], "X").source is not BranchSource.PARENT_SCALE  # the tree's own rule, as before


def test_a_nested_scale_parent_resolves_its_own_subtree_and_names_do_not_compound(tmp_path):
    tree = _tree(tmp_path)

    assert ParentScale.of(tree, tree.repos["innerlib"]) == ScaleParent("inner", "inner", "4X")
    assert ParentScale.of(tree, tree.repos["inner"]) == ScaleParent("cawaqs", "cawaqs", "4X")
    names = _branches(tree)
    assert names["inner"] == "cawaqs_4X" and names["innerlib"] == "inner_4X"


def test_a_public_parent_is_not_a_scale_parent_and_a_writable_one_is_not_either(tmp_path):
    tree = _tree(tmp_path)
    tree.repos["cawaqs"].private = False
    propagate_privacy(tree)
    assert not MountGuard.is_scale_parent(tree, tree.repos["cawaqs"])
    tree.repos["cawaqs"].private, tree.repos["cawaqs"].writable = True, True
    propagate_privacy(tree)
    assert not MountGuard.is_scale_parent(tree, tree.repos["cawaqs"])


def test_declare_targets_aims_every_scale_entry_and_a_second_pass_changes_nothing(tmp_path):
    tree = _tree(tmp_path)
    branches = GitTreeBranches(tree)

    branches.declare_targets()
    first = {r.repo_id: (r.target_ref_name, r.default_branch) for r in tree.values()}
    branches.declare_targets()

    assert first == {r.repo_id: (r.target_ref_name, r.default_branch) for r in tree.values()}
    assert first["lib"][0] == first["mount"][0] == "cawaqs_4X"
    assert tree.repos["lib"].scale_project == "cawaqs" and tree.repos["innerlib"].scale_project == "inner"
    assert getattr(tree.repos["docs"], "scale_project", None) is None


def test_a_typed_default_branch_on_a_library_the_parent_declares_stays_a_pin(tmp_path):
    tree = _tree(tmp_path)
    tree.repos["lib"].default_branch = "stable"
    branches = GitTreeBranches(tree)

    branches.declare_targets()
    branches.declare_targets()

    assert (tree.repos["lib"].target_ref_name, tree.repos["lib"].default_branch) == ("cawaqs_stable", "stable")


def test_the_privacy_step_is_one_function_shared_with_propagate_privacy():
    assert propagated_flags((False, False), None) == (False, False)
    assert propagated_flags((False, True), (True, False)) == (True, False)
    assert propagated_flags((True, True), (True, False)) == (True, False)
    assert propagated_flags((True, True), (False, False)) == (True, True)
