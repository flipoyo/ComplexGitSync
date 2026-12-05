"""TagPin F1: a tagged entry is never reached by a branch move."""

from __future__ import annotations

import pytest

from ComplexGitSync.git_repo.git_branch import BranchSource, resolve_propagated_ref, targets_tag
from ComplexGitSync.git_repo.git_repo import RefKind, WorkingRepo


def _tagged(**extra) -> WorkingRepo:
    return WorkingRepo(repo_id="a", name="a", pinned_tag="v1.0", **extra)


def test_targets_tag_needs_kind_and_name():
    assert targets_tag(_tagged())
    assert not targets_tag(WorkingRepo(repo_id="a", name="a", target_ref_name="main"))
    moved = WorkingRepo(repo_id="a", name="a", target_ref_kind=RefKind.TAG, target_ref_name="v1.0")
    assert not targets_tag(moved)  # moved to a tag, not pinned
    assert resolve_propagated_ref(moved, "main").kind is RefKind.BRANCH  # `checkout main` leaves it


@pytest.mark.parametrize("extra", [{}, {"private": True}, {"private": True, "writable": True}, {"default_branch": "dev"}])
@pytest.mark.parametrize("guest", [False, True])
def test_branch_move_keeps_the_tag(extra, guest):
    res = resolve_propagated_ref(_tagged(**extra), "feature", project_name="proj", guest=guest)
    assert (res.name, res.kind, res.source) == ("v1.0", RefKind.TAG, BranchSource.TAG)


def test_tag_move_is_unchanged():
    res = resolve_propagated_ref(WorkingRepo(repo_id="a", name="a"), "v2", ref_kind=RefKind.TAG)
    assert (res.name, res.kind) == ("v2", RefKind.TAG)
