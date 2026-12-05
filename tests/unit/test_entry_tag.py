"""TagPin T5: the PinToolVersion refusal is lifted: a ``tag`` typed on any entry of a ``.cgs`` is valid, and a ``.cgs`` the tool writes
from a tree whose dependency is pinned reads back valid."""

from __future__ import annotations

from ComplexGitSync import ComplexGitSyncClient
from ComplexGitSync.git_repo.git_repo import RefKind
from ComplexGitSync.tree.cgs_format import CgsDocument
from ComplexGitSync.tree.entry_tag import EntryTag
from ComplexGitSync.tree.registry import RegistryTranslator


def _validate(repos):
    CgsDocument.from_dict({"project": "demo", "repos": repos}).validate()


def test_a_tag_on_a_dependency_is_valid():
    _validate(["github:o/demo", {"repository": "github:o/lib", "tag": "v1"}])


def test_a_tag_on_a_private_dependency_is_valid():
    _validate(["github:o/demo", {"repository": "github:o/tool", "tag": "v1", "private": True}])


def test_the_root_keeps_its_tag():
    _validate([{"repository": "github:o/demo", "relative_path": ".", "tag": "v1"}, "github:o/lib"])


def test_the_predicate_names_no_entry_whatever_its_place():
    repos = [{"project_name": "other", "repo_name": "other", "tag": "v1"}, {"project_name": "demo", "repo_name": "demo", "tag": "v1"}]

    assert EntryTag.problems(repos, "demo") == []
    assert EntryTag.problems(repos, None) == []


def test_a_default_branch_on_a_dependency_is_not_touched():
    _validate(["github:o/demo", {"repository": "github:o/tool", "default_branch": "HT-BETA-v9.0.2", "private": True}])


def test_bootstrap_accepts_a_tag_on_a_dependency_and_pins_it(tmp_path):
    spec = tmp_path / "demo.cgs"
    spec.write_text(
        'project = { name = "demo", default_branch = "main" }\nrepos = [\n'
        '  { repository = "github:o/demo", relative_path = "." },\n'
        '  { repository = "github:o/lib", tag = "v1" },\n]\n',
        encoding="utf-8",
    )

    registry = ComplexGitSyncClient().load_cgs(spec)

    lib = next(repo for repo in registry.values() if repo.name == "lib")
    assert (lib.target_ref_kind, lib.target_ref_name, lib.pinned_tag) == (RefKind.TAG, "v1", "v1")


def test_a_cgs_written_from_a_pinned_tree_is_valid_when_read_back(tmp_path):
    source = tmp_path / "tree.cgs"
    source.write_text(
        'project = "demo"\nrepos = [ "github:o/demo", { repository = "github:o/lib", tag = "v1" } ]\n', encoding="utf-8"
    )
    tree = RegistryTranslator.from_cgs_document(CgsDocument.from_toml(source), source)
    written = tmp_path / "written.cgs"

    tree.to_cgs().to_toml(written)

    back = CgsDocument.from_toml(written)
    back.validate()
    assert [repo.get("tag") for repo in back.read("repos")] == [None, "v1"]
