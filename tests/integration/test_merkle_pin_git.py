"""MerkleRelease, lane PIN: a pinned project is checked against the release root its tag carries (MerkleCore 3.4, 4.5).

``demo`` mounts ``core`` at the tag ``core-1.0.0``; ``core.cgs`` declares ``lib-a`` and ``lib-b``. The tag of ``core`` is
annotated, and its body holds a release root built here from ``MerkleRoot`` and ``ReleaseLink`` (never by ``release freeze``).
Real repositories, local bare remotes, no network.
"""

from __future__ import annotations

import re
import subprocess
import warnings
from pathlib import Path

import pytest

from ComplexGitSync import ComplexGitSyncClient
from ComplexGitSync.errors import GitSyncError
from ComplexGitSync.merkle import MerkleRoot
from ComplexGitSync.operating_space.operating_space import OperatingSpace
from ComplexGitSync.orchestre.installer import Installer
from ComplexGitSync.tree.release_link import ReleaseLink
from ComplexGitSync.tree.settings import UseCase

TAG = "core-1.0.0"
CORE_CGS = """
project = { name = "core", default_branch = "main" }
repos = [
    { repository = "github:owner/core", relative_path = ".", nested_config = "disabled" },
    { repository = "github:owner/lib-a", relative_path = "lib-a", nested_config = "disabled" },
    { repository = "github:owner/lib-b", relative_path = "lib-b", nested_config = "disabled" },
]
""".lstrip()
LIBTAG = "lib-a-1.0.0"
CORE_CGS_INNER = CORE_CGS.replace('relative_path = "lib-a", nested_config', f'relative_path = "lib-a", tag = "{LIBTAG}", nested_config')
ROOT_CGS = f"""
project = {{ name = "demo", default_branch = "main" }}
repos = [
    {{ repository = "github:owner/demo", relative_path = ".", nested_config = "disabled" }},
    {{ repository = "github:owner/core", relative_path = "core", nested_config = "core.cgs", tag = "{TAG}" }},
]
""".lstrip()


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", "-c", "protocol.file.allow=always", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return done.stdout.strip()


class World:
    """Five bare remotes, their seeds, and the client that installs from them."""

    def __init__(self, tmp_path: Path, monkeypatch, *, inner: bool = False) -> None:
        self.tmp = tmp_path
        self.seeds: dict[str, Path] = {}
        self.remotes: dict[str, Path] = {}
        self.first: dict[str, str] = {}
        self._seed("demo")
        self._seed("lib-a", tag=LIBTAG if inner else TAG)
        self._seed("lib-b", tag=TAG)
        self._seed("core", {"core.cgs": CORE_CGS_INNER if inner else CORE_CGS})
        spec = tmp_path / "demo.cgs"
        spec.write_text(ROOT_CGS, encoding="utf-8")
        self.spec = spec
        monkeypatch.setattr(Installer, "_use_case_of", lambda self, cgshome: UseCase.STANDALONE)
        self.client = ComplexGitSyncClient()
        monkeypatch.setattr(self.client, "_build_remote_url", lambda entry: str(self.remotes[entry.project_name]))

    def _seed(self, name: str, files: dict[str, str] | None = None, *, tag: str | None = None) -> None:
        remote = self.tmp / f"{name}-remote.git"
        _git(self.tmp, "init", "--bare", "-b", "main", remote.as_posix())
        seed = self.tmp / f"{name}-seed"
        seed.mkdir()
        _git(seed, "init", "-b", "main")
        _git(seed, "config", "user.email", "t@example.test")
        _git(seed, "config", "user.name", "Tester")
        for path, text in {"README.md": f"{name}\n", **(files or {})}.items():
            (seed / path).write_text(text, encoding="utf-8")
            _git(seed, "add", path)
        _git(seed, "commit", "-m", "initial")
        _git(seed, "remote", "add", "origin", remote.as_posix())
        self.seeds[name], self.remotes[name], self.first[name] = seed, remote, _git(seed, "rev-parse", "HEAD")
        if tag:
            _git(seed, "tag", tag)
        self._later(name)
        _git(seed, "push", "origin", "main")
        if tag:
            _git(seed, "push", "origin", tag)

    def _later(self, name: str) -> str:
        seed = self.seeds[name]
        (seed / f"later{len(list(seed.glob('later*')))}.txt").write_text("later\n", encoding="utf-8")
        _git(seed, "add", ".")
        _git(seed, "commit", "-m", "later")
        return _git(seed, "rev-parse", "HEAD")

    def inner_body(self, *, commit: str | None = None) -> str:
        """A release body of ``lib-a``, the project pinned inside ``core``."""
        row = {"name": "lib-a", "absolute_path": "$CGSTREE", "commit_sha": commit or self.first["lib-a"]}
        root = MerkleRoot.release_root(OperatingSpace.id_of("lib-a"), ReleaseLink.components([row]))
        table = {"project": "lib-a", "tag": LIBTAG} | ReleaseLink.table(root)
        lines = ["[cgitsync_release]", *(f"{key} = {value!r}".replace("'", '"') for key, value in table.items()), "", "[[repo_state]]"]
        return "\n".join([*lines, *(f'{key} = "{value}"' for key, value in row.items()), ""])

    def annotate_inner(self, body: str) -> None:
        seed = self.seeds["lib-a"]
        (self.tmp / "inner.txt").write_text(body, encoding="utf-8")
        _git(seed, "tag", "-f", "-a", LIBTAG, self.first["lib-a"], "-F", (self.tmp / "inner.txt").as_posix())
        _git(seed, "push", "--force", "origin", LIBTAG)

    def body(self, *, root: bool = True, commits: dict[str, str] | None = None, project: str = "core", inner: str | None = None) -> str:
        """A release body of ``core`` at the commits its tag names, with its root computed from them."""
        held = {"core": self.first["core"], "lib-a": self.first["lib-a"], "lib-b": self.first["lib-b"], **(commits or {})}
        paths = {"core": "$CGSTREE", "lib-a": "$CGSTREE/lib-a", "lib-b": "$CGSTREE/lib-b"}
        rows = [{"name": name, "absolute_path": paths[name], "commit_sha": commit} for name, commit in held.items()]
        if inner:  # lib-a is a nested project that carries a verified root: one component of core
            next(row for row in rows if row["name"] == "lib-a")["pinned_root"] = inner
        table = {"project": project, "tag": TAG}
        if root:
            table |= ReleaseLink.table(MerkleRoot.release_root(OperatingSpace.id_of(project), ReleaseLink.components(rows)))
        lines = ["[cgitsync_release]", *(f"{key} = {value!r}".replace("'", '"') for key, value in table.items()), ""]
        for row in rows:
            lines += ["[[repo_state]]", *(f'{key} = "{value}"' for key, value in row.items()), ""]
        return "\n".join(lines)

    def annotate(self, body: str, *, force: bool = False) -> None:
        """The annotated tag of ``core`` at its first commit, carrying *body*; pushed."""
        seed = self.seeds["core"]
        (self.tmp / "body.txt").write_text(body, encoding="utf-8")
        _git(seed, "tag", *(["-f"] if force else []), "-a", TAG, self.first["core"], "-F", (self.tmp / "body.txt").as_posix())
        _git(seed, "push", "--force", "origin", TAG)

    def move_tag(self, name: str, tag: str = TAG) -> str:
        """The lightweight tag of *name* force-moved on its remote to a later commit."""
        seed = self.seeds[name]
        later = self._later(name)
        _git(seed, "push", "origin", "main")
        _git(seed, "tag", "-f", tag, later)
        _git(seed, "push", "--force", "origin", tag)
        return later

    def newest_gts(self, tmp_path: Path) -> Path:
        return max((tmp_path / "ws" / "demo" / ".cgitsync" / "state").glob("*.gts"), key=lambda path: path.stat().st_mtime)


def _block(gts: Path, name: str) -> str:
    blocks = {m.group(1): m.group(0) for m in re.finditer(r'(?s)\[\[repo_state\]\]\nname = "([^"]+)".*?(?=\n\[\[|\Z)', gts.read_text(encoding="utf-8"))}
    return blocks[name]


@pytest.fixture
def world(tmp_path, monkeypatch) -> World:
    return World(tmp_path, monkeypatch)


def _expected_root(world: World) -> str:
    return re.search(r'release_root = "([0-9a-f]{64})"', world.body()).group(1)


def test_a_pinned_project_whose_tag_holds_a_root_installs_ready_and_the_gts_records_it(tmp_path, world):
    world.annotate(world.body())

    with warnings.catch_warnings():
        warnings.simplefilter("error", UserWarning)  # a verified pin says nothing
        registry = world.client.bootstrap(world.spec, "demo", cgs_path=tmp_path / "ws")

    assert registry.is_ready()
    gts = world.newest_gts(tmp_path)
    assert f'pinned_root = "{_expected_root(world)}"' in _block(gts, "core")
    assert "pinned_root" not in _block(gts, "lib-a") and "pinned_root" not in _block(gts, "demo")
    assert 'schema_version = "1.5"' in gts.read_text(encoding="utf-8")


def test_a_library_tag_moved_on_its_remote_after_the_root_was_made_is_refused_by_name_and_nothing_is_installed(tmp_path, world):
    world.annotate(world.body())
    moved = world.move_tag("lib-a")

    with pytest.raises(GitSyncError) as refused:
        world.client.bootstrap(world.spec, "demo", cgs_path=tmp_path / "ws")

    said = str(refused.value)
    assert said.startswith(f"core is pinned to the tag '{TAG}', but its release root does not hold (")
    assert f"lib-a: the release names {world.first['lib-a'][:12]} and the repository holds {moved[:12]}" in said
    assert said.endswith("The tag may have been moved or rewritten on its remote. Nothing was installed for it.")
    assert not list((tmp_path / "ws" / "demo" / ".cgitsync" / "state").glob("*.gts")) if (tmp_path / "ws" / "demo" / ".cgitsync").exists() else True


@pytest.mark.parametrize("annotated", [True, False])
def test_a_tag_with_no_root_installs_ready_with_the_unverified_warning_and_records_none(tmp_path, world, annotated):
    if annotated:
        world.annotate(world.body(root=False))
    else:
        _git(world.seeds["core"], "tag", TAG, world.first["core"])
        _git(world.seeds["core"], "push", "origin", TAG)

    with pytest.warns(UserWarning) as caught:
        registry = world.client.bootstrap(world.spec, "demo", cgs_path=tmp_path / "ws")

    assert registry.is_ready()
    said = [str(w.message) for w in caught if "unverified" in str(w.message)]
    assert said == [
        f"core is pinned to the tag '{TAG}', which carries no release root, so its commits are unverified: the tag was made before release roots "
        "existed, or by hand. Release it again with 'cgitsync release freeze' to give it one."
    ]
    assert "pinned_root" not in world.newest_gts(tmp_path).read_text(encoding="utf-8")


def test_a_body_of_another_project_is_refused_by_name(tmp_path, world):
    world.annotate(world.body(project="other"))

    with pytest.raises(GitSyncError, match=rf"core is pinned to the tag '{TAG}', whose body is a release of 'other', not of this tag's own project\. Nothing was installed for it\."):
        world.client.bootstrap(world.spec, "demo", cgs_path=tmp_path / "ws")


def _second_bootstrap(tmp_path, world):
    gts = tmp_path / "recorded.gts"
    gts.write_bytes(world.newest_gts(tmp_path).read_bytes())
    return lambda: world.client.bootstrap(gts, "demo2", cgs_path=tmp_path / "ws2")


def test_a_second_bootstrap_from_the_gts_holds_when_nothing_moved(tmp_path, world):
    world.annotate(world.body())
    world.client.bootstrap(world.spec, "demo", cgs_path=tmp_path / "ws")
    again = _second_bootstrap(tmp_path, world)

    assert again().is_ready()


def test_a_second_bootstrap_refuses_a_tag_moved_even_when_its_body_was_rewritten_to_match(tmp_path, world):
    world.annotate(world.body())
    world.client.bootstrap(world.spec, "demo", cgs_path=tmp_path / "ws")
    again = _second_bootstrap(tmp_path, world)
    moved = world.move_tag("lib-a")
    world.annotate(world.body(commits={"lib-a": moved}), force=True)  # a rewritten body that is consistent with the moved tag

    with pytest.raises(GitSyncError) as refused:
        again()

    said = str(refused.value)
    recorded = _expected_root(world)
    assert said.startswith(f"core is pinned to the tag '{TAG}', whose commits no longer hash to the release root {recorded[:12]} this .gts recorded (")
    assert f"lib-a: the release names {world.first['lib-a'][:12]} and the repository holds {moved[:12]}" in said
    assert said.endswith("The tag was moved or rewritten on its remote. Nothing was changed.")


def test_a_second_bootstrap_refuses_a_tag_that_lost_its_root(tmp_path, world):
    world.annotate(world.body())
    world.client.bootstrap(world.spec, "demo", cgs_path=tmp_path / "ws")
    again = _second_bootstrap(tmp_path, world)
    world.annotate(world.body(root=False), force=True)

    with pytest.raises(GitSyncError, match=rf"core is pinned to the tag '{TAG}', which carried a release root when this \.gts recorded it and carries none now\. Nothing was changed\."):
        again()


def test_a_1_3_snapshot_loads_with_no_pinned_root(tmp_path, world):
    world.annotate(world.body())
    world.client.bootstrap(world.spec, "demo", cgs_path=tmp_path / "ws")
    from ComplexGitSync.tree.gts_document import GtsDocument
    from ComplexGitSync.tree.registry import RegistryTranslator

    data = GtsDocument.from_toml(world.newest_gts(tmp_path)).to_dict()
    for state in data["repo_state"]:
        state.pop("pinned_root", None)
    data["document"]["schema_version"] = "1.3"
    reloaded = RegistryTranslator.from_gts_document(GtsDocument.unmeasured(data))

    core = next(entry for entry in reloaded.values() if entry.name == "core")
    assert core.pinned_tag == TAG and core.pinned_root is None


def test_a_clone_of_a_tag_brings_the_annotated_tag_object(tmp_path, world):
    """Risk 9 of the plan: ``clone --branch <tag> --single-branch`` is enough, so ``fetch_tags`` is only a fallback."""
    world.annotate(world.body())
    destination = tmp_path / "probe"

    world.client.git_runner.clone(str(world.remotes["core"]), destination, branch=TAG)

    records = world.client.git_runner.tag_records(destination, TAG)
    assert [(name, kind) for name, kind, *_ in records] == [(TAG, "tag")]
    assert "release_root" in records[0][4]


def _inner_world(tmp_path, monkeypatch) -> tuple[World, str]:
    world = World(tmp_path, monkeypatch, inner=True)
    world.annotate_inner(world.inner_body())
    inner_root = re.search(r'release_root = "([0-9a-f]{64})"', world.inner_body()).group(1)
    world.annotate(world.body(inner=inner_root))
    return world, inner_root


def test_a_pin_inside_a_pin_with_both_roots_installs_ready_and_records_both(tmp_path, monkeypatch):
    world, inner_root = _inner_world(tmp_path, monkeypatch)

    with warnings.catch_warnings():
        warnings.simplefilter("error", UserWarning)
        registry = world.client.bootstrap(world.spec, "demo", cgs_path=tmp_path / "ws")

    assert registry.is_ready()
    gts = world.newest_gts(tmp_path)
    assert f'pinned_root = "{inner_root}"' in _block(gts, "lib-a")
    outer = re.search(r'pinned_root = "([0-9a-f]{64})"', _block(gts, "core")).group(1)
    assert outer != inner_root and "pinned_root" not in _block(gts, "lib-b")


def test_a_pin_inside_a_pin_with_the_inner_tag_moved_is_refused_by_name(tmp_path, monkeypatch):
    world, _ = _inner_world(tmp_path, monkeypatch)
    seed = world.seeds["lib-a"]
    moved = world._later("lib-a")  # the annotated tag, body unchanged, force-moved to a later commit
    _git(seed, "push", "origin", "main")
    _git(seed, "tag", "-f", "-a", LIBTAG, moved, "-F", (tmp_path / "inner.txt").as_posix())
    _git(seed, "push", "--force", "origin", LIBTAG)

    with pytest.raises(GitSyncError) as refused:
        world.client.bootstrap(world.spec, "demo", cgs_path=tmp_path / "ws")

    said = str(refused.value)
    assert said.startswith(f"lib-a is pinned to the tag '{LIBTAG}', but its release root does not hold (")
    assert f".: the release names {world.first['lib-a'][:12]} and the repository holds {moved[:12]}" in said
