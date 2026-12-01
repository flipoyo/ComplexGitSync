"""address_guard — Refuse a commit or a push that would put a server address in a shared file in clear.

Ring: 2
Contract: reads the lines a ``commit`` stages, or the commits a ``push`` or a
    ``tag`` would send, add to a ``.cgs``, ``.gts``, ``pixi.toml`` or ``.dvc/config``, and
    reports one blocking diagnostic per repository where such a line holds a
    server address, or, in ``.dvc/config``, an ``ssh://`` remote whose host is
    not a bare alias. A message names the repository, file and line, never the
    address. A file under a git-crypt path is ciphertext once pushed and is
    left to ``EncryptionGuard``. Only added lines are judged: an address already
    on the remote pushed to blocks nothing. When Git cannot answer, it refuses.
    Writes nothing and has no bypass.
Imports: errors, git_crypt, git_repo, git_tree, network_address, orchestre, preflight

DvcBackend S3: the server is named by an SSH alias, and SSH alone reads its address.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from ...errors import GitSyncError
from ...git_repo.git_crypt import GitCrypt
from ...git_repo.git_repo import RepoScope
from ...git_repo.network_address import NetworkAddress
from ..git_tree import WorkingGitTree, iter_tree_leaf_first
from .preflight import Preflight, PreflightDiagnostic, PreflightSeverity

if TYPE_CHECKING:
    from ...orchestre import GitRunner

#: ``(path, line number, added text)`` mapped by ``(path, line number)``.
_Added = dict[tuple[str, int], str]
#: What ``push`` decided per ``repo_id``: ``(checked-out branch, branch to push)``.
_Refs = Mapping[str, tuple[str | None, str | None]]


class AddressGuard:
    """The address check, on the index (``commit``) and on the commits a push would send (``push``)."""

    #: The files whose added lines are read (DataServerAddress SD3).
    FILES = (":(glob)**/*.cgs", ":(glob)**/*.gts", ":(glob)**/pixi.toml", ":(glob)**/.dvc/config")
    #: Lines named in a message before it says "and N more".
    SHOWN = 5
    _DIFF = ("--no-color", "--no-ext-diff", "--no-textconv", "--text", "--unified=0", "--find-renames",
             "--inter-hunk-context=0", "--src-prefix=a/", "--dst-prefix=b/")
    _HUNK = re.compile(r"^@@ -\S+ \+(\d+)")

    @staticmethod
    def assert_no_address(
        tree: WorkingGitTree, git_runner: GitRunner, *, operation_name: str, scope: RepoScope = RepoScope.ALL,
        refs: _Refs | None = None,
    ) -> None:
        """Raise when a server address would leave in clear; nothing moves when one repository is refused.

        ``commit`` is checked after staging, on the index; ``push`` on the
        commits it would send, which covers a commit made outside cgitsync;
        ``freeze_release``, which commits and pushes, on both. *refs* is what
        ``push`` decided to send, ``(checked-out branch, branch to push)`` by
        ``repo_id``: it need not be what is checked out. Without it, ``HEAD``
        is what leaves, as in ``freeze_release`` and ``tag``, whose pushed tag
        carries every commit under it.
        """
        blocking: list[PreflightDiagnostic] = []
        if operation_name in ("commit", "freeze_release"):
            blocking += AddressGuard.diagnostics(tree, git_runner, scope=scope, staged=True)
        if operation_name in ("push", "tag", "freeze_release"):
            blocking += AddressGuard.diagnostics(tree, git_runner, scope=scope, staged=False, refs=refs)
        if blocking:
            raise GitSyncError(Preflight._format_preflight_error(operation_name, blocking, []))

    @staticmethod
    def diagnostics(
        tree: WorkingGitTree, git_runner: GitRunner, *, scope: RepoScope, staged: bool,
        refs: _Refs | None = None,
    ) -> list[PreflightDiagnostic]:
        """One blocking diagnostic per repository whose added lines hold a server address."""
        found: list[PreflightDiagnostic] = []
        for repo in iter_tree_leaf_first(tree, scope):
            branch = refs[repo.repo_id][1] if refs else None
            added = (AddressGuard._staged(git_runner, repo.absolute_path) if staged
                     else AddressGuard._pushed(git_runner, repo.absolute_path, repo.remote_name or "origin", branch))
            problems = AddressGuard._problems(git_runner, repo.absolute_path, added)
            if problems:
                found.append(PreflightDiagnostic(
                    PreflightSeverity.BLOCKING_ERROR, repo.name, AddressGuard._message(problems, staged)))
        return found

    @staticmethod
    def _problems(git_runner: GitRunner, repo_path, added: _Added) -> list[str]:
        """``path:line (what)`` for each offending added line, git-crypt paths left out."""
        offending: dict[tuple[str, int], str] = {}
        for (path, number), text in added.items():
            kind = NetworkAddress.problem(text)
            if kind is None and (path == ".dvc/config" or path.endswith("/.dvc/config")):
                kind = NetworkAddress.ssh_remote_problem(text)
            if kind is not None:
                offending[(path, number)] = kind
        if not offending:
            return []
        encrypted = set(GitCrypt(git_runner).attributed(repo_path, sorted({path for path, _ in offending})))
        return [f"{path}:{number} ({kind})" for (path, number), kind in sorted(offending.items())
                if path not in encrypted]

    @staticmethod
    def _staged(git_runner: GitRunner, repo_path) -> _Added:
        """What the index adds over ``HEAD``; during a merge, over both sides, so a merged line is not new."""
        added = AddressGuard._diff(git_runner, repo_path, "--cached")
        if added and git_runner._query("rev-parse", "--verify", "--quiet", "MERGE_HEAD", cwd=repo_path).returncode == 0:
            added = AddressGuard._common(added, AddressGuard._diff(git_runner, repo_path, "--cached", "MERGE_HEAD"))
        return added

    @staticmethod
    def _sent(git_runner: GitRunner, repo_path, branch: str | None) -> str | None:
        """The revision ``git push <remote> <branch>`` sends, ``HEAD`` when none is named; ``None`` when nothing is."""
        for ref in ([f"refs/heads/{branch}", branch] if branch else ["HEAD"]):
            if git_runner._query("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", cwd=repo_path).returncode == 0:
                return ref
        return None

    @staticmethod
    def _pushed(git_runner: GitRunner, repo_path, remote: str, branch: str | None) -> _Added:
        """What every commit a push would send adds; every commit, since a later removal still sends the line."""
        sent = AddressGuard._sent(git_runner, repo_path, branch)
        if sent is None:
            return {}  # no such commit: nothing to send
        # What the remote pushed to lacks, on any of its branches. What only another remote holds is still new
        # to this one: a private mirror must not clear a line for a public repository.
        bounds = [sent, "--not", f"--remotes={remote}"]
        listed = git_runner._query("rev-list", "--parents", *bounds, cwd=repo_path)
        if listed.returncode != 0:
            raise AddressGuard._unreadable(repo_path)
        added: _Added = {}
        for line in listed.stdout.splitlines():
            commit, *parents = line.split()
            if not parents:
                added.update(AddressGuard._diff(git_runner, repo_path, "--root", commit, command="diff-tree"))
                continue
            # A merge adds only what none of its parents had: the other lines came from a side already judged.
            news = [AddressGuard._diff(git_runner, repo_path, parent, commit) for parent in parents]
            first = news[0]
            for other in news[1:]:
                first = AddressGuard._common(first, other)
            added.update(first)
        return added

    @staticmethod
    def _unreadable(repo_path) -> GitSyncError:
        """A check that could not read the changes refuses them: it must never pass by failing."""
        return GitSyncError(
            f"could not read the changes of '{repo_path}' to check them for server addresses, so nothing was "
            "committed or pushed. Run 'git fsck' in that repository.")

    @staticmethod
    def _common(left: _Added, right: _Added) -> _Added:
        return {key: text for key, text in left.items() if key in right}

    @staticmethod
    def _diff(git_runner: GitRunner, repo_path, *revisions: str, command: str = "diff") -> _Added:
        extra = ("--patch", "--no-commit-id", "-r") if command == "diff-tree" else ()
        answer = git_runner._query(
            "-c", "core.quotepath=false", command, *AddressGuard._DIFF, *extra, *revisions, "--",
            *AddressGuard.FILES, cwd=repo_path)
        if answer.returncode != 0:
            raise AddressGuard._unreadable(repo_path)
        return AddressGuard._added_lines(answer.stdout.split("\n"))

    @staticmethod
    def _added_lines(lines: Sequence[str]) -> _Added:
        """The added lines of a ``--unified=0`` patch, keyed by new path and line number."""
        added: _Added = {}
        path: str | None = None
        number: int | None = None
        for line in lines:
            if line.startswith("diff --git "):
                path, number = None, None
            elif number is None and line.startswith("+++ "):
                named = line[4:].rstrip("\t").strip('"')
                path = named[2:] if named.startswith("b/") else None
            elif match := AddressGuard._HUNK.match(line):
                number = int(match.group(1))
            elif number is not None and path is not None and line.startswith("+"):
                added[(path, number)] = line[1:]
                number += 1
        return added

    @staticmethod
    def _message(problems: list[str], staged: bool) -> str:
        shown = ", ".join(problems[: AddressGuard.SHOWN])
        if len(problems) > AddressGuard.SHOWN:
            shown += f" and {len(problems) - AddressGuard.SHOWN} more"
        where = "would be committed" if staged else "are in the commits to push"
        way_out = (
            "unstage or edit them" if staged else "edit the file and remake the commits that added them"
        )
        return (
            f"{len(problems)} line(s) with a server address in clear {where}: {shown}. Name the server by an SSH "
            f"alias, and keep its address in your SSH configuration (a git-crypt file may hold it); {way_out}."
        )


__all__ = ["AddressGuard"]
