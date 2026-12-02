"""SharedMainBranch: ``main`` is shared and never prefixed; every other line of a shared repository is ``<project>_<D>``.

D is the ``default_branch`` an entry types (E), else the D its parent passes down, else the tree's branch. Only a
name passes down the tree, never a computed branch, so the project's name is applied once. Private repositories
do not change. No Git: the tree is built from entries and the rule is asked of ``GitTreeBranches.target``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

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
from ComplexGitSync.tree.git_tree import WorkingGitTree, propagate_privacy
from ComplexGitSync.tree.git_tree_branch import GitTreeBranches

PROJECT = "cawaqs"


def _entry(repo_id: str, parent_id: str | None, tmp_path: Path, *, default_branch: str, private: bool = False, writable: bool = False) -> WorkingRepo:
    name = repo_id.split(":")[-1]
    return WorkingRepo(
        repo_id=repo_id,
        name=name,
        node_type=NodeType.ROOT if parent_id is None else NodeType.LEAF,
        parent_id=parent_id,
        absolute_path=tmp_path / name,
        relative_path=Path(".") if parent_id is None else Path(name),
        current_ref_kind=RefKind.BRANCH,
        current_ref_name=default_branch,
        target_ref_kind=RefKind.BRANCH,
        target_ref_name=default_branch,
        resolved_ref_kind=RefKind.BRANCH,
        resolved_ref_name=default_branch,
        commit_sha="abc123",
        repo_lifecycle_state=RepoLifecycleState.READY,
        sync_state=SyncState.ALIGNED,
        discovery_state=DiscoveryState.RESOLVED,
        is_reachable=True,
        gitprovider=GitProvider.GITHUB,
        project_owner_name="owner",
        project_name=name,
        access_protocol=AccessProtocol.SSH,
        default_branch=default_branch,
        remote_name="origin",
        private=private,
        writable=writable,
    )


def _tree(tmp_path: Path, tree_branch: str, *, parent_d: str | None = None, leaf_d: str | None = None) -> WorkingGitTree:
    """root ``cawaqs`` on *tree_branch*; a ``parent`` and a ``lib`` under it; a ``leaf`` under the parent.

    An entry that types no ``default_branch`` carries the tree's, as normalisation fills it in.
    """
    registry = WorkingGitTree()
    root = _entry("root", None, tmp_path, default_branch=tree_branch)
    root.name = root.project_name = PROJECT
    registry.add(root)
    registry.add(_entry("root:parent", "root", tmp_path, default_branch=parent_d or tree_branch))
    registry.add(_entry("root:lib", "root", tmp_path, default_branch=tree_branch))
    registry.add(_entry("root:parent:leaf", "root:parent", tmp_path, default_branch=leaf_d or tree_branch))
    registry.add(_entry("root:.dev", "root", tmp_path, default_branch=tree_branch, private=True, writable=True))
    registry.add(_entry("root:.ticketing", "root", tmp_path, default_branch="main", private=True))
    propagate_privacy(registry)
    registry.recompute_tree_state()
    return registry


def _target(registry: WorkingGitTree, repo_id: str, branch: str) -> str:
    return GitTreeBranches(registry).target(registry.get(repo_id), branch).name


@pytest.mark.parametrize(("tree_branch", "expected"), [("4X", "cawaqs_4X"), ("main", "main")])
def test_a_repository_that_types_nothing_is_on_the_project_prefix_or_on_main(tmp_path, tree_branch, expected):
    registry = _tree(tmp_path, tree_branch)

    assert (_target(registry, "root:lib", tree_branch), _target(registry, "root:parent:leaf", tree_branch)) == (expected, expected)


def test_main_is_never_prefixed_so_no_project_main_branch_exists(tmp_path):
    registry = _tree(tmp_path, "main")

    assert not any(_target(registry, rid, "main") == f"{PROJECT}_main" for rid in registry.repos)


def test_a_default_branch_typed_main_keeps_the_repository_on_main_on_every_project_branch(tmp_path):
    registry = _tree(tmp_path, "4X", parent_d="main")

    assert _target(registry, "root:parent", "4X") == "main"
    assert _target(registry, "root:parent", "dev") == "main"


def test_a_default_branch_typed_stable_gives_the_project_prefix_on_every_project_branch(tmp_path):
    registry = _tree(tmp_path, "4X", parent_d="stable")

    assert _target(registry, "root:parent", "4X") == "cawaqs_stable"
    assert _target(registry, "root:parent", "main") == "cawaqs_stable"


def test_a_leaf_inherits_its_parents_d_and_the_prefix_is_applied_once(tmp_path):
    registry = _tree(tmp_path, "4X", parent_d="stable")

    assert _target(registry, "root:parent:leaf", "4X") == "cawaqs_stable"  # never cawaqs_cawaqs_stable, never the 4X it would get alone


def test_a_leaf_inherits_a_parent_declared_main(tmp_path):
    registry = _tree(tmp_path, "4X", parent_d="main")

    assert _target(registry, "root:parent:leaf", "4X") == "main"


def test_a_leaf_that_types_its_own_d_wins_over_its_parents(tmp_path):
    registry = _tree(tmp_path, "4X", parent_d="stable", leaf_d="dev")

    assert _target(registry, "root:parent:leaf", "4X") == "cawaqs_dev"


def test_the_sibling_of_a_parent_does_not_inherit_the_parents_d(tmp_path):
    registry = _tree(tmp_path, "4X", parent_d="stable")

    assert _target(registry, "root:lib", "4X") == "cawaqs_4X"


def test_a_default_branch_still_named_after_the_project_is_the_old_derived_name_and_never_typed(tmp_path):
    """What an older install wrote back: ``cawaqs`` on main, ``cawaqs_4X`` elsewhere. The tool owns the entry."""
    registry = _tree(tmp_path, "main", parent_d="cawaqs")

    assert _target(registry, "root:parent", "main") == "main"
    assert _target(_tree(tmp_path, "4X", parent_d="cawaqs_4X"), "root:parent", "4X") == "cawaqs_4X"


def test_private_repositories_do_not_change(tmp_path):
    registry = _tree(tmp_path, "main")

    assert _target(registry, "root:.dev", "main") == PROJECT  # private/local: <project> on main, as before
    assert _target(registry, "root:.dev", "4X") == "cawaqs_4X"
    assert _target(registry, "root:.ticketing", "4X") == "main"  # private/distant: its own branch


class TestTwoDeclarationsOfOneRepository:
    """SD3: a repository declared with two different typed ``default_branch`` values is refused by name."""

    @staticmethod
    def _why(registry, typed, nested_default="HT-BETA"):
        from ComplexGitSync.tree.branch_clash import BranchClash

        held = registry.get("root:lib")
        return BranchClash.why(registry, held.absolute_path, {"default_branch": typed} if typed else {}, nested_default, Path("/nested/spec.cgs"))

    def test_two_different_typed_values_are_refused_naming_both_files(self, tmp_path):
        registry = _tree(tmp_path, "4X")
        registry.get("root:lib").default_branch = "stable"
        registry.get("root:lib").source_cgs_path = Path("/root/cawaqs.cgs")

        why = self._why(registry, "dev")

        assert why and "'stable'" in why and "'dev'" in why and "/root/cawaqs.cgs" in why and "/nested/spec.cgs" in why

    def test_the_same_typed_value_is_not_a_clash(self, tmp_path):
        registry = _tree(tmp_path, "4X")
        registry.get("root:lib").default_branch = "stable"

        assert self._why(registry, "stable") is None

    def test_a_value_that_is_only_the_nested_documents_default_is_not_typed(self, tmp_path):
        registry = _tree(tmp_path, "4X")
        registry.get("root:lib").default_branch = "stable"

        assert self._why(registry, "HT-BETA") is None

    def test_an_entry_that_types_nothing_is_not_a_clash(self, tmp_path):
        registry = _tree(tmp_path, "4X")

        assert self._why(registry, None) is None
