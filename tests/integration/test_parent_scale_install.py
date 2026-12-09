"""ParentScaleBranch: a nested Parent the tree only reads is read at that Parent's scale, on real repositories.

A root `htbs` on `X` mounts `cawaqs`, private and read-only, on its declared `4X`. `cawaqs` holds `cawaqs.cgs` (a project of
its own, on `4X`) and declares two libraries, each of which holds only `cawaqs_4X`: the branch CaWaQS's own install gives
them. Read at the tree's scale the libraries would be asked for `htbs_X`, which never exists. No network: bare remotes.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from ComplexGitSync import ComplexGitSyncClient
from ComplexGitSync.orchestre.installer import Installer
from ComplexGitSync.tree.git_tree_branch import GitTreeBranches
from ComplexGitSync.tree.operations.preflight import Preflight
from ComplexGitSync.tree.parent_scale import ParentScale
from ComplexGitSync.tree.settings import UseCase

LIBS = ("libA", "libB")


def _git(cwd: Path, *args: str) -> str:
    completed = subprocess.run(["git", "-c", "protocol.file.allow=always", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return completed.stdout.strip()


def _seed(tmp_path: Path, name: str, branches: tuple[str, ...], files: dict[str, str] | None = None) -> Path:
    remote = tmp_path / f"{name}-remote.git"
    _git(tmp_path, "init", "--bare", "-b", "main", remote.as_posix())
    seed = tmp_path / f"{name}-seed"
    seed.mkdir()
    _git(seed, "init", "-b", "main")
    for path, text in {"README.md": f"{name}\n", **(files or {})}.items():
        (seed / path).write_text(text, encoding="utf-8")
        _git(seed, "add", path)
    _git(seed, "-c", "user.email=t@example.test", "-c", "user.name=Tester", "commit", "-m", "initial")
    _git(seed, "remote", "add", "origin", remote.as_posix())
    for branch in branches:
        _git(seed, "push", "origin", f"main:refs/heads/{branch}")
    return remote


def _cawaqs_cgs(parent_tag: str = "") -> str:
    libs = "\n".join(f'    {{ repository = "github:owner/{lib}", relative_path = "{lib}", nested_config = "disabled" }},' for lib in LIBS)
    return f"""
project = {{ name = "cawaqs", default_branch = "4X" }}
repos = [
    {{ repository = "github:owner/cawaqs", relative_path = ".", nested_config = "disabled" }},
{libs}
]
""".lstrip()


def _remotes(tmp_path: Path, *, lib_branches: tuple[str, ...] = ("cawaqs_4X",), parent_cgs: str | None = None) -> dict[str, Path]:
    remotes = {
        "htbs": _seed(tmp_path, "htbs", ("main", "X")),
        "cawaqs": _seed(tmp_path, "cawaqs", ("main", "4X"), {"cawaqs.cgs": parent_cgs or _cawaqs_cgs()}),
        ".localSpec": _seed(tmp_path, "localspec", ("main", "htbs", "htbs_X")),
    }
    remotes.update({lib: _seed(tmp_path, lib, lib_branches) for lib in LIBS})
    return remotes


def _install(tmp_path, monkeypatch, remotes, *, parent_entry='private = true, default_branch = "4X"', workdir="one"):
    cgs = tmp_path / "htbs.cgs"
    cgs.write_text(
        f"""
project = {{ name = "htbs", default_branch = "X" }}
repos = [
    {{ repository = "github:owner/htbs", relative_path = ".", nested_config = "disabled" }},
    {{ repository = "github:owner/cawaqs", relative_path = "cawaqs", {parent_entry} }},
    {{ repository = "github:owner/.localSpec", relative_path = ".agent/.local/.localSpec", fallback_branch = "main", private = true, writable = true, nested_config = "disabled" }},
]
""".lstrip(),
        encoding="utf-8",
    )
    monkeypatch.setattr(Installer, "_use_case_of", lambda self, cgshome: UseCase.STANDALONE)
    client = ComplexGitSyncClient()
    monkeypatch.setattr(client, "_build_remote_url", lambda entry: str(remotes[entry.project_name]))
    registry = client.bootstrap(cgs, "htbs", cgs_path=tmp_path / workdir)
    return client, registry, tmp_path / workdir / "htbs"


def _by_name(registry):
    return {repo.name: repo for repo in registry.values()}


def _on(root: Path, path: str) -> str:
    return _git(root / path, "branch", "--show-current")


def _libs_on(root: Path) -> list[str]:
    return [_on(root, f"cawaqs/{lib}") for lib in LIBS]


def test_the_libraries_of_a_read_only_parent_land_on_the_parents_branch_and_the_tree_is_ready(tmp_path, monkeypatch):
    client, registry, root = _install(tmp_path, monkeypatch, _remotes(tmp_path))
    repos = _by_name(registry)

    assert registry.is_ready()
    assert _libs_on(root) == ["cawaqs_4X", "cawaqs_4X"]
    assert (_on(root, "."), _on(root, "cawaqs")) == ("X", "4X")
    for lib in LIBS:
        assert (repos[lib].target_ref_name, repos[lib].fallback_applied) == ("cawaqs_4X", False)
        assert getattr(repos[lib], "scale_project", "cawaqs") == "cawaqs"
    assert not client.missing_branches  # nothing is offered a `branch create` for a line only the Parent writes
    assert "errors=0" in client.status()
    assert GitTreeBranches(registry, client.git_runner).deviations() == ()


def test_branch_create_checkout_and_back_end_ready_and_the_libraries_never_move(tmp_path, monkeypatch):
    client, registry, root = _install(tmp_path, monkeypatch, _remotes(tmp_path))
    heads = [_git(root / f"cawaqs/{lib}", "rev-parse", "HEAD") for lib in LIBS]

    client.branch("Y", private=True)
    assert client.checkout("Y").is_ready()
    assert (_on(root, "."), _on(root, "cawaqs")) == ("Y", "4X")
    assert _libs_on(root) == ["cawaqs_4X", "cawaqs_4X"]
    assert client.checkout("X").is_ready()

    assert (_on(root, "."), _libs_on(root)) == ("X", ["cawaqs_4X", "cawaqs_4X"])
    assert [_git(root / f"cawaqs/{lib}", "rev-parse", "HEAD") for lib in LIBS] == heads
    for lib in LIBS:
        assert "htbs_Y" not in _git(root / f"cawaqs/{lib}", "branch", "--list", "--all")


def test_the_parent_installed_as_its_own_root_gives_the_same_branch_to_each_repository(tmp_path, monkeypatch):
    remotes = _remotes(tmp_path)
    _, registry, root = _install(tmp_path, monkeypatch, remotes)
    followed = {name: repo.target_ref_name for name, repo in _by_name(registry).items() if name in (*LIBS, "cawaqs")}

    (tmp_path / "own").mkdir()
    own = tmp_path / "own" / "cawaqs.cgs"
    own.write_text(_cawaqs_cgs(), encoding="utf-8")
    client = ComplexGitSyncClient()
    monkeypatch.setattr(client, "_build_remote_url", lambda entry: str(remotes[entry.project_name]))
    reference = client.bootstrap(own, "cawaqs", cgs_path=tmp_path / "two")
    reference_names = {name: repo.target_ref_name for name, repo in _by_name(reference).items()}

    assert followed == {name: reference_names[name] for name in followed}
    assert [_on(tmp_path / "two" / "cawaqs", f"{lib}") for lib in LIBS] == _libs_on(root)


def test_a_tag_on_the_parent_installs_exactly_as_before(tmp_path, monkeypatch):
    remotes = _remotes(tmp_path)
    for seed in ("cawaqs", *LIBS):  # a pinned Parent pins every repository its .cgs declares
        _git(tmp_path / f"{seed}-seed", "-c", "user.email=t@example.test", "-c", "user.name=Tester", "tag", "-a", "v1", "-m", "v1")
        _git(tmp_path / f"{seed}-seed", "push", "origin", "v1")
    _, registry, _ = _install(tmp_path, monkeypatch, remotes, parent_entry='private = true, tag = "v1"')

    for repo in registry.values():
        assert ParentScale.of(registry, repo) is None
        assert getattr(repo, "scale_project", None) is None


def test_a_line_the_parent_lacks_falls_back_and_blocks_no_checkout(tmp_path, monkeypatch):
    remotes = _remotes(tmp_path, lib_branches=("main",))
    client, registry, root = _install(tmp_path, monkeypatch, remotes)
    repos = _by_name(registry)

    assert _libs_on(root) == ["main", "main"]
    assert all(repos[lib].fallback_applied and repos[lib].target_ref_name == "cawaqs_4X" for lib in LIBS)
    assert not client.missing_branches
    assert GitTreeBranches(registry, client.git_runner).deviations() == ()  # waiting, not a deviation
    assert not Preflight._collect_branch_alignment_diagnostics(registry, client.git_runner)


@pytest.mark.xfail(strict=True, reason="checkout_tree step 3 (operations/branch.py) checks out every non-tag target; a read-only entry whose line is missing has none to check out")
def test_a_checkout_leaves_a_line_the_parent_lacks_where_it_is(tmp_path, monkeypatch):
    client, _, root = _install(tmp_path, monkeypatch, _remotes(tmp_path, lib_branches=("main",)))

    client.branch("Y", private=True)
    assert client.checkout("Y").is_ready()
    assert _libs_on(root) == ["main", "main"]


def test_a_nested_scale_parent_does_not_compound_its_names(tmp_path, monkeypatch):
    inner_cgs = 'project = { name = "inner", default_branch = "main" }\nrepos = [{ repository = "github:owner/inner", relative_path = ".", nested_config = "disabled" }, { repository = "github:owner/innerlib", relative_path = "innerlib", nested_config = "disabled" }]\n'
    parent_cgs = _cawaqs_cgs().replace("]\n", '    { repository = "github:owner/inner", relative_path = "inner" },\n]\n')
    remotes = _remotes(tmp_path, parent_cgs=parent_cgs)
    remotes["inner"] = _seed(tmp_path, "inner", ("cawaqs_4X",), {"inner.cgs": inner_cgs})
    remotes["innerlib"] = _seed(tmp_path, "innerlib", ("inner_4X",))
    _, registry, root = _install(tmp_path, monkeypatch, remotes)
    repos = _by_name(registry)

    inner = repos["inner"]
    assert GitTreeBranches(registry).target(inner, "X").name == "cawaqs_4X"  # the outer scale names the inner Parent
    assert ParentScale.of(registry, repos["innerlib"]).branch == "4X"  # and the inner one reads its own subtree from the bare D
    assert repos["innerlib"].target_ref_name == "inner_4X"  # never inner_cawaqs_4X


@pytest.mark.xfail(strict=True, reason="discovery.py restores a mounted Parent's own default only for MountGuard.is_parent, so a promoted private Parent keeps its project's default")
def test_a_nested_scale_parent_is_recorded_on_the_outer_scale_at_install(tmp_path, monkeypatch):
    inner_cgs = 'project = { name = "inner", default_branch = "main" }\nrepos = [{ repository = "github:owner/inner", relative_path = ".", nested_config = "disabled" }, { repository = "github:owner/innerlib", relative_path = "innerlib", nested_config = "disabled" }]\n'
    parent_cgs = _cawaqs_cgs().replace("]\n", '    { repository = "github:owner/inner", relative_path = "inner" },\n]\n')
    remotes = _remotes(tmp_path, parent_cgs=parent_cgs)
    remotes["inner"] = _seed(tmp_path, "inner", ("cawaqs_4X",), {"inner.cgs": inner_cgs})
    remotes["innerlib"] = _seed(tmp_path, "innerlib", ("inner_4X",))
    _, registry, root = _install(tmp_path, monkeypatch, remotes)

    assert _by_name(registry)["inner"].target_ref_name == "cawaqs_4X"
