"""``status`` prints the guard's stray-repository warning lines and never counts them as errors (CommitIntegrity C4).

The lines are the guard's own (``StrayRepositoryGuard.status_lines``); this file stubs that method and checks
what ``status`` does with its answer.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ComplexGitSync.orchestre import reporting as reporting_module


def _view() -> SimpleNamespace:
    counts = SimpleNamespace(dirty=0, staged=0, ahead=0, behind=0, unmeasured=0, recorded_mismatch=0, errors=0)
    state = SimpleNamespace(is_ready=True, registry_complete=True)
    return SimpleNamespace(
        is_empty=False, rows=[], counts=counts, use_case="usr", tree_state=state, profile="p",
        branch_label="main", incoherent=[], memory_dirty=False, workspace=".", crypt=[], data=[],
    )


def _status(monkeypatch: pytest.MonkeyPatch, tmp_path, status_lines) -> tuple[str, object]:
    client = SimpleNamespace(get_dependency_registry=lambda: None, _workspace_root=lambda: tmp_path)
    monkeypatch.setattr(reporting_module.NestedHint, "status_lines", staticmethod(lambda tree: []))
    monkeypatch.setattr(reporting_module.StrayRepositoryGuard, "status_lines", staticmethod(status_lines))
    reporting = reporting_module.Reporting(client)
    monkeypatch.setattr(reporting, "_collect_status", _view)
    monkeypatch.setattr(reporting, "_findings", lambda: ())
    return reporting.status(), client


def test_finding_prints_a_warning_naming_repository_and_path(monkeypatch, tmp_path):
    seen = []
    line = "warning: stray repository in root: sub/x is recorded as a repository (gitlink) in root"
    out, client = _status(monkeypatch, tmp_path, lambda c: seen.append(c) or [line])
    assert line in out.splitlines()
    assert "errors=0" in out.splitlines()[0]
    assert seen == [client]


def test_no_finding_prints_no_line(monkeypatch, tmp_path):
    out, _ = _status(monkeypatch, tmp_path, lambda c: [])
    assert "stray repository" not in out
    assert "errors=0" in out
