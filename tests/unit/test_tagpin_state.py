"""TagPin, lane STATE: what a .gts records for a tagged entry, the inherited tag and the schema 1.4
(AdditionalSpecs, *Tagged entries (TagPin)*, F2 and F3).

``targets_tag`` is added by lane CHECKOUT in ``git_repo/git_branch.py``; these tests need it merged.
"""

from __future__ import annotations

import copy
from pathlib import Path
from types import SimpleNamespace

import pytest

from ComplexGitSync.errors import GitSyncError, UnsupportedSnapshotFormatError
from ComplexGitSync.git_repo.git_branch import targets_tag
from ComplexGitSync.git_repo.git_repo import RefKind
from ComplexGitSync.orchestre.discovery_commands import DiscoveryCommands
from ComplexGitSync.tree.cgs_format import CgsDocument
from ComplexGitSync.tree.discovery import discover_nested_configs
from ComplexGitSync.tree.gts_document import GtsDocument
from ComplexGitSync.tree.registry import RegistryTranslator
from ComplexGitSync.tree.snapshot_schema import SnapshotSchema


def _tree(tmp_path: Path, *, nested_root: str = "", lib: str = '"github:o/lib"', deeper: bool = False):
    """``demo`` mounts ``cawaqs`` (a tag typed once); cawaqs.cgs declares ``lib`` (and ``lib``'s own .cgs ``leaf``)."""
    mount = tmp_path / "cawaqs"
    mount.mkdir()
    (mount / "cawaqs.cgs").write_text(
        'project = { name = "cawaqs", default_branch = "cawaqs_4X" }\n'
        f"repos = [\n{nested_root}    {lib},\n]\n",
        encoding="utf-8",
    )
    if deeper:
        (mount / "lib").mkdir()
        (mount / "lib" / "lib.cgs").write_text('project = "lib"\nrepos = [ "github:o/leaf" ]\n', encoding="utf-8")
    source = tmp_path / "tree.cgs"
    source.write_text(
        'project = { name = "demo", default_branch = "main" }\n'
        'repos = [\n    "github:o/demo",\n'
        '    { repository = "github:o/cawaqs", nested_config = "cawaqs.cgs" },\n]\n',
        encoding="utf-8",
    )
    tree = RegistryTranslator.from_cgs_document(CgsDocument.from_toml(source), source)
    # The validator refuses a tag typed on a non-root entry until lane PUBLISHED/T1 lifts it: the tag is set on the entry.
    mount = _named(tree, "cawaqs")
    mount.target_ref_kind, mount.target_ref_name, mount.pinned_tag = RefKind.TAG, "v1", "v1"
    return tree


def _discover_all(tree) -> None:
    while any(c.startswith("discovered:") for c in discover_nested_configs(tree)):
        pass


def _named(tree, name):
    return next(e for e in tree.values() if e.name == name)


def _written(tree) -> dict:
    return copy.deepcopy(RegistryTranslator.to_gts_document(tree, command_origin="load", source_cgs_path=None).to_dict())


# --- F3: the inherited tag ----------------------------------------------------------------------


def test_a_tag_typed_on_the_mount_pins_every_repository_its_cgs_declares(tmp_path):
    tree = _tree(tmp_path, lib='"github:o/lib", { repository = "github:o/lib2", default_branch = "dev" }')
    _discover_all(tree)
    for name in ("lib", "lib2"):
        lib = _named(tree, name)
        assert targets_tag(lib) and (lib.target_ref_kind, lib.target_ref_name) == (RefKind.TAG, "v1")
        assert lib.default_branch is None and lib.fallback_branch is None  # a typed default_branch is ignored


def test_the_tag_goes_down_every_nested_cgs_recursively(tmp_path):
    tree = _tree(tmp_path, deeper=True)
    _discover_all(tree)
    leaf = _named(tree, "leaf")
    assert (leaf.target_ref_kind, leaf.target_ref_name) == (RefKind.TAG, "v1")


def test_a_library_typing_its_own_tag_keeps_it(tmp_path):
    tree = _tree(tmp_path, lib='{ repository = "github:o/lib", tag = "v7" }')
    _discover_all(tree)
    assert _named(tree, "lib").target_ref_name == "v7"


def test_the_nested_root_does_not_move_the_mount_off_its_tag(tmp_path):
    root = '    { repository = "github:o/cawaqs", relative_path = ".", default_branch = "cawaqs_4X", fallback_branch = "main" },\n'
    tree = _tree(tmp_path, nested_root=root)
    _discover_all(tree)
    mount = _named(tree, "cawaqs")
    assert (mount.target_ref_kind, mount.target_ref_name) == (RefKind.TAG, "v1")
    assert mount.fallback_branch is None
    assert (_named(tree, "lib").target_ref_kind, _named(tree, "lib").target_ref_name) == (RefKind.TAG, "v1")


def test_a_branch_mount_is_untouched(tmp_path):
    tree = _tree(tmp_path)
    mount = _named(tree, "cawaqs")
    mount.target_ref_kind, mount.target_ref_name, mount.pinned_tag = RefKind.BRANCH, "main", None
    _discover_all(tree)
    lib = _named(tree, "lib")
    assert lib.target_ref_kind is RefKind.BRANCH and lib.default_branch == "cawaqs_4X"


# --- F2: what the .gts records, and the schema 1.3 ----------------------------------------------


def test_the_gts_names_no_branch_for_a_tagged_entry(tmp_path):
    tree = _tree(tmp_path, lib='{ repository = "github:o/lib", default_branch = "dev", fallback_branch = "other" }')
    _discover_all(tree)
    for entry in tree.values():
        if targets_tag(entry):
            entry.fallback_applied = True
    states = {s["name"]: s for s in _written(tree)["repo_state"]}
    for name in ("cawaqs", "lib"):
        assert states[name]["ref"] == "tag:v1"
        for key in ("default_branch", "fallback_branch", "fallback_applied"):
            assert key not in states[name]
    assert states["cawaqs"]["pinned_tag"] == states["lib"]["pinned_tag"] == "v1"
    assert states["demo"]["ref"] == "branch:main" and "pinned_tag" not in states["demo"]


def test_the_written_snapshot_is_1_3_and_round_trips_a_tagged_entry(tmp_path):
    tree = _tree(tmp_path)
    _discover_all(tree)
    data = _written(tree)
    assert data["document"]["schema_version"] == SnapshotSchema.CURRENT == "1.4"
    reloaded = RegistryTranslator.from_gts_document(GtsDocument.from_dict(data))
    lib = _named(reloaded, "lib")
    assert targets_tag(lib) and lib.pinned_tag == "v1"
    assert lib.default_branch is None and lib.fallback_branch is None  # not the tag's name as a branch


def test_a_1_2_snapshot_loads_under_1_3_and_its_tagged_entry_is_not_adopted_as_a_pin(tmp_path):
    tree = _tree(tmp_path)
    _discover_all(tree)
    data = _written(tree)
    for state in data["repo_state"]:
        state.pop("pinned_tag", None)  # a 1.2 snapshot has none
        if state["name"] == "lib":
            state.update(default_branch="cawaqs_4X", fallback_branch="dev")
    data["document"]["schema_version"] = "1.2"
    reloaded = RegistryTranslator.from_gts_document(GtsDocument.unmeasured(data))
    lib = _named(reloaded, "lib")
    assert not targets_tag(lib) and lib.target_ref_kind is RefKind.TAG and lib.target_ref_name == "v1"
    assert lib.default_branch == "cawaqs_4X"  # loads as today


def test_a_snapshot_after_a_release_load_records_no_pin(tmp_path):
    tree = _tree(tmp_path)
    plain = _named(tree, "demo")
    plain.target_ref_kind, plain.target_ref_name = RefKind.TAG, "v9"  # moved onto a tag by `release load`, not declared
    states = {s["name"]: s for s in _written(tree)["repo_state"]}
    assert "pinned_tag" not in states["demo"]
    reloaded = RegistryTranslator.from_gts_document(GtsDocument.from_dict(_written(tree)))
    assert not targets_tag(_named(reloaded, "demo"))


def test_an_exported_cgs_writes_tag_from_the_pin_only(tmp_path):
    tree = _tree(tmp_path)
    tree.get("root").pinned_tag = "v1"  # in memory only: a typed root tag is never a pin when read (owner, 2026-12-04)
    tree.get("root").target_ref_kind, tree.get("root").target_ref_name = RefKind.TAG, "v1"
    moved = _named(tree, "cawaqs")
    moved.pinned_tag, moved.target_ref_kind, moved.target_ref_name = None, RefKind.TAG, "v9"  # a move wrote it
    repos = {r["project_name"]: r for r in tree.to_cgs().repos}
    assert repos["demo"]["tag"] == "v1" and "tag" not in repos["cawaqs"]


@pytest.mark.parametrize("version", ["1.0", "1.1", "1.3"])
def test_older_snapshots_still_load(tmp_path, version):
    tree = _tree(tmp_path)
    data = _written(tree)
    data["document"]["schema_version"] = version
    assert RegistryTranslator.from_gts_document(GtsDocument.unmeasured(data)).get("root") is not None


def test_a_1_5_snapshot_is_refused_by_name(tmp_path):
    data = _written(_tree(tmp_path))
    data["document"]["schema_version"] = "1.5"
    with pytest.raises(UnsupportedSnapshotFormatError, match="newer ComplexGitSync"):
        GtsDocument.from_dict(data)


def test_a_release_freeze_snapshot_with_tag_targets_loads(tmp_path):
    tree = _tree(tmp_path)
    _discover_all(tree)
    for entry in tree.values():
        if not targets_tag(entry):
            entry.target_ref_kind, entry.target_ref_name = RefKind.TAG, "v2"
    reloaded = RegistryTranslator.from_gts_document(GtsDocument.from_dict(_written(tree)))
    assert _named(reloaded, "demo").target_ref_name == "v2" and not targets_tag(_named(reloaded, "demo"))
    assert _named(reloaded, "lib").pinned_tag == "v1"


# --- F3 5: the refusal, before anything is cloned ------------------------------------------------


class _Runner:
    def __init__(self, held: set[str]):
        self.held = held

    def remote_tag_exists(self, url, tag):
        return url in self.held

    def tag_exists(self, path, tag):
        return str(path) in self.held


def _commands(tree, held):
    client = SimpleNamespace(
        get_dependency_registry=lambda: tree,
        git_runner=_Runner(held),
        _build_remote_url=lambda e: f"remote:{e.name}",
    )
    return DiscoveryCommands(client)


def test_a_library_without_the_tag_is_refused_by_name_before_cloning(tmp_path):
    tree = _tree(tmp_path, lib='"github:o/lib", "github:o/lib2"')
    with pytest.raises(GitSyncError) as raised:
        _commands(tree, {"remote:lib2"}).discover_nested_configs()
    message = str(raised.value)
    assert message.startswith("lib (github:o/lib) does not hold the tag 'v1' that cawaqs pins every repository its .cgs declares to.")
    assert "Nothing was cloned for it and nothing was touched: create the tag 'v1' in lib, or type its own tag for it in" in message
    assert "lib2 (" not in message
    assert not (tmp_path / "cawaqs" / "lib").exists()


def test_libraries_holding_their_tag_pass(tmp_path):
    tree = _tree(tmp_path)
    changes = _commands(tree, {"remote:lib"}).discover_nested_configs()
    assert [c for c in changes if c.startswith("discovered:")] == [f"discovered:{_named(tree, 'lib').repo_id}"]


def test_a_tag_typed_on_the_nested_project_entry_pins_it_and_what_it_declares(tmp_path):
    (tmp_path / "cawaqs").mkdir()
    (tmp_path / "cawaqs" / "cawaqs.cgs").write_text('project = "cawaqs"\nrepos = [ "github:o/lib" ]\n', encoding="utf-8")
    source = tmp_path / "tree.cgs"
    source.write_text(
        'project = "demo"\nrepos = [ "github:o/demo", { repository = "github:o/cawaqs", nested_config = "cawaqs.cgs", tag = "v1" } ]\n',
        encoding="utf-8",
    )
    tree = RegistryTranslator.from_cgs_document(CgsDocument.from_toml(source), source)
    assert _named(tree, "cawaqs").pinned_tag == "v1"
    _discover_all(tree)
    assert _named(tree, "lib").pinned_tag == "v1"
