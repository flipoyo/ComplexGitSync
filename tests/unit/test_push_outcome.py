"""Unit tests for PushOutcome and PushNotComplete (PairGateOwnerBypass F3)."""

from __future__ import annotations

from pathlib import PurePosixPath
from types import SimpleNamespace

import pytest

from ComplexGitSync.errors import GitSyncError
from ComplexGitSync.tree.operations.outcome import RepoOutcome
from ComplexGitSync.tree.operations.push_outcome import PushNotComplete, PushOutcome


@pytest.mark.parametrize(
    ("result", "acted", "failed"),
    [("pushed", True, False), ("up-to-date", False, False), ("skipped", False, False), ("failed", False, True)],
)
def test_acted_and_failed_follow_the_result(result, acted, failed):
    outcome = PushOutcome(name="a", detail="d", result=result)
    assert (outcome.acted, outcome.failed) == (acted, failed)
    assert isinstance(outcome, RepoOutcome)


def test_the_defaults_are_the_frozen_ones():
    outcome = PushOutcome(name="a")
    assert (outcome.repo_id, outcome.branch, outcome.remote, outcome.result, outcome.reason) == ("", None, "origin", "pushed", "")


def test_not_complete_carries_every_outcome_and_the_frozen_text():
    outcomes = (
        PushOutcome(name="beta", repo_id="b", result="pushed"),
        PushOutcome(name="alpha", repo_id="a", result="skipped", reason="why"),
        PushOutcome(name="demo", repo_id="d", result="failed", reason="denied"),
    )
    repos = [
        SimpleNamespace(repo_id="a", name="alpha", relative_path=PurePosixPath(".alpha")),
        SimpleNamespace(repo_id="d", name="demo", relative_path=None),
    ]
    error = PushNotComplete.of(outcomes, repos)
    assert isinstance(error, GitSyncError) and error.outcomes == outcomes
    assert str(error) == (
        "push finished with repositories not pushed (2 of 3 planned):\n"
        "  - alpha (.alpha): skipped: why\n"
        "  - demo (.): failed: denied\n"
        "pushed: 1. Fix the cause and run 'cgitsync push' again: what was pushed is not repeated."
    )
