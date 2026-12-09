"""ParentScaleBranch P3/P6/P7: what the install and `status` say about a followed line, and that a followed line is only read.

The texts are the frozen ones of AdditionalSpecs, word for word. The report is driven by ``ParentScale.of``, answered here by a
fake so these tests hold whichever rule feeds it; the pull and the missing-branch tests use real repositories and local bare
remotes, a read-only entry being exactly what a scale entry is (``effective_private and not effective_writable``).
"""

from __future__ import annotations

import subprocess
import warnings
from pathlib import Path

import pytest

from ComplexGitSync import ComplexGitSyncClient
from ComplexGitSync.errors import GitSyncError
from ComplexGitSync.git_repo.git_repo import RepoScope
from ComplexGitSync.orchestre import reporting

parent_scale = pytest.importorskip("ComplexGitSync.tree.parent_scale")
pytestmark = pytest.mark.skipif(not hasattr(parent_scale, "ScaleParent"), reason="ParentScale (lane RULE) is not merged yet")


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", "-c", "protocol.file.allow=always", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _seed(tmp_path: Path, name: str) -> Path:
    remote = tmp_path / f"{name}-remote.git"
    _git(tmp_path, "init", "--bare", "-b", "main", remote.as_posix())
    seed = tmp_path / f"{name}-seed"
    seed.mkdir()
    _git(seed, "init", "-b", "main")
    _git(seed, "config", "user.email", "t@example.test")
    _git(seed, "config", "user.name", "Tester")
    (seed / "README.md").write_text(f"{name}\n", encoding="utf-8")
    _git(seed, "add", "README.md")
    _git(seed, "commit", "-m", "initial")
    _git(seed, "remote", "add", "origin", remote.as_posix())
    _git(seed, "push", "-u", "origin", "main")
    return remote


def _tree(tmp_path: Path):
    """A root `demo`, a public `leaf` and a read-only private `par`; returns the client, the .cgs and the remotes."""
    remotes = {name: _seed(tmp_path, name) for name in ("demo", "leaf", "par")}
    cgs = tmp_path / "demo.cgs"
    cgs.write_text(
        """
project = { name = "demo", default_branch = "main" }
repos = [
    { repository = "github:owner/demo", relative_path = "." },
    { repository = "github:owner/leaf", relative_path = "deps/leaf" },
    { repository = "github:owner/par", relative_path = "par", default_branch = "main", private = true, nested_config = "disabled" },
]
""".lstrip(),
        encoding="utf-8",
    )
    home = tmp_path / "ws" / "demo"
    home.parent.mkdir(parents=True)
    _git(home.parent, "clone", "-q", remotes["demo"].as_posix(), home.as_posix())
    client = ComplexGitSyncClient()
    client._build_remote_url = lambda entry: str(remotes[entry.project_name])  # type: ignore[method-assign]
    return client, cgs, remotes


def _advance(tmp_path: Path, name: str) -> str:
    seed = tmp_path / f"{name}-seed"
    (seed / "more.txt").write_text("more\n", encoding="utf-8")
    _git(seed, "add", "more.txt")
    _git(seed, "commit", "-m", "more")
    _git(seed, "push", "origin", "main")
    return _git(seed, "rev-parse", "HEAD")


def _follow(monkeypatch, registry, *, branch: str = "4X") -> None:
    """Answer `ParentScale.of` as RULE will: `leaf` is read at the scale of `par`, which is not itself in its subtree."""
    par = next(repo for repo in registry.values() if repo.name == "par")
    scale = parent_scale.ScaleParent(repo_id=par.repo_id, project="par", branch=branch)
    monkeypatch.setattr(reporting.ParentScale, "of", staticmethod(lambda tree, entry: scale if entry.name == "leaf" else None))


def _lines(client, registry) -> list[str]:
    return reporting._ParentScaleLines(client).lines(registry)


def test_the_report_line_is_named_once_per_parent_with_the_frozen_words(tmp_path, monkeypatch):
    client, cgs, _ = _tree(tmp_path)
    registry = client.initialise_cgs(cgs, output_path=tmp_path / "ws")
    _follow(monkeypatch, registry)
    leaf = next(repo for repo in registry.values() if repo.name == "leaf")

    lines = _lines(client, registry)

    assert lines[0] == (
        "info: par is read here, not written: its 1 nested repositories are read at the scale of par, on the branches its own install "
        f"gives them for 4X (for example {leaf.target_ref_name}). Nothing in this tree moves or writes them."
    )
    assert [line.split(":")[0] for line in lines] == ["info"]  # no tag, no fallback: nothing else


def test_the_freeze_hint_appears_only_when_a_tag_peels_to_the_followed_commit(tmp_path, monkeypatch):
    client, cgs, _ = _tree(tmp_path)
    registry = client.initialise_cgs(cgs, output_path=tmp_path / "ws")
    _follow(monkeypatch, registry)
    par = next(repo for repo in registry.values() if repo.name == "par")
    _git(par.absolute_path, "config", "user.email", "t@example.test")
    _git(par.absolute_path, "config", "user.name", "Tester")
    assert not any(line.startswith("hint:") for line in _lines(client, registry))  # no tag at all

    (par.absolute_path / "later.txt").write_text("later\n", encoding="utf-8")
    _git(par.absolute_path, "add", "later.txt")
    _git(par.absolute_path, "commit", "-m", "later")
    _git(par.absolute_path, "tag", "par-1.0.0")  # a tag of the Parent, on a commit the tree does not follow
    assert not any(line.startswith("hint:") for line in _lines(client, registry))

    _git(par.absolute_path, "tag", "-a", "par-0.9.0", "-m", "annotated", par.commit_sha)  # annotated: peels to the followed commit
    _git(par.absolute_path, "tag", "par-0.8.0", par.commit_sha)  # lightweight, same commit, sorted before
    hint = next(line for line in _lines(client, registry) if line.startswith("hint:"))

    assert hint == (
        f"hint: the commit of par followed here, {par.commit_sha[:12]}, is held by its tag par-0.9.0. To freeze the follow into a pin, "
        'type tag = "par-0.9.0" on the par entry of the .cgs: a tag is checked against its release root and never moves.'
    )


def test_the_fallback_notice_names_the_parents_own_command(tmp_path, monkeypatch):
    client, cgs, _ = _tree(tmp_path)
    registry = client.initialise_cgs(cgs, output_path=tmp_path / "ws")
    _follow(monkeypatch, registry)
    par = next(repo for repo in registry.values() if repo.name == "par")
    leaf = next(repo for repo in registry.values() if repo.name == "leaf")
    leaf.fallback_applied, leaf.target_ref_name, leaf.resolved_ref_name = True, "par_4X", "main"

    notice = next(line for line in _lines(client, registry) if line.startswith("warning:"))

    assert notice == (
        "warning: leaf of par have no branch par_4X yet, so each was cloned on its fallback branch main. This tree only reads par, "
        f"so it is for par to create it: in {par.absolute_path}, run\n  cgitsync branch create 4X && cgitsync checkout 4X"
    )


def test_the_install_end_block_prints_the_info_and_warns_the_fallback(tmp_path, monkeypatch, capsys):
    client, cgs, _ = _tree(tmp_path)
    registry = client.initialise_cgs(cgs, output_path=tmp_path / "ws")
    _follow(monkeypatch, registry)
    leaf = next(repo for repo in registry.values() if repo.name == "leaf")
    leaf.fallback_applied, leaf.target_ref_name, leaf.resolved_ref_name = True, "par_4X", "main"
    capsys.readouterr()

    with pytest.warns(UserWarning, match=r"leaf of par have no branch par_4X yet"):
        client._reporting.announce_parent_scale(registry)

    assert capsys.readouterr().err.startswith("info: par is read here, not written")


def test_a_tree_with_nothing_followed_says_nothing(tmp_path, monkeypatch, capsys):
    client, cgs, _ = _tree(tmp_path)
    registry = client.initialise_cgs(cgs, output_path=tmp_path / "ws")
    monkeypatch.setattr(reporting.ParentScale, "of", staticmethod(lambda tree, entry: None))

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        client._reporting.announce_parent_scale(registry)

    assert _lines(client, registry) == [] and capsys.readouterr().err == ""


def test_missing_branches_and_its_branch_create_line_skip_a_read_only_entry(tmp_path):
    client, cgs, _ = _tree(tmp_path)
    registry = client.initialise_cgs(cgs, output_path=tmp_path / "ws")
    par = next(repo for repo in registry.values() if repo.name == "par")
    assert par.effective_private and not par.effective_writable  # what a scale entry is
    par.fallback_applied, par.target_ref_name, par.resolved_ref_name = True, "par_4X", "main"

    client._assert_nested_discovery_complete()

    assert all(block["repo"] != "par" for block in client.missing_branches)
    assert not any("par_4X" in block["command"] for block in client.missing_branches)


def test_a_plain_pull_fast_forwards_a_read_only_line_and_pull_private_never_reaches_it(tmp_path, monkeypatch):
    client, cgs, _ = _tree(tmp_path)
    registry = client.initialise_cgs(cgs, output_path=tmp_path / "ws")
    par = next(repo for repo in registry.values() if repo.name == "par")
    assert not RepoScope.PRIVATE.includes(par) and RepoScope.ALL.includes(par)

    # --private first: the remote has moved, a local commit exists, and a force pull of the private scope would drop it.
    _git(par.absolute_path, "config", "user.email", "t@example.test")
    _git(par.absolute_path, "config", "user.name", "Tester")
    (par.absolute_path / "mine.txt").write_text("mine\n", encoding="utf-8")
    _git(par.absolute_path, "add", "mine.txt")
    _git(par.absolute_path, "commit", "-m", "local, unpushed")
    local = _git(par.absolute_path, "rev-parse", "HEAD")
    with pytest.raises(GitSyncError, match=r"no writable configuration repository.*read-only: par"):
        client.pull_force(cgs, private=True)
    assert _git(par.absolute_path, "rev-parse", "HEAD") == local  # never reached

    # then a plain pull of a clean line: fast-forwarded to the tip, nothing else written.
    _git(par.absolute_path, "reset", "--hard", "-q", "HEAD~1")
    tip = _advance(tmp_path, "par")
    (tmp_path / "ws" / "demo" / "demo.cgs").write_text(cgs.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.chdir(tmp_path / "ws" / "demo")  # pull resolves the root from the workspace
    client.pull(cgs)
    assert _git(par.absolute_path, "rev-parse", "HEAD") == tip
    assert _git(par.absolute_path, "status", "--porcelain") == ""
