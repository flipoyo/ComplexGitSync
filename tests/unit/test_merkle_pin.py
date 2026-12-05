"""MerkleRelease, lane PIN: ``pinned_root`` in a .gts (schema 1.4, MerkleCore 3.5) and the pin roots PinVerifier checks."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from test_tagpin_state import _discover_all, _named, _tree, _written

from ComplexGitSync.errors import GitSyncError
from ComplexGitSync.orchestre.pin_verifier import PinVerifier
from ComplexGitSync.tree.gts_document import GtsDocument
from ComplexGitSync.tree.registry import RegistryTranslator
from ComplexGitSync.tree.snapshot_schema import SnapshotSchema

ROOT = "ab" * 32


def _pinned(tmp_path: Path):
    tree = _tree(tmp_path)
    _discover_all(tree)
    for entry in tree.values():
        entry.commit_sha = "1" * 40
    return tree


def _client(records):
    runner = SimpleNamespace(tag_records=lambda path, tag: records(tag), fetch_tags=lambda *a, **k: None, ref_sha=lambda path, ref: None)
    return SimpleNamespace(git_runner=runner)


def test_the_live_rows_leave_out_what_a_release_leaves_out_effective_private(tmp_path):
    tree = _pinned(tmp_path)
    lib = _named(tree, "lib")
    assert lib.private is False
    lib.propagated_private = True  # a non-private child of a private parent
    names = {row["name"] for row in PinVerifier.rows(tree)}
    assert "lib" not in names and {"demo", "cawaqs"} <= names
    lib.propagated_private = None
    assert "lib" in {row["name"] for row in PinVerifier.rows(tree)}


def test_the_schema_is_1_4():
    assert SnapshotSchema.CURRENT == "1.4"


def test_a_pin_root_records_its_pinned_root_beside_its_tag_and_reads_it_back(tmp_path):
    tree = _pinned(tmp_path)
    _named(tree, "cawaqs").pinned_root = ROOT
    data = _written(tree)
    states = {state["name"]: state for state in data["repo_state"]}
    assert states["cawaqs"]["pinned_root"] == ROOT
    assert "pinned_root" not in states["lib"] and "pinned_root" not in states["demo"]
    reloaded = RegistryTranslator.from_gts_document(GtsDocument.from_dict(data))
    assert _named(reloaded, "cawaqs").pinned_root == ROOT and _named(reloaded, "lib").pinned_root is None


def test_pinned_root_is_not_hashed(tmp_path):
    tree = _pinned(tmp_path)
    before = RegistryTranslator.to_gts_document(tree, command_origin="load", source_cgs_path=None).snapshot_hash
    _named(tree, "cawaqs").pinned_root = ROOT
    assert RegistryTranslator.to_gts_document(tree, command_origin="load", source_cgs_path=None).snapshot_hash == before


def test_a_pinned_root_on_an_entry_that_is_not_pinned_is_never_written(tmp_path):
    tree = _pinned(tmp_path)
    _named(tree, "demo").pinned_root = ROOT
    assert "pinned_root" not in {key for state in _written(tree)["repo_state"] for key in state}


def test_only_the_mount_is_a_pin_root_and_an_own_tag_makes_another(tmp_path):
    tree = _pinned(tmp_path)
    assert [entry.name for entry in PinVerifier.pin_roots(tree)] == ["cawaqs"]
    _named(tree, "lib").pinned_tag = "other"
    roots = PinVerifier.pin_roots(tree)
    assert {entry.name for entry in roots} == {"cawaqs", "lib"}
    assert roots[0].name == "lib"  # the deepest first


def test_a_pinned_tag_that_is_not_annotated_warns_and_sets_no_root(tmp_path):
    tree = _pinned(tmp_path)
    with pytest.warns(UserWarning, match="which carries no release root, so its commits are unverified"):
        PinVerifier(_client(lambda tag: [(tag, "commit", "", "", "")])).verify(tree)
    assert _named(tree, "cawaqs").pinned_root is None


def test_a_recorded_root_and_a_tag_that_is_now_unannotated_is_refused(tmp_path):
    tree = _pinned(tmp_path)
    _named(tree, "cawaqs").pinned_root = ROOT
    with pytest.raises(GitSyncError, match=r"carried a release root when this \.gts recorded it and carries none now\. Nothing was changed\."):
        PinVerifier(_client(lambda tag: [])).verify(tree)
