"""PinToolVersion P1: a ``tag`` on an entry of a ``.cgs`` other than the root is refused by name, before anything is cloned."""

from __future__ import annotations

import pytest

from ComplexGitSync import ComplexGitSyncClient
from ComplexGitSync.errors import ConfigValidationError
from ComplexGitSync.tree.cgs_format import CgsDocument
from ComplexGitSync.tree.entry_tag import EntryTag


def _validate(repos):
    CgsDocument.from_dict({"project": "demo", "repos": repos}).validate()


def test_a_tag_on_a_dependency_is_refused_naming_the_repository_and_the_form_that_works():
    with pytest.raises(ConfigValidationError) as refused:
        _validate(["github:o/demo", {"repository": "github:o/lib", "tag": "v1"}])

    said = str(refused.value)
    assert "repos[1] (github:o/lib)" in said and "types 'tag'" in said
    assert 'default_branch = "<release branch>" with private = true' in said


def test_a_tag_on_a_private_dependency_is_refused_too():
    with pytest.raises(ConfigValidationError, match="types 'tag'"):
        _validate(["github:o/demo", {"repository": "github:o/tool", "tag": "v1", "private": True}])


def test_the_root_keeps_its_tag():
    _validate([{"repository": "github:o/demo", "relative_path": ".", "tag": "v1"}, "github:o/lib"])


def test_a_lone_entry_is_the_root_and_keeps_its_tag():
    _validate([{"repository": "github:o/demo", "tag": "v1"}])


def test_the_entry_named_after_the_project_is_the_root_when_none_is_dotted():
    repos = [{"project_name": "other", "repo_name": "other"}, {"project_name": "demo", "repo_name": "demo", "tag": "v1"}]

    assert EntryTag.problems(repos, "demo") == []
    assert len(EntryTag.problems([{**repos[0], "tag": "v1"}, repos[1]], "demo")) == 1


def test_a_default_branch_on_a_dependency_is_not_touched():
    _validate(["github:o/demo", {"repository": "github:o/tool", "default_branch": "HT-BETA-v9.0.2", "private": True}])


def test_bootstrap_refuses_before_anything_is_cloned(tmp_path):
    spec = tmp_path / "demo.cgs"
    spec.write_text(
        'project = { name = "demo", default_branch = "main" }\nrepos = [\n'
        '  { repository = "github:o/demo", relative_path = "." },\n'
        '  { repository = "github:o/lib", tag = "v1" },\n]\n',
        encoding="utf-8",
    )

    with pytest.raises(ConfigValidationError, match="types 'tag'"):
        ComplexGitSyncClient().bootstrap(spec, "demo", cgs_path=tmp_path / "w")

    assert not (tmp_path / "w").exists()
