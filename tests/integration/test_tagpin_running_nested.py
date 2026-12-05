"""TagPin T4: the ComplexGitSync running the install, declared at a tag, is measured by the tag's commit.

On the tag's commit the entry is READY and ALIGNED, its current ref the tag; on another version it is still reported,
FALLBACK_READY, with the line `git checkout <tag>`, and never moved. Real repositories, local bare remotes.
"""

from __future__ import annotations

import warnings
from pathlib import Path

from test_nested_install import _git, _install

from ComplexGitSync.git_repo.git_repo import RefKind, RepoLifecycleState, SyncState


def _tagged(tmp_path: Path, monkeypatch, *, on_tag: bool):
    client, cgs, _, tool = _install(tmp_path, monkeypatch)
    _git(tool, "config", "user.email", "t@example.test")
    _git(tool, "config", "user.name", "Tester")
    _git(tool, "tag", "v1")
    if not on_tag:
        (tool / "next.txt").write_text("next\n", encoding="utf-8")
        _git(tool, "add", "next.txt")
        _git(tool, "commit", "-m", "after the tag")
    cgs.write_text(
        cgs.read_text(encoding="utf-8").replace(
            'default_branch = "main", private = true', 'tag = "v1", private = true'
        ),
        encoding="utf-8",
    )
    return client, cgs, tool


def test_a_tool_checked_out_on_its_declared_tag_is_ready_and_aligned(tmp_path, monkeypatch):
    client, cgs, tool = _tagged(tmp_path, monkeypatch, on_tag=True)

    registry = client.initialise_cgs(cgs, output_path=tmp_path / "ws")

    entry = next(repo for repo in registry.values() if repo.name == "ComplexGitSync")
    assert (
        entry.repo_lifecycle_state is RepoLifecycleState.READY
        and entry.sync_state is SyncState.ALIGNED
    )
    assert entry.current_ref_kind is RefKind.TAG and entry.current_ref_name == "v1"
    assert entry.commit_sha == _git(tool, "rev-parse", "v1^{commit}")


def test_a_tool_on_another_version_is_reported_with_the_checkout_of_the_tag_and_never_moved(
    tmp_path, monkeypatch
):
    client, cgs, tool = _tagged(tmp_path, monkeypatch, on_tag=False)
    head = _git(tool, "rev-parse", "HEAD")

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        registry = client.initialise_cgs(cgs, output_path=tmp_path / "ws")

    assert _git(tool, "rev-parse", "HEAD") == head
    said = [str(w.message) for w in caught if "running this install" in str(w.message)]
    assert said and f"cd {tool} && git checkout v1" in said[0]
    entry = next(repo for repo in registry.values() if repo.name == "ComplexGitSync")
    assert (
        entry.repo_lifecycle_state is RepoLifecycleState.FALLBACK_READY and entry.commit_sha == head
    )
