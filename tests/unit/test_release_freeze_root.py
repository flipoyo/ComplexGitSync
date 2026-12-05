"""The release root `release freeze` writes into the root tag, and what `release list` shows of it (MerkleRelease, lane FREEZE).

Pure cases with a fake client; the real-Git ones are in ``tests/integration/test_merkle_release_freeze_git.py``.
"""

from __future__ import annotations

import copy
import types
from pathlib import Path

import pytest
from test_operating_space import _release_tree

from ComplexGitSync.errors import GitSyncError
from ComplexGitSync.operating_space.operating_space import OperatingSpace
from ComplexGitSync.orchestre.release_commands import ReleaseCommands
from ComplexGitSync.tree.release_link import ReleaseLink


def _commands(tree, records=()):
    runner = types.SimpleNamespace(tag_records=lambda path, pattern: list(records))
    client = types.SimpleNamespace(get_dependency_registry=lambda: tree, git_runner=runner)
    return ReleaseCommands(client)


def _body(commands, tag="Alpha-1"):
    plan = {"project": "Alpha", "version": ""}
    return commands._annotation(tag, plan, "a release")


def test_the_root_in_the_tag_body_is_the_operating_spaces_release_root(tmp_path):
    tree = _release_tree(tmp_path)
    table, state = ReleaseCommands.parse_release(_body(_commands(tree)))

    assert table["release_schema"] == 1
    assert table["release_root"] == OperatingSpace(tree).release_root()
    assert [row["name"] for row in state["repo_state"]] == ["Alpha", "docs"]  # the private repository is not in the body
    assert ReleaseLink.short(table) == table["release_root"][:12]


def _nested_tree(tmp_path, pinned):
    tree = _release_tree(tmp_path)
    child = copy.copy(tree.repos["root:docs"])
    child.repo_id, child.name, child.parent_id = "root:docs:sub", "sub", "root:docs"
    child.absolute_path, child.commit_sha = tmp_path / "docs" / "sub", "5" * 40
    child.relative_path = Path("sub")
    tree.add(child)
    if pinned:
        tree.repos["root:docs"].pinned_tag, tree.repos["root:docs"].pinned_root = "Docs-1", "a" * 64
    return tree


def test_a_nested_pin_root_is_one_component_in_the_body_and_in_the_operating_space(tmp_path):
    from ComplexGitSync.merkle import MerkleRoot

    tree = _nested_tree(tmp_path, pinned=True)
    table, state = ReleaseCommands.parse_release(_body(_commands(tree)))
    components = ReleaseLink.components(state["repo_state"])

    assert ("docs", "release:" + "a" * 64) in components
    assert [path for path, _ in components].count("docs") == 1
    assert not any(path.startswith("docs/") for path, _ in components)
    assert table["release_root"] == OperatingSpace(tree).release_root()
    assert table["release_root"] == MerkleRoot.release_root(OperatingSpace.id_of("Alpha"), components)


def test_the_same_tree_flattened_has_another_root_that_still_agrees(tmp_path):
    pinned = _nested_tree(tmp_path, pinned=True)
    flat = _nested_tree(tmp_path, pinned=False)
    table = ReleaseCommands.parse_release(_body(_commands(flat)))[0]
    pinned_root = ReleaseCommands.parse_release(_body(_commands(pinned)))[0]["release_root"]

    assert table["release_root"] == OperatingSpace(flat).release_root()
    assert table["release_root"] != pinned_root


def test_a_body_without_a_root_has_an_empty_cell():
    assert ReleaseLink.short({"project": "Alpha"}) == ""


def test_a_body_whose_root_was_edited_is_refused_before_anything_moves(tmp_path):
    tree = _release_tree(tmp_path)
    message = _body(_commands(tree))
    root = ReleaseCommands.parse_release(message)[0]["release_root"]
    edited = message.replace(root, "0" * 64)

    with pytest.raises(GitSyncError, match=r"Alpha-1 was not loaded: its release root does not hold \(.*tag body was edited\)\. Nothing was moved\."):
        _commands(tree, [("Alpha-1", "tag", "", "", edited)])._check_root_before("Alpha-1")


def test_a_tag_with_no_root_is_not_refused(tmp_path):
    tree = _release_tree(tmp_path)
    message = _body(_commands(tree))
    root = ReleaseCommands.parse_release(message)[0]["release_root"]
    old = "".join(line + "\n" for line in message.splitlines() if "release_root" not in line and "release_schema" not in line)

    assert root not in old
    commands = _commands(tree, [("Alpha-1", "tag", "", "", old)])
    commands._check_root_before("Alpha-1")
