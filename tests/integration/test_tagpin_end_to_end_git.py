"""TagPin T5, end to end: a project mounted at a tag pins every library its own .cgs declares (the owner's HTBS case).

``demo`` mounts ``core`` with ``tag = "v1"``; ``core.cgs`` declares ``lib-a`` and ``lib-b``, which both hold ``v1`` and sit
on ``main`` otherwise. Real repositories, local bare remotes, no network.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from ComplexGitSync import ComplexGitSyncClient
from ComplexGitSync.errors import GitSyncError
from ComplexGitSync.git_repo.git_repo import RepoLifecycleState
from ComplexGitSync.orchestre.installer import Installer
from ComplexGitSync.tree.settings import UseCase

CORE_CGS = """
project = { name = "core", default_branch = "main" }
repos = [
    { repository = "github:owner/core", relative_path = ".", nested_config = "disabled" },
    { repository = "github:owner/lib-a", relative_path = "lib-a", nested_config = "disabled" },
    { repository = "github:owner/lib-b", relative_path = "lib-b", nested_config = "disabled" },
]
""".lstrip()

ROOT_CGS = """
project = { name = "demo", default_branch = "main" }
repos = [
    { repository = "github:owner/demo", relative_path = ".", nested_config = "disabled" },
    { repository = "github:owner/core", relative_path = "core", nested_config = "core.cgs", tag = "v1" },
    { repository = "github:owner/notes", relative_path = "notes", fallback_branch = "main", private = true, writable = true, nested_config = "disabled" },
]
""".lstrip()


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", "-c", "protocol.file.allow=always", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _seed(tmp_path: Path, name: str, files: dict[str, str] | None = None, *, tagged: bool = False) -> tuple[Path, str]:
    """A bare remote on ``main``; with ``tagged`` it holds ``v1`` on its first commit and a second commit after it."""
    remote = tmp_path / f"{name}-remote.git"
    _git(tmp_path, "init", "--bare", "-b", "main", remote.as_posix())
    seed = tmp_path / f"{name}-seed"
    seed.mkdir()
    _git(seed, "init", "-b", "main")
    _git(seed, "config", "user.email", "t@example.test")
    _git(seed, "config", "user.name", "Tester")
    for path, text in {"README.md": f"{name}\n", **(files or {})}.items():
        (seed / path).write_text(text, encoding="utf-8")
        _git(seed, "add", path)
    _git(seed, "commit", "-m", "initial")
    _git(seed, "remote", "add", "origin", remote.as_posix())
    pinned = _git(seed, "rev-parse", "HEAD")
    if tagged:
        _git(seed, "tag", "v1")
    (seed / "later.txt").write_text("later\n", encoding="utf-8")
    _git(seed, "add", "later.txt")
    _git(seed, "commit", "-m", "later")
    _git(seed, "push", "origin", "main")
    if tagged:
        _git(seed, "push", "origin", "v1")
    return remote, pinned


def _world(tmp_path: Path, monkeypatch, *, lib_b_tagged: bool = True):
    demo, _ = _seed(tmp_path, "demo")
    core, core_pin = _seed(tmp_path, "core", {"core.cgs": CORE_CGS}, tagged=True)
    lib_a, a_pin = _seed(tmp_path, "lib-a", tagged=True)
    lib_b, b_pin = _seed(tmp_path, "lib-b", tagged=lib_b_tagged)
    notes, _ = _seed(tmp_path, "notes")
    remotes = {"demo": demo, "core": core, "lib-a": lib_a, "lib-b": lib_b, "notes": notes}
    spec = tmp_path / "demo.cgs"
    spec.write_text(ROOT_CGS, encoding="utf-8")
    monkeypatch.setattr(Installer, "_use_case_of", lambda self, cgshome: UseCase.STANDALONE)
    client = ComplexGitSyncClient()
    monkeypatch.setattr(client, "_build_remote_url", lambda entry: str(remotes[entry.project_name]))
    return client, spec, {"core": core_pin, "lib-a": a_pin, "lib-b": b_pin}


def _at_the_tag(root: Path, pins: dict[str, str]) -> None:
    assert _git(root / "core", "rev-parse", "HEAD") == pins["core"]
    for name in ("lib-a", "lib-b"):
        path = root / "core" / name
        assert _git(path, "rev-parse", "HEAD") == pins[name], name
        assert _git(path, "branch", "--show-current") == "", f"{name} is detached on its tag"


def _ready(registry) -> None:
    assert registry.is_ready()
    assert {repo.name: repo.repo_lifecycle_state for repo in registry.values() if repo.name.startswith("lib-")} == {
        "lib-a": RepoLifecycleState.READY,
        "lib-b": RepoLifecycleState.READY,
    }


def test_a_tagged_project_pins_its_libraries_through_branch_create_and_checkout(tmp_path, monkeypatch):
    client, spec, pins = _world(tmp_path, monkeypatch)
    root = tmp_path / "ws" / "demo"

    registry = client.bootstrap(spec, "demo", cgs_path=tmp_path / "ws")
    _ready(registry)
    _at_the_tag(root, pins)

    client.branch("X", private=True)
    _ready(client.checkout("X"))
    _at_the_tag(root, pins)
    _ready(client.checkout("main"))
    _at_the_tag(root, pins)
    assert _git(root, "branch", "--show-current") == "main"

    newest = max((root / ".cgitsync" / "state").glob("*.gts"), key=lambda path: path.stat().st_mtime)
    blocks = {m.group(1): m.group(0) for m in re.finditer(r'(?s)\[\[repo_state\]\]\nname = "([^"]+)".*?(?=\n\[\[|\Z)', newest.read_text(encoding="utf-8"))}
    for name in ("lib-a", "lib-b"):  # a tag is a commit: the .gts names no branch for a library
        assert 'ref = "tag:v1"' in blocks[name] and "ref = \"branch:" not in blocks[name], name
    assert "errors=0" in client.status()


def test_a_library_without_the_tag_is_refused_by_name_before_any_clone(tmp_path, monkeypatch):
    client, spec, _ = _world(tmp_path, monkeypatch, lib_b_tagged=False)

    with pytest.raises(GitSyncError) as refused:
        client.bootstrap(spec, "demo", cgs_path=tmp_path / "ws")

    said = str(refused.value)
    assert said.startswith("lib-b (github:owner/lib-b) does not hold the tag 'v1' that core pins every repository its .cgs declares to.")
    assert "lib-a (" not in said
    assert "Nothing was cloned for it and nothing was touched: create the tag 'v1' in lib-b" in said
    assert not (tmp_path / "ws" / "demo" / "core" / "lib-b").exists()
