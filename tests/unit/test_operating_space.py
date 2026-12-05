"""OperatingSpace — the golden vectors that freeze a project's identity.

Like the schema-1 vectors in test_merkle_state.py, these literals are the
cross-platform contract: if one changes, every id ever recorded changes.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ComplexGitSync.errors import ConfigValidationError
from ComplexGitSync.operating_space.operating_space import OperatingSpace

GOLDEN = {
    "demo": "2a97516c354b68848cdbd8f54a226a0a55b21ed138e207ad6c5cbb9c00aa5aea",
    "CaWaQS": "a616355409e102474b1e74bacf366c883766a2e002a7d9350d166222019ecb1b",
    "cawaqs": "664c2a6ef03a343868378c84fa8cf1234dfd66c8d9745d72f8213f9ae09f75ed",
    "café": "850f7dc43910ff890f8879c0ed26fe697c93a067ad93a7d50f466a7028a9bf4e",
}


@pytest.mark.parametrize(("name", "expected"), GOLDEN.items())
def test_golden_vectors(name, expected):
    assert OperatingSpace.id_of(name) == expected


def test_case_is_kept_so_two_spellings_are_two_projects():
    assert OperatingSpace.id_of("CaWaQS") != OperatingSpace.id_of("cawaqs")


def test_composed_and_decomposed_unicode_are_one_name():
    assert OperatingSpace.id_of("café") == OperatingSpace.id_of("café")
    assert OperatingSpace.canonical("café") == "café"


@pytest.mark.parametrize("name", ["", " demo", "demo ", "de\tmo", "demo\n", "de\x00mo"])
def test_a_rejected_name_is_refused_with_its_rule_never_repaired(name):
    assert OperatingSpace.problem_of(name)
    with pytest.raises(ConfigValidationError, match="not a valid project name"):
        OperatingSpace.id_of(name)


def test_an_accepted_name_has_no_problem():
    assert OperatingSpace.problem_of("demo-1.x") is None


# -- the release root (MerkleCore section 4.3) ---------------------------------

_C1, _C2, _C3 = "1" * 40, "2" * 40, "3" * 40


def _release_tree(tmp_path):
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
    from ComplexGitSync.tree.git_tree import WorkingGitTree

    def entry(repo_id, name, kind, parent, path, commit, **flags):
        return WorkingRepo(
            repo_id=repo_id, name=name, node_type=kind, parent_id=parent, absolute_path=path,
            relative_path=Path(".") if parent is None else Path(name),
            current_ref_kind=RefKind.BRANCH, current_ref_name="main", target_ref_kind=RefKind.BRANCH,
            target_ref_name="main", resolved_ref_kind=RefKind.BRANCH, resolved_ref_name="main",
            commit_sha=commit, repo_lifecycle_state=RepoLifecycleState.READY, sync_state=SyncState.ALIGNED,
            discovery_state=DiscoveryState.RESOLVED, is_reachable=True, gitprovider=GitProvider.GITHUB,
            project_owner_name="owner", project_name=name, access_protocol=AccessProtocol.SSH,
            default_branch="main", remote_name="origin", **flags,
        )

    tree = WorkingGitTree()
    root = entry("root", "Alpha", NodeType.ROOT, None, tmp_path, _C1)
    root.project_name = "Alpha"
    tree.add(root)
    tree.add(entry("root:docs", "docs", NodeType.LEAF, "root", tmp_path / "docs", _C2))
    tree.add(entry("root:cfg", "cfg", NodeType.LEAF, "root", tmp_path / "cfg", _C3, private=True))
    return tree


def test_the_release_root_is_seeded_by_the_project_and_leaves_private_repositories_out(tmp_path):
    from ComplexGitSync.git_repo.git_repo import RepoScope
    from ComplexGitSync.merkle import MerkleRoot

    space = OperatingSpace(_release_tree(tmp_path))
    seed = OperatingSpace.id_of("Alpha")

    assert space.release_root() == MerkleRoot.release_root(seed, [(".", _C1), ("docs", _C2)])
    assert space.release_root(RepoScope.ALL) == MerkleRoot.release_root(seed, [(".", _C1), ("docs", _C2), ("cfg", _C3)])


def test_a_pin_root_with_a_verified_root_is_one_nested_component(tmp_path):
    from ComplexGitSync.merkle import MerkleRoot

    tree = _release_tree(tmp_path)
    tree.repos["root:docs"].pinned_root = "a" * 64
    expected = MerkleRoot.release_root(OperatingSpace.id_of("Alpha"), [(".", _C1), ("docs", MerkleRoot.nested_value("a" * 64))])

    assert OperatingSpace(tree).release_root() == expected


def test_the_release_root_follows_a_commit_and_reads_no_git(tmp_path):
    tree = _release_tree(tmp_path)
    before = OperatingSpace(tree).release_root()
    tree.repos["root:docs"].commit_sha = "4" * 40

    assert OperatingSpace(tree).release_root() != before


def test_a_tree_with_no_valid_name_has_no_release_root(tmp_path):
    tree = _release_tree(tmp_path)
    tree._rename_project(" Alpha")

    with pytest.raises(ConfigValidationError, match="the project has no valid name, so it has no release root."):
        OperatingSpace(tree).release_root()


def test_an_entry_with_no_commit_is_refused_by_name(tmp_path):
    from ComplexGitSync.merkle import MerkleError

    tree = _release_tree(tmp_path)
    tree.repos["root:docs"].commit_sha = None

    with pytest.raises(MerkleError, match="'docs' has no commit"):
        OperatingSpace(tree).release_root()
