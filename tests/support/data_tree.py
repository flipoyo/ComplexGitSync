"""data_tree — a small tree of real Git repositories that hold data, on local bare remotes.

Used by the DataRoundTrip tests. The root, an output (``results``) and, when asked, an input
(``forcing``, private and not writable). Data can be declared on the root instead of ``results``
(DataOnRoot). Nothing reaches the network, and ``HOME`` is never the real one.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ComplexGitSync import ComplexGitSyncClient
from ComplexGitSync.orchestre.installer import Installer
from ComplexGitSync.tree.settings import UseCase

GIT = ("-c", "user.email=t@example.test", "-c", "user.name=Tester")
DATA = ', data = { backend = "dvc" }'


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *GIT, *args], cwd=cwd, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def isolate(monkeypatch, tmp_path: Path) -> None:
    """A throwaway ``HOME`` and a Git identity, so no test touches the user's own."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    for variable in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(variable, str(home))
    for variable in ("XDG_STATE_HOME", "CGSHOME", "CGSPATH"):
        monkeypatch.delenv(variable, raising=False)
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "Tester")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "t@example.test")


def seed(base: Path, name: str, fill: Callable[[Path], None]) -> Path:
    """A bare remote holding one commit, whose working files *fill* writes."""
    remote = base / f"{name}-remote.git"
    git(base, "init", "-q", "--bare", "-b", "main", remote.as_posix())
    seeding = base / f"{name}-seed"
    seeding.mkdir()
    git(seeding, "init", "-q", "-b", "main")
    fill(seeding)
    git(seeding, "add", "-A")
    git(seeding, "commit", "-qm", "initial")
    git(seeding, "push", "-q", remote.as_posix(), "main")
    return remote


def plain(name: str) -> Callable[[Path], None]:
    return lambda root: (root / "README.md").write_text(f"{name}\n", encoding="utf-8")


@dataclass
class DataTree:
    """The remotes and the ``.cgs`` of a data tree, and the workspaces cloned from them."""

    base: Path
    cgs: Path
    remotes: dict[str, Path]

    @classmethod
    def make(
        cls, base: Path, *, with_input: bool = False, on_root: bool = False, data: bool = True,
        private_output: bool = False, fills: dict[str, Callable[[Path], None]] | None = None,
    ) -> DataTree:
        declared = DATA if data else ""
        names = ["root", "results", *(["forcing"] if with_input else [])]
        if on_root:
            names.remove("results")
        fills = fills or {}
        remotes = {name: seed(base, name, fills.get(name, plain(name))) for name in names}
        entries = [
            '{ repository = "github:owner/root", relative_path = ".", nested_config = "disabled"'
            f'{declared if on_root else ""} }}',
        ]
        if not on_root:
            flags = ", private = true, writable = true" if private_output else ""
            entries.append('{ repository = "github:owner/results", relative_path = "results", '
                           f'nested_config = "disabled"{flags}{declared} }}')
        if with_input:
            entries.append('{ repository = "github:owner/forcing", relative_path = "forcing", private = true, '
                           f'nested_config = "disabled"{declared} }}')
        cgs = base / "twin.cgs"
        cgs.write_text('project = { name = "twin", default_branch = "main" }\nrepos = [\n  '
                       + ",\n  ".join(entries) + ",\n]\n", encoding="utf-8")
        return cls(base, cgs, remotes)

    def client(self, monkeypatch, backend: Callable[[], object] | None = None) -> ComplexGitSyncClient:
        """A client whose clones come from the local remotes; *backend* replaces ``dvc`` when given."""
        monkeypatch.setattr(Installer, "_use_case_of", lambda self, cgshome: UseCase.STANDALONE)
        client = ComplexGitSyncClient()
        if backend is not None:
            client.orchestre.data_manager.register("dvc", backend)
        monkeypatch.setattr(client, "_build_remote_url", lambda entry: str(self.remotes[entry.project_name]))
        return client

    def install(
        self, monkeypatch, name: str = "one", backend: Callable[[], object] | None = None,
    ) -> tuple[ComplexGitSyncClient, Path]:
        """Bootstrap a workspace from the ``.cgs``, work inside it, with every repository on its own branch.

        The first workspace creates and publishes the branches; a later one finds them on the remotes.
        """
        client = self.client(monkeypatch, backend)
        client.bootstrap(self.cgs, "twin", cgs_path=self.base / name)
        root = self.base / name / "twin"
        monkeypatch.chdir(root)
        monkeypatch.setenv("CGSHOME", str(root))
        first = name == "one"
        if first:
            client.branch("main")
        client.checkout("main")
        if first:
            client.add()
            client.commit("ignore the nested repositories")  # the .gitignore the install wrote
            client.push()
        return client, root

    def remote_head(self, name: str, branch: str | None = None) -> str:
        """The tip of *name*'s branch on its remote: the root is on ``main``, any other on ``twin``."""
        return git(self.remotes[name], "rev-parse", branch or ("main" if name == "root" else "twin"))

    def remote_branches(self, name: str) -> dict[str, str]:
        """Each branch *name*'s remote holds, and its tip."""
        listed = git(self.remotes[name], "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads")
        return dict(line.split() for line in listed.splitlines())

    def remote_tags(self, name: str) -> list[str]:
        return git(self.remotes[name], "tag", "--list").split()


def states(root: Path) -> set[str]:
    """The State files a workspace holds."""
    return {path.name for path in (root / ".cgitsync").rglob("*.gts")}


def ledger(root: Path) -> dict[str, bytes]:
    """Every ledger file of a workspace, to prove a refused command added no entry."""
    return {str(path.relative_to(root)): path.read_bytes()
            for path in sorted(root.rglob("*")) if path.is_file()
            and (path.suffix == ".lgr" or "ledger" in path.relative_to(root).as_posix())}
