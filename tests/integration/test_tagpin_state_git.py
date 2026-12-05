"""TagPin, lane STATE: real Git, local bare remotes. A tagged entry stays at its tag's commit under
``branch create``, ``checkout``, ``merge``, ``push`` and the branch-drift reading (AdditionalSpecs,
*Tagged entries (TagPin)*, F1 and T6). ``targets_tag`` is added by lane CHECKOUT; these tests need it merged.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from ComplexGitSync.git_repo.git_repo import (
    AccessProtocol,
    DiscoveryState,
    GitProvider,
    NodeType,
    RefKind,
    RepoLifecycleState,
    RepoScope,
    SyncState,
    WorkingRepo,
)
from ComplexGitSync.tree.branch_drift import BranchDrift
from ComplexGitSync.tree.git_runner import GitRunner
from ComplexGitSync.tree.git_tree import WorkingGitTree
from ComplexGitSync.tree.operations.branch import BranchOperation
from ComplexGitSync.tree.operations.merge import MergeOperation
from ComplexGitSync.tree.operations.preflight import Preflight
from ComplexGitSync.tree.operations.push import PushOperation


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, text=True, capture_output=True).stdout.strip()


def _clone_with_remote(tmp_path: Path, name: str) -> Path:
    remote = tmp_path / f"{name}.git"
    _git(tmp_path, "init", "--bare", "-b", "main", remote.as_posix())
    work = tmp_path / name
    work.mkdir()
    _git(work, "init", "-b", "main")
    _git(work, "config", "user.email", "t@e.st")
    _git(work, "config", "user.name", "Test")
    (work / "README.md").write_text("initial\n", encoding="utf-8")
    _git(work, "add", "README.md")
    _git(work, "commit", "-m", "initial")
    _git(work, "remote", "add", "origin", remote.as_posix())
    _git(work, "push", "-u", "origin", "main")
    return work


def _entry(repo_id: str, name: str, parent_id: str | None, path: Path, sha: str) -> WorkingRepo:
    return WorkingRepo(
        repo_id=repo_id,
        name=name,
        node_type=NodeType.ROOT if parent_id is None else NodeType.LEAF,
        parent_id=parent_id,
        absolute_path=path,
        relative_path=Path(".") if parent_id is None else Path(name),
        current_ref_kind=RefKind.BRANCH,
        current_ref_name="main",
        target_ref_kind=RefKind.BRANCH,
        target_ref_name="main",
        resolved_ref_kind=RefKind.BRANCH,
        resolved_ref_name="main",
        commit_sha=sha,
        repo_lifecycle_state=RepoLifecycleState.READY,
        sync_state=SyncState.ALIGNED,
        discovery_state=DiscoveryState.RESOLVED,
        gitprovider=GitProvider.GITHUB,
        project_owner_name="owner",
        project_name=name,
        access_protocol=AccessProtocol.SSH,
        default_branch="main",
        remote_name="origin",
    )


@pytest.fixture
def world(tmp_path: Path):
    """A root on ``main`` and a library ``lib`` pinned to the tag ``v1``, with a branch ``topic`` in the root."""
    root = _clone_with_remote(tmp_path, "root")
    lib = _clone_with_remote(tmp_path, "lib")
    pinned = _git(lib, "rev-parse", "HEAD")
    _git(lib, "tag", "v1")
    _git(lib, "push", "origin", "v1")
    (lib / "later.txt").write_text("later\n", encoding="utf-8")
    _git(lib, "add", "later.txt")
    _git(lib, "commit", "-m", "later")
    _git(lib, "push", "origin", "main")
    _git(lib, "checkout", "--detach", "v1")  # the library sits at the commit its tag names
    tree = WorkingGitTree()
    tree.add(_entry("root", "root", None, root, _git(root, "rev-parse", "HEAD")))
    tagged = _entry("root:lib", "lib", "root", lib, pinned)
    tagged.current_ref_kind = tagged.target_ref_kind = tagged.resolved_ref_kind = RefKind.TAG
    tagged.current_ref_name = tagged.target_ref_name = tagged.resolved_ref_name = "v1"
    tagged.default_branch, tagged.pinned_tag = None, "v1"
    tree.add(tagged)
    tree.recompute_tree_state()
    return tree, root, lib, pinned


def test_branch_create_leaves_a_tagged_entry_at_its_commit(world):
    tree, root, lib, pinned = world
    BranchOperation.create_global_branch(tree, GitRunner(), "topic", scope=RepoScope.ALL)
    assert _git(root, "branch", "--list", "topic")
    assert _git(lib, "branch", "--list", "topic") == ""
    assert _git(lib, "rev-parse", "HEAD") == pinned


def test_a_branch_checkout_leaves_a_tagged_entry_at_its_commit(world):
    tree, root, lib, pinned = world
    BranchOperation.checkout_tree(tree, GitRunner(), "topic", scope=RepoScope.ALL)
    assert _git(root, "branch", "--show-current") == "topic"
    assert _git(lib, "rev-parse", "HEAD") == pinned
    assert _git(lib, "branch", "--list", "topic") == ""


def test_merge_leaves_a_tagged_entry_alone(world):
    tree, root, lib, pinned = world
    _git(root, "checkout", "-b", "topic")
    (root / "t.txt").write_text("t\n", encoding="utf-8")
    _git(root, "add", "t.txt")
    _git(root, "commit", "-m", "topic")
    _git(root, "checkout", "main")
    merged = MergeOperation.merge_tree(tree, GitRunner(), "topic", scope=RepoScope.ALL)
    assert [name for name, _ in merged] == ["root"]
    assert _git(lib, "rev-parse", "HEAD") == pinned


def test_push_names_no_branch_for_a_tagged_entry_and_does_not_refuse_it(world):
    tree, root, lib, pinned = world
    outcomes = PushOperation.push_tree(tree, GitRunner(), scope=RepoScope.ALL) 
    assert [o.name for o in outcomes] == ["root"]
    assert _git(lib, "rev-parse", "HEAD") == pinned


def test_branch_drift_does_not_read_a_tagged_entry(world):
    tree, root, lib, pinned = world
    tree.get("root:lib").resolved_ref_kind = RefKind.BRANCH  # an entry recorded on a branch name while live elsewhere
    assert [d.repo.repo_id for d in BranchDrift.nodes(tree, GitRunner())] == []


def test_a_tree_wide_tag_move_skips_a_pinned_entry_and_reaches_the_others(world):
    tree, root, lib, pinned = world
    _git(root, "tag", "v2")
    with pytest.warns(UserWarning, match="pinned to a tag of its own: lib"):
        BranchOperation.checkout_tree(tree, GitRunner(), "v2", ref_kind=RefKind.TAG, scope=RepoScope.ALL)
    assert (tree.get("root").target_ref_kind, tree.get("root").target_ref_name) == (RefKind.TAG, "v2")
    assert (tree.get("root:lib").target_ref_name, tree.get("root:lib").pinned_tag) == ("v1", "v1")
    assert _git(lib, "rev-parse", "HEAD") == pinned


def test_preflight_accepts_a_pinned_entry_at_its_tag_and_warns_when_it_is_not(world):
    tree, root, lib, pinned = world
    Preflight.run_preflight_checks(tree, GitRunner(), require_clean=False, operation_name="push", scope=RepoScope.ALL)  # detached at v1: accepted
    _git(lib, "checkout", "--detach", "main")
    with pytest.warns(UserWarning, match="pinned to the tag 'v1' but HEAD is not at it: git checkout v1"):
        Preflight.run_preflight_checks(tree, GitRunner(), require_clean=False, operation_name="push", scope=RepoScope.ALL)


def test_a_tag_typed_on_the_root_is_not_a_pin_and_a_branch_checkout_moves_it(tmp_path):
    from ComplexGitSync.tree.cgs_format import CgsDocument
    from ComplexGitSync.tree.registry import RegistryTranslator

    work = _clone_with_remote(tmp_path, "single")
    _git(work, "tag", "v1")
    source = work / "single.cgs"
    source.write_text('project = "single"\nrepos = [ { repository = "github:o/single", relative_path = ".", tag = "v1" } ]\n', encoding="utf-8")
    tree = RegistryTranslator.from_cgs_document(CgsDocument.from_toml(source), source)
    root = tree.get("root")
    assert (root.target_ref_kind, root.target_ref_name, root.pinned_tag) == (RefKind.TAG, "v1", None)
    state = RegistryTranslator.to_gts_document(tree, command_origin="load", source_cgs_path=None).to_dict()["repo_state"][0]
    assert "pinned_tag" not in state and state["ref"] == "tag:v1"
    root.repo_lifecycle_state, root.sync_state, root.absolute_path = RepoLifecycleState.READY, SyncState.ALIGNED, work
    root.commit_sha, root.discovery_state = _git(work, "rev-parse", "HEAD"), DiscoveryState.RESOLVED
    root.current_ref_kind = root.resolved_ref_kind = RefKind.BRANCH
    root.current_ref_name = root.resolved_ref_name = "main"
    tree.recompute_tree_state()
    runner = GitRunner()
    BranchOperation.create_global_branch(tree, runner, "topic", scope=RepoScope.ALL)
    BranchOperation.checkout_tree(tree, runner, "topic", scope=RepoScope.ALL)
    assert _git(work, "branch", "--show-current") == "topic"
