"""TagPin T4: RunningInstall._record measures a tagged entry by the commit the tag peels to."""

from __future__ import annotations

import warnings
from pathlib import Path
from types import SimpleNamespace

from ComplexGitSync.git_repo.git_repo import RefKind, RepoLifecycleState, SyncState
from ComplexGitSync.orchestre.running_install import RunningInstall


class _Runner:
    def __init__(self, head: str, tag_commit: str | None, branch: str | None) -> None:
        self.head, self.tag_commit, self.branch = head, tag_commit, branch

    def current_branch(self, path):
        return self.branch

    def rev_parse_head(self, path):
        return self.head

    def ref_sha(self, path, ref):
        return self.tag_commit if ref == "refs/tags/v1" else None

    def has_uncommitted_changes(self, path):
        return False


def _record(runner: _Runner, kind: RefKind = RefKind.TAG):
    entry = SimpleNamespace(
        name="tool",
        absolute_path=Path("/x/tool"),
        target_ref_kind=kind,
        target_ref_name="v1",
        pinned_tag="v1" if kind is RefKind.TAG else None,
        repo_lifecycle_state=None,
        sync_state=None,
    )
    client = SimpleNamespace(
        git_runner=runner,
        _log_event=lambda *a, **k: None,
        _log_repo_transition=lambda *a, **k: None,
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        RunningInstall._record(client, entry)
    return entry, [str(w.message) for w in caught]


def test_head_on_the_tag_commit_is_ready_aligned_and_recorded_as_the_tag():
    entry, said = _record(_Runner("abc", "abc", None))
    assert (
        entry.repo_lifecycle_state is RepoLifecycleState.READY
        and entry.sync_state is SyncState.ALIGNED
    )
    assert (entry.current_ref_kind, entry.current_ref_name) == (RefKind.TAG, "v1") and not said


def test_head_elsewhere_is_fallback_ready_with_the_checkout_of_the_tag():
    entry, said = _record(_Runner("def", "abc", "main"))
    assert (
        entry.repo_lifecycle_state is RepoLifecycleState.FALLBACK_READY
        and entry.current_ref_name == "main"
    )
    assert said and "git checkout v1" in said[0]


def test_a_detached_head_off_the_tag_names_its_commit():
    entry, said = _record(_Runner("def4567890", "abc", None))
    assert entry.current_ref_name == "def4567" and said


def test_a_branch_target_still_compares_branch_names():
    entry, said = _record(_Runner("abc", None, "v1"), kind=RefKind.BRANCH)
    assert (
        entry.repo_lifecycle_state is RepoLifecycleState.READY
        and entry.current_ref_kind is RefKind.BRANCH
        and not said
    )
