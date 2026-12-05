"""ReleaseLink — the table of a release tag body, its components, and the six problems (MerkleCore section 4.4)."""

from __future__ import annotations

import pytest

from ComplexGitSync.merkle import MerkleError, MerkleRoot
from ComplexGitSync.operating_space.operating_space import OperatingSpace
from ComplexGitSync.tree.release_link import ReleaseLink

C1, C2, C3 = "1" * 40, "2" * 40, "3" * 40
R = "a" * 64
OS = OperatingSpace.id_of("Alpha")


def _row(path: str, commit: str | None = C1, pinned_root: str | None = None, name: str = "r") -> dict:
    row = {"name": name, "absolute_path": "$CGSTREE" if path == "." else f"$CGSTREE/{path}", "commit_sha": commit}
    if pinned_root:
        row["pinned_root"] = pinned_root
    return row


def test_the_table_the_presence_and_the_short_form():
    table = ReleaseLink.table(R)
    assert table == {"release_schema": 1, "release_root": R}
    assert ReleaseLink.has_root(table) and not ReleaseLink.has_root({"project": "Alpha"})
    assert ReleaseLink.short(table) == "a" * 12 and ReleaseLink.short({}) == ""


def test_components_are_paths_and_commits():
    rows = [_row(".", C1), _row("docs", C2), _row("src/a", C3)]
    assert sorted(ReleaseLink.components(rows)) == [(".", C1), ("docs", C2), ("src/a", C3)]


def test_a_pin_root_collapses_its_subtree_into_one_nested_component():
    rows = [_row(".", C1), _row("lib", C2, pinned_root=R), _row("lib/x", C3), _row("lib/x/y", C3), _row("libs", C3)]
    assert sorted(ReleaseLink.components(rows)) == [(".", C1), ("lib", "release:" + R), ("libs", C3)]


def test_the_outermost_of_two_nested_pin_roots_wins():
    rows = [_row("lib/in", C3, pinned_root="b" * 64), _row("lib", C2, pinned_root=R), _row("lib/in/z", C3)]
    assert ReleaseLink.components(rows) == [("lib", "release:" + R)]


def test_the_pinned_root_of_the_root_row_itself_is_ignored_and_paths_are_rebased():
    rows = [_row(".", C1, pinned_root=R), _row("lib", C2, pinned_root=R), _row("lib/x", C3), _row("elsewhere", C3)]
    assert sorted(ReleaseLink.components(rows)) == [(".", C1), ("elsewhere", C3), ("lib", "release:" + R)]
    rebased = ReleaseLink.components(rows, "$CGSTREE/lib")
    assert sorted(rebased) == [(".", C2), ("x", C3)]


def test_a_nested_path_is_rebased_on_a_given_root():
    rows = [_row("p", C1), _row("p/a", C2), _row("p/b/c", C3, pinned_root=R), _row("p/b/c/d", C3), _row("q", C3)]
    assert sorted(ReleaseLink.components(rows, "$CGSTREE/p")) == [(".", C1), ("a", C2), ("b/c", "release:" + R)]


def test_a_row_with_no_commit_or_outside_the_tree_is_refused():
    with pytest.raises(MerkleError, match="'bad' has no commit, so it has no place in a release root"):
        ReleaseLink.components([_row("a", None, name="bad")])
    with pytest.raises(MerkleError, match="'out' is outside the tree and has no place in a release root"):
        ReleaseLink.components([{"name": "out", "absolute_path": "/elsewhere", "commit_sha": C1}])
    with pytest.raises(MerkleError, match="'none' is outside the tree"):
        ReleaseLink.components([{"name": "none", "commit_sha": C1}])


def _release(components):
    return ReleaseLink.table(MerkleRoot.release_root(OS, components))


LIVE = [(".", C1), ("docs", C2)]


def test_problem_1_no_root():
    assert ReleaseLink.problems(OS, {"project": "Alpha"}, LIVE) == ["carries no release root"] == [ReleaseLink.NO_ROOT]


@pytest.mark.parametrize("version", [None, 0, -1, "1", True])
def test_problem_2_a_schema_that_is_not_one(version):
    table = {"release_schema": version, "release_root": R}
    assert ReleaseLink.problems(OS, table, LIVE) == [f"release_schema {version!r} is not a release schema"]
    assert ReleaseLink.problems(OS, {"release_root": R}, LIVE) == ["release_schema None is not a release schema"]


def test_problem_2_a_newer_schema():
    assert ReleaseLink.problems(OS, {"release_schema": 2, "release_root": R}, LIVE) == [
        "release_schema 2 is newer than this build reads (1): upgrade ComplexGitSync"
    ]


@pytest.mark.parametrize("root", ["abc", "A" * 64, 5])
def test_problem_3_a_root_that_is_not_64_hex(root):
    assert ReleaseLink.problems(OS, {"release_schema": 1, "release_root": root}, LIVE) == [f"release_root {root!r} is not a 64-digit hex digest"]


def test_problem_4_the_body_was_edited():
    table = ReleaseLink.table(MerkleRoot.release_root(OS, LIVE))
    assert ReleaseLink.problems(OS, table, LIVE, claimed=LIVE) == []
    edited = [(".", C1), ("docs", C3)]
    assert ReleaseLink.problems(OS, table, LIVE, claimed=edited) == [
        "the release root does not hash the commits the release itself lists: the tag body was edited"
    ]


def test_problem_5_each_component_that_differs_sorted_by_path():
    claimed = [(".", C1), ("docs", C2), ("gone", C3), ("lib", "release:" + R)]
    table = _release(claimed)
    live = [(".", C1), ("docs", C3), ("lib", "release:" + "b" * 64), ("new", C1)]
    assert ReleaseLink.problems(OS, table, live, claimed) == [
        f"docs: the release names {C2[:12]} and the repository holds {C3[:12]}",
        "gone: the release lists a repository the tree does not hold",
        f"lib: the release names release:{R[:12]} and the repository holds release:{'b' * 12}",
        "new: the tree holds a repository the release does not list",
    ]


def test_problem_6_without_claimed_only_the_root_can_be_named():
    table = _release(LIVE)
    assert ReleaseLink.problems(OS, table, LIVE) == []
    other = [(".", C1), ("docs", C3)]
    assert ReleaseLink.problems(OS, table, other) == [f"the commits held do not hash to the release root {table['release_root'][:12]}"]
