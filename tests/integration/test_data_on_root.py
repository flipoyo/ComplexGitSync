"""A workspace made before DataOnRoot records its root's ``data`` once its ``.cgs`` is read again.

8.14.1 to 8.16.2 dropped the ``data`` a root declares, so the State they wrote
holds none. The ``.gts`` prevails over the ``.cgs``: a command that loads that
State carries the gap on, and only ``pull`` with the ``.cgs`` records the data.
Real Git and real ``pull``, on local repositories, with no network.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from support.fake_data_backend import FakeDataBackend

from ComplexGitSync.git_repo.data_spec import DataSpec
from ComplexGitSync.merkle import MerkleRoot
from ComplexGitSync.orchestre import ComplexGitSyncClient
from ComplexGitSync.tree.gts_document import GtsDocument
from ComplexGitSync.tree.snapshot_resolver import discover_cgshome

CGS = """project = { name = "demo", default_branch = "main" }
repos = [ { repository = "github:owner/demo", relative_path = ".", data = { backend = "dvc" } } ]
"""


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, text=True, capture_output=True)


def _workspace(tmp_path: Path) -> Path:
    """A cloned root that holds its own ``.cgs``, with *data* declared on the root."""
    remote, root = tmp_path / "demo.git", tmp_path / "cgshome"
    _git(tmp_path, "init", "--bare", "-b", "main", remote.as_posix())
    _git(tmp_path, "clone", remote.as_posix(), root.as_posix())
    _git(root, "config", "user.email", "t@e.st")
    _git(root, "config", "user.name", "Test")
    _git(root, "checkout", "-B", "main")
    (root / "demo.cgs").write_text(CGS, encoding="utf-8")
    (root / ".gitignore").write_text(".cgitsync/\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-m", "initial")
    _git(root, "push", "-u", "origin", "main")
    (root / ".cgitsync").mkdir()  # without it, CGSHOME falls back to the user's default workspace
    return root


def _root_data(client: ComplexGitSyncClient) -> tuple[int | None, DataSpec | None]:
    """The schema and the root's data in a State written by *client*, read back from the disk."""
    state = GtsDocument.from_toml(client.write_gts_snapshot(command_origin="snapshot"))
    assert state.integrity_mismatches() == []
    root = next(repo for repo in state.repo_states if repo["relative_path"] == ".")
    return state.integrity_schema, DataSpec.from_entry(root)


def test_an_old_state_carries_its_gap_on_until_pull_reads_the_cgs_again(tmp_path, monkeypatch):
    root = _workspace(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    for variable in ("HOME", "USERPROFILE"):  # never the real default workspace, even if this setup breaks
        monkeypatch.setenv(variable, str(home))
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)  # read before HOME
    monkeypatch.setenv("CGSHOME", str(root))
    monkeypatch.chdir(root)
    assert discover_cgshome() == root.resolve()

    def client() -> ComplexGitSyncClient:
        made = ComplexGitSyncClient()  # a pull fetches data now; the fake stands for a DVC that has it
        made.orchestre.data_manager.register("dvc", FakeDataBackend)
        return made

    old_build = client()
    old_build.pull(root / "demo.cgs")
    old_build.get_dependency_registry().get("root").data = None  # what 8.14.1 to 8.16.2 did when loading the .cgs
    old_state = Path(old_build.write_gts_snapshot(command_origin="snapshot"))
    old_document = GtsDocument.from_toml(old_state)
    assert old_document.integrity_schema == MerkleRoot.SCHEMA and old_document.integrity_mismatches() == []

    from_gts = client()
    from_gts.pull(old_state)
    assert _root_data(from_gts) == (MerkleRoot.SCHEMA, None)

    from_cgs = client()
    from_cgs.pull(root / "demo.cgs")
    assert _root_data(from_cgs) == (MerkleRoot.DATA_SCHEMA, DataSpec("dvc"))
    assert GtsDocument.from_toml(old_state).snapshot_hash == old_document.snapshot_hash  # the old State keeps its name
