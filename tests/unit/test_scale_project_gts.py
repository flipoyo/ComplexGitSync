"""Unit tests for the ``scale_project`` field of a ``.gts`` 1.5 entry (ParentScaleBranch, lane RECORD, P5)."""

from __future__ import annotations

import copy

import pytest

from ComplexGitSync.errors import UnsupportedSnapshotFormatError
from ComplexGitSync.tree.cgs_format import CgsDocument
from ComplexGitSync.tree.gts_document import GtsDocument
from ComplexGitSync.tree.registry import RegistryTranslator
from ComplexGitSync.tree.snapshot_schema import SnapshotSchema

_CGS = """
[document]
format_version = "1.0"

[project]
name = "demo"
default_branch = "main"

[[repos]]
gitprovider = "github"
project_owner_name = "owner"
project_name = "demo"
relative_path = "."

[[repos]]
gitprovider = "github"
project_owner_name = "owner"
project_name = "child-repo"
relative_path = "deps/child-repo"
"""


def _registry(tmp_path):
    path = tmp_path / "project.cgs"
    path.write_text(_CGS.strip() + "\n", encoding="utf-8")
    return RegistryTranslator.from_cgs_document(CgsDocument.from_toml(path), path), path


def _child(registry):
    return next(entry for entry in registry.repos.values() if entry.name == "child-repo")


def _document(registry, path) -> GtsDocument:
    return RegistryTranslator.to_gts_document(registry, command_origin="load", source_cgs_path=path)


def _state(document: GtsDocument) -> dict:
    return next(repo for repo in document.repo_states if repo["name"] == "child-repo")


class _Doc:
    def __init__(self, version: str):
        self.version = version

    def read(self, path: str, default: object = None) -> object:
        return self.version


def test_the_schema_is_1_5_and_1_4_refuses_it_by_name():
    assert SnapshotSchema.CURRENT == "1.5"
    assert SnapshotSchema.UNVERSIONED == "1.1"
    SnapshotSchema.check(_Doc("1.5"))
    SnapshotSchema.check(_Doc("1.4"))
    with pytest.raises(UnsupportedSnapshotFormatError, match="written by a newer ComplexGitSync"):
        SnapshotSchema.check(_Doc("1.6"))


def test_an_entry_with_no_scale_project_writes_no_key(tmp_path):
    registry, path = _registry(tmp_path)
    assert _child(registry).scale_project is None
    assert "scale_project" not in _state(_document(registry, path))


def test_scale_project_is_written_and_read_back(tmp_path):
    registry, path = _registry(tmp_path)
    _child(registry).scale_project = "cawaqs"
    document = _document(registry, path)
    assert _state(document)["scale_project"] == "cawaqs"
    reloaded = RegistryTranslator.from_gts_document(GtsDocument.from_dict(copy.deepcopy(document.to_dict())))
    assert _child(reloaded).scale_project == "cawaqs"
    assert [entry.name for entry in reloaded.repos.values() if entry.scale_project] == ["child-repo"]


def test_a_snapshot_without_the_key_loads_with_none(tmp_path):
    registry, path = _registry(tmp_path)
    data = copy.deepcopy(_document(registry, path).to_dict())
    data["document"]["schema_version"] = "1.4"
    reloaded = RegistryTranslator.from_gts_document(GtsDocument.from_dict(data))
    assert all(entry.scale_project is None for entry in reloaded.repos.values())


def test_scale_project_moves_no_state_hash(tmp_path):
    registry, path = _registry(tmp_path)
    plain = _document(registry, path)
    _child(registry).scale_project = "cawaqs"
    marked = _document(registry, path)
    assert marked.snapshot_hash == plain.snapshot_hash
    assert marked.compute_snapshot_hash() == plain.compute_snapshot_hash()
    assert GtsDocument.from_dict(marked.to_dict()).compute_snapshot_hash() == marked.snapshot_hash
