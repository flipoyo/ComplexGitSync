"""DataRoundTrip against the real DVC: the commands a user types, on local remotes, no ``dvc`` among them.

Marked ``dvc`` and skipped where DVC is not installed. Real Git bare remotes and a filesystem DVC
remote; DVC's global directories and ``HOME`` are moved into ``tmp_path``. The first ``dvc add`` of
each dataset is made by hand when the fixture is built, as tracking new data is not cgitsync's yet.

The end-to-end scenario and its two negative tests are marked ``roundtrip`` as well: they run on
demand (``pixi run -e dvc python -m pytest -m roundtrip``), not in CI (DataRoundTrip RD6, owner).
Every other test here runs in the ``dvc`` CI job. Each runs with the data on a child repository and
on the root (DataOnRoot).
"""

from __future__ import annotations

import importlib.util
import re
from dataclasses import dataclass
from pathlib import Path

import pytest
from support.data_tree import DataTree, git, isolate, ledger, states

from ComplexGitSync import ComplexGitSyncClient
from ComplexGitSync.cli import main as cli_main
from ComplexGitSync.errors import GitSyncError
from ComplexGitSync.git_repo.data_runner import DataRunner
from ComplexGitSync.orchestre.installer import Installer
from ComplexGitSync.tree.operations import DataGuard
from ComplexGitSync.tree.settings import UseCase

pytestmark = [
    pytest.mark.dvc,
    pytest.mark.skipif(importlib.util.find_spec("dvc") is None, reason="DVC is not in this environment"),
]

SECRET = "hunter2-not-a-real-password"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    isolate(monkeypatch, tmp_path)
    for name in ("GLOBAL_CONFIG", "SYSTEM_CONFIG", "SITE_CACHE"):
        monkeypatch.setenv(f"DVC_{name}_DIR", str(tmp_path / "dvc-home" / name.lower()))


@pytest.fixture(params=[False, True], ids=["data-on-a-child", "data-on-the-root"])
def on_root(request):
    return request.param


def _dvc(cwd: Path, *args: str) -> None:
    run = DataRunner().dvc(*args, cwd=cwd)
    assert run.ok, run.stderr


def _holding(store: Path, text: str):
    """A seed holding ``dataset.csv`` under DVC, pushed to the filesystem remote *store*."""

    def fill(root: Path) -> None:
        (root / "README.md").write_text("data\n", encoding="utf-8")
        _dvc(root, "init", "-q")
        (root / "dataset.csv").write_text(text, encoding="utf-8")
        _dvc(root, "add", "-q", "dataset.csv")
        store.mkdir()
        _dvc(root, "remote", "add", "-q", "--default", "disk", str(store))
        _dvc(root, "remote", "modify", "-q", "disk", "verify", "true")
        _dvc(root, "push", "-q")

    return fill


@dataclass
class Twin:
    """The tree: its output's folder is ``results`` or the root itself."""

    tree: DataTree
    store: Path
    on_root: bool

    @classmethod
    def make(cls, base: Path, on_root: bool, *, with_input: bool = False) -> Twin:
        store = base / "dvc-store"
        fills = {("root" if on_root else "results"): _holding(store, "v0\n"),
                 "forcing": _holding(base / "forcing-store", "rain\n")}
        tree = DataTree.make(base, on_root=on_root, with_input=with_input, fills=fills)
        return cls(tree, store, on_root)

    @property
    def name(self) -> str:
        return "root" if self.on_root else "results"

    def output(self, root: Path) -> Path:
        return root if self.on_root else root / "results"

    def write(self, root: Path, text: str) -> None:
        dataset = self.output(root) / "dataset.csv"
        dataset.chmod(0o644)
        dataset.write_text(text, encoding="utf-8")

    def read(self, root: Path) -> str:
        return (self.output(root) / "dataset.csv").read_text(encoding="utf-8")

    def object_hash(self, root: Path) -> str:
        pointer = (self.output(root) / "dataset.csv.dvc").read_text(encoding="utf-8")
        return re.search(r"md5: ([0-9a-f]{32})", pointer).group(1)

    def stored(self, md5: str) -> Path:
        return self.store / "files" / "md5" / md5[:2] / md5[2:]

    def head(self, root: Path) -> str:
        return git(self.output(root), "rev-parse", "HEAD")


def _save(client: ComplexGitSyncClient, message: str) -> None:
    client.add()
    client.commit(message)


# --- the acceptance bullets, run by CI ------------------------------------------------------


def test_an_output_changed_without_add_warns_on_push_and_refuses_a_freeze(tmp_path, monkeypatch, on_root):
    twin = Twin.make(tmp_path, on_root)
    client, root = twin.tree.install(monkeypatch)
    assert twin.read(root) == "v0\n"
    first = twin.head(root)
    twin.write(root, "v1, saved on disk only\n")
    before = (twin.head(root), twin.tree.remote_head(twin.name), states(root), ledger(root))

    with pytest.raises(GitSyncError, match=r"release freeze refused(?s:.)*dataset.csv: modified"):
        client.freeze_release("too soon", force_tag="r0")

    assert (twin.head(root), twin.tree.remote_head(twin.name), states(root), ledger(root)) == before
    assert git(twin.output(root), "tag", "--list") == ""
    with pytest.warns(UserWarning, match=r"\(output\): dirty; dataset.csv: modified"):
        client.push()

    _save(client, "dataset v1")
    client.push()
    client.freeze_release("v1", force_tag="r1")

    assert twin.stored(twin.object_hash(root)).is_file()
    git(twin.output(root), "checkout", "-q", first, "--", "dataset.csv.dvc")
    _dvc(twin.output(root), "checkout", "-q", "dataset.csv.dvc")
    assert twin.read(root) == "v0\n"  # the earlier version is still there to restore


def test_a_pointer_pushed_by_hand_to_data_found_nowhere_is_refused_by_name(tmp_path, monkeypatch, on_root):
    twin = Twin.make(tmp_path, on_root)
    client, root = twin.tree.install(monkeypatch)
    folder = twin.output(root)
    twin.write(root, "never uploaded\n")
    _dvc(folder, "add", "-q", "dataset.csv")
    git(folder, "commit", "-qam", "by hand")
    git(folder, "push", "-q", "origin", "HEAD")
    md5 = twin.object_hash(root)
    cached = folder / ".dvc" / "cache" / "files" / "md5" / md5[:2] / md5[2:]
    cached.chmod(0o644)
    cached.unlink()
    if not on_root:
        (root / "note.txt").write_text("waiting to be pushed\n", encoding="utf-8")
        _save(client, "a note")
    waiting = twin.tree.remote_head("root")

    with pytest.raises(GitSyncError, match=r"no repository was pushed(?s:.)*dataset.csv.dvc: not in the remote"):
        client.push()

    assert twin.tree.remote_head("root") == waiting


def test_refs_are_held_back_when_the_check_before_the_push_could_not_run(tmp_path, monkeypatch, on_root):
    """Real ``dvc push`` exits 0 for data found nowhere: the check after it is what holds the refs."""
    twin = Twin.make(tmp_path, on_root)
    client, root = twin.tree.install(monkeypatch)
    twin.write(root, "never uploaded\n")
    _save(client, "result")
    md5 = twin.object_hash(root)
    cached = twin.output(root) / ".dvc" / "cache" / "files" / "md5" / md5[:2] / md5[2:]
    cached.chmod(0o644)
    cached.unlink()
    monkeypatch.setattr(DataGuard, "assert_pushable", lambda self, tree, *, scope: None)  # as a time-out would
    before = twin.tree.remote_head(twin.name)

    with pytest.warns(UserWarning), pytest.raises(GitSyncError, match="its refs were not pushed"):
        client.push()

    assert twin.tree.remote_head(twin.name) == before


def test_data_fetched_and_then_deleted_by_hand_is_a_change(tmp_path, monkeypatch, on_root):
    twin = Twin.make(tmp_path, on_root)
    client, root = twin.tree.install(monkeypatch)
    (twin.output(root) / "dataset.csv").unlink()

    with pytest.raises(GitSyncError, match=r"dataset.csv: deleted(?s:.)*dvc checkout <file>"):
        client.freeze_release("no", force_tag="r0")

    _dvc(twin.output(root), "checkout", "-q", "dataset.csv")  # the remedy the refusal names
    assert twin.read(root) == "v0\n"
    client.freeze_release("yes", force_tag="r1")


def test_a_pointer_staged_but_not_committed_holds_the_push_back(tmp_path, monkeypatch, on_root):
    twin = Twin.make(tmp_path, on_root)
    client, root = twin.tree.install(monkeypatch)
    twin.write(root, "added, not committed\n")
    client.add()

    with pytest.raises(GitSyncError, match="differs from the commit"):
        client.push()


def test_a_changed_input_refuses_push_and_freeze_and_dvc_never_writes_it(tmp_path, monkeypatch, on_root):
    twin = Twin.make(tmp_path, on_root, with_input=True)
    client, root = twin.tree.install(monkeypatch)
    asked: list[tuple[str, tuple[str, ...]]] = []
    real = DataRunner.dvc

    def recorded(runner, *args, cwd, **kwargs):
        asked.append((Path(cwd).name, args))
        return real(runner, *args, cwd=cwd, **kwargs)

    monkeypatch.setattr(DataRunner, "dvc", recorded)
    twin.write(root, "a new result\n")
    _save(client, "result")
    forcing = root / "forcing" / "dataset.csv"
    forcing.chmod(0o644)
    forcing.write_text("edited by hand\n", encoding="utf-8")
    before = (twin.tree.remote_head(twin.name), states(root), ledger(root))
    asked.clear()

    for command in (client.push, lambda: client.freeze_release("no", force_tag="r0")):
        with pytest.raises(GitSyncError, match=r"forcing \(input\): dirty"):
            command()
    assert (twin.tree.remote_head(twin.name), states(root), ledger(root)) == before
    assert not [args for _, args in asked if args[0] in ("add", "commit", "push")]

    with pytest.raises(GitSyncError, match="data of an input"):
        client.add(paths=["forcing/dataset.csv"])
    forcing.write_text("rain\n", encoding="utf-8")
    client.push()
    client.freeze_release("clean", force_tag="r1")

    assert [args for folder, args in asked if folder == "forcing" and args[0] in ("add", "commit", "push")] == []


def test_add_updates_a_pointer_creates_none_and_refuses_a_pipeline_output(tmp_path, monkeypatch, on_root):
    twin = Twin.make(tmp_path, on_root)
    client, root = twin.tree.install(monkeypatch)
    folder = twin.output(root)
    prefix = "" if on_root else "results/"
    old = twin.object_hash(root)
    twin.write(root, "v1\n")
    (folder / "fresh.csv").write_text("never tracked\n", encoding="utf-8")

    client.add(paths=[f"{prefix}dataset.csv", f"{prefix}fresh.csv"])

    assert twin.object_hash(root) != old
    assert sorted(path.name for path in folder.glob("*.dvc") if path.is_file()) == ["dataset.csv.dvc"]
    assert sorted(git(folder, "diff", "--cached", "--name-only").split()) == ["dataset.csv.dvc", "fresh.csv"]

    (folder / "dvc.yaml").write_text("stages:\n  model:\n    cmd: echo m > model\n    outs: [model]\n",
                                     encoding="utf-8")
    _dvc(folder, "repro", "-q")
    lock = (folder / "dvc.lock").read_text(encoding="utf-8")
    with pytest.raises(GitSyncError, match="pipeline"):
        client.add(paths=[f"{prefix}model"])
    assert (folder / "dvc.lock").read_text(encoding="utf-8") == lock
    assert not (folder / "model.dvc").exists()


def test_status_reports_the_data_it_reads_offline(tmp_path, monkeypatch, on_root):
    twin = Twin.make(tmp_path, on_root)
    client, root = twin.tree.install(monkeypatch)

    def data() -> str:
        line = next(line for line in client.status().splitlines()
                    if line.startswith("twin " if on_root else "results "))
        return line.split()[-1]

    assert data() == "ready"
    twin.write(root, "changed\n")
    assert data() == "dirty"


# --- the round trip and its two negative tests, on demand (RD6) --------------------------------


def _cli(*words: str) -> None:
    assert cli_main(list(words)) == 0, words


def _round_trip(tmp_path, monkeypatch, on_root):
    """Bootstrap, dataset A, ``release freeze R1``, dataset B: the commands as typed. No ``dvc`` among them."""
    twin = Twin.make(tmp_path, on_root)
    monkeypatch.setattr(Installer, "_use_case_of", lambda self, cgshome: UseCase.STANDALONE)
    monkeypatch.setattr(ComplexGitSyncClient, "_build_remote_url",
                        lambda self, entry: str(twin.tree.remotes[entry.project_name]))
    _cli("bootstrap", str(twin.tree.cgs), "twin", "--cgs-path", str(tmp_path / "one"))
    root = tmp_path / "one" / "twin"
    monkeypatch.chdir(root)
    monkeypatch.setenv("CGSHOME", str(root))
    assert twin.read(root) == "v0\n"  # the install fetched it
    for words in (("branch", "create", "main"), ("checkout", "main"), ("push",)):
        _cli(*words)
    # a credential a user keeps where DVC keeps it: nothing cgitsync writes may repeat it
    _dvc(twin.output(root), "remote", "add", "-q", "--local", "other", "ssh://store-9/srv/unused")
    _dvc(twin.output(root), "remote", "modify", "-q", "--local", "other", "password", SECRET)
    _cli("add")
    _cli("commit", "ignore the nested repositories")

    hashes = [twin.object_hash(root)]
    twin.write(root, "dataset A\n")
    for words in (("add",), ("commit", "dataset A"), ("push",), ("release", "freeze", "R1", "--force-tag", "R1")):
        _cli(*words)
    hashes.append(twin.object_hash(root))
    released = twin.head(root)
    twin.write(root, "dataset B\n")
    for words in (("add",), ("commit", "dataset B"), ("push",)):
        _cli(*words)
    hashes.append(twin.object_hash(root))
    return twin, root, released, hashes


@pytest.mark.roundtrip
def test_a_fresh_release_load_gives_back_the_commits_and_the_bytes(tmp_path, monkeypatch, on_root):
    twin, _, released, _ = _round_trip(tmp_path, monkeypatch, on_root)

    _cli("release", "load", "R1", "--workspace", "again", "--cgs-path", str(tmp_path / "fresh"))

    restored = tmp_path / "fresh" / "again"
    assert twin.head(restored) == released
    assert twin.read(restored) == "dataset A\n"


@pytest.mark.roundtrip
def test_an_object_gone_from_the_remote_and_the_cache_is_not_ready(tmp_path, monkeypatch, on_root, capsys):
    twin, _, _, hashes = _round_trip(tmp_path, monkeypatch, on_root)
    lost = twin.stored(hashes[1])
    lost.chmod(0o644)
    lost.unlink()
    capsys.readouterr()

    code = cli_main(["release", "load", "R1", "--workspace", "again", "--cgs-path", str(tmp_path / "fresh")])

    said = capsys.readouterr()
    assert code != 0
    assert "NOT_READY" in said.err and "cgitsync release load " in said.err
    assert "READY ready=true" not in said.out


@pytest.mark.roundtrip
def test_no_object_hash_credential_or_address_is_recorded(tmp_path, monkeypatch, on_root, capsys):
    twin, root, _, hashes = _round_trip(tmp_path, monkeypatch, on_root)
    _cli("status")
    _cli("release", "load", "R1", "--workspace", "again", "--cgs-path", str(tmp_path / "fresh"))
    restored = tmp_path / "fresh" / "again"
    said = capsys.readouterr()

    written = [path for home in (root, restored) for path in (home / ".cgitsync").rglob("*") if path.is_file()]
    written += [path for home in (root, restored) for path in home.glob("*.lgr")]
    assert any(path.suffix == ".gts" for path in written) and any(path.suffix == ".log" for path in written)
    texts = [path.read_text(encoding="utf-8", errors="replace") for path in written]
    texts.append(git(twin.tree.remotes["root"], "cat-file", "-p", "twin-R1"))
    texts += [said.out, said.err]
    for secret in (*hashes, SECRET, str(twin.store)):
        assert not [text[:200] for text in texts if secret in text], secret
