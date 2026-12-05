"""git_runner — Git subprocess execution boundary.

Ring: 2 (one of the two `import subprocess` modules; `data_runner.py`, for the data tools, is the other)
Contract: given a repository path and a well-formed set of arguments, run
    exactly the corresponding `git` subprocess and either return its parsed
    stdout or raise ``GitRunner.error`` with the command and captured stderr/stdout
    — never mutates state beyond the git repository being operated on, and
    performs no validation of Git semantics beyond what the git binary itself
    enforces.
Imports: git_repo, injected
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol, runtime_checkable
from urllib.parse import urlsplit

from .git_repo import SyncState
from .injected import GitRepoError, Scratch, scratch_directory
from .remote_tags import RemoteTags

# Git output is bytes, not text. Most of it is UTF-8, but some of it is
# whatever was in the files: ``git merge-tree``'s legacy form prints a diff of
# the conflicting content itself, so a tracked PDF (docs/ keeps its built PDFs
# tracked) puts raw Flate-compressed bytes on stdout. Paths are bytes too, and
# need not be UTF-8 either. Decoding that strictly — which is what
# ``subprocess(text=True)`` does — raises UnicodeDecodeError *before* the
# caller can look at the exit code, turning "are these branches mergeable?"
# into a traceback (.agent/.local/.dev/DevTickets/archive/20260910_MergeOutputDecoding_
# DevPlanTicket.md). Replacement decoding keeps every byte sequence readable
# enough for the things this module actually looks for, all of which are
# ASCII: exit codes, object ids, ref names, porcelain status codes, and
# conflict markers. Replacement can never swallow an ASCII byte — a UTF-8
# continuation byte is 0x80-0xBF, so a "<" or a digit always survives intact.
_GIT_OUTPUT_ENCODING = "utf-8"
_GIT_OUTPUT_ERRORS = "replace"

#: What ``git merge-tree``'s legacy form writes into the diff of a file it
#: could not merge. Bytes, because the surrounding content is arbitrary.
_MERGE_CONFLICT_MARKER = b"<<<<<<<"

#: What the legacy form writes to stderr for a binary file it could not
#: merge. A binary conflict prints no marker, so this is the only sign of it.
_BINARY_CONFLICT_WARNING = b"Cannot merge binary files"


#: The fetch refspec a repository needs in order to map every branch of its
#: remote into ``refs/remotes/<remote>/``. ``git clone --single-branch`` writes
#: a branch-specific one instead and leaves it there forever, so a branch made
#: afterwards can never resolve ``@{upstream}`` even straight after a
#: successful ``push -u`` — see
#: ``.agent/.local/.dev/DevTickets/archive/20260911_UpstreamBranchDisplay_DevPlanTicket.md``.
_WIDE_FETCH_REFSPEC = "+refs/heads/*:refs/remotes/{remote}/*"

#: What ``--single-branch`` writes in its place: one branch, mapped by name.
_NARROW_FETCH_REFSPEC = re.compile(r"^\+?refs/heads/(?P<branch>[^*:]+):refs/remotes/(?P<remote>[^*:]+)/(?P=branch)$")


def _is_clone_written_refspec(value: str, remote: str) -> bool:
    """True if *value* is the branch-specific refspec ``--single-branch`` wrote.

    Narrow in both senses: it must map a single named branch, and it must map
    it into *remote*'s own tracking namespace. A refspec pointing anywhere
    else was written by hand and is not this function's business.
    """
    matched = _NARROW_FETCH_REFSPEC.match(value)
    return matched is not None and matched.group("remote") == remote


def _decode_git_output(raw: bytes | str) -> str:
    """Decode one stream of git output under this module's decoding policy.

    Accepts ``str`` unchanged so that a test double or embedder standing in
    for ``subprocess.run`` may hand back already-decoded output without
    having to know which mode this module runs the real one in.
    """
    if isinstance(raw, str):
        return raw
    return raw.decode(_GIT_OUTPUT_ENCODING, errors=_GIT_OUTPUT_ERRORS)


#: Every locale category except ``LC_MESSAGES``. An inherited ``LC_ALL``
#: overrides all of them at once, so :func:`_english_message_locale` must write
#: its value into each of these before dropping it.
_PRESERVED_LOCALE_CATEGORIES = ("LC_CTYPE", "LC_COLLATE", "LC_NUMERIC", "LC_TIME", "LC_MONETARY")


def _english_message_locale(env: dict[str, str]) -> None:
    """Pin *env* so git writes its own messages in English. Mutates in place.

    Git translates its messages and this module reads them: no exit code says
    whether a fetch failed for want of credentials, so ``orchestre/`` matches
    English fragments of git's prose to decide whether to offer the
    ``--force-protocol`` recovery. On a French machine nothing matched, so the
    hint never fired for anyone whose shell was not English (see
    ``.agent/.local/.dev/DevTickets/archive/20260911_GitLocaleIndependence_DevPlanTicket.md``). The
    deliberate trade-off: a French user's git errors, quoted inside
    ``GitSyncError``, now read in English — the alternative was a French
    sentence inside an English one *and* a hint nobody ever saw.

    **Do not "simplify" this to ``LC_ALL=C.UTF-8``.** Measured on a
    ``LANG=fr_FR.UTF-8 LANGUAGE=fr_FR`` machine, one failing command: inherited
    gives French; ``LC_ALL=C.UTF-8`` **French too**; ``LC_ALL=C`` and
    ``LC_MESSAGES=C`` English; ``LC_MESSAGES=C`` with ``LC_ALL=fr_FR.UTF-8``
    inherited **French again**. ``C.UTF-8`` fails because gettext consults
    ``$LANGUAGE`` for any locale but ``C``/``POSIX`` — so it works for whoever
    writes it and breaks wherever ``LANGUAGE`` is set. That last row is why
    this is not a one-liner: ``LC_ALL`` outranks ``LC_MESSAGES``, so an
    inherited one defeats the pin. Dropping it after copying its value into
    every other category changes only the prose — verified: ``LC_CTYPE`` still
    reports ``fr_FR.UTF-8`` in the child. ``os.environ`` is never written.
    """
    override = env.pop("LC_ALL", None)
    if override is not None:
        # LC_ALL outranked any explicit per-category value, so restoring the
        # effective locale means overwriting them, not filling in the blanks.
        for category in _PRESERVED_LOCALE_CATEGORIES:
            env[category] = override
    # Redundant once LC_MESSAGES is C, but it removes the one variable whose
    # precedence rules are least obvious to whoever reads this next.
    env.pop("LANGUAGE", None)
    env["LC_MESSAGES"] = "C"


def _non_interactive_git_env() -> dict[str, str]:
    """Environment for a git subprocess that must never block on a prompt.

    ComplexGitSync stores no credentials and has no private-repository
    authentication story (see ``submodules``/``discover``'s own
    docs) — every git operation is meant to succeed on ambient
    credentials already cached by the environment, or fail. Without this,
    a missing/expired credential makes ``git`` silently wait on a
    terminal or GUI prompt that never arrives, hanging the whole CLI with
    no visible error until the user notices and interrupts it.
    ``GIT_TERMINAL_PROMPT=0`` disables the terminal prompt; ``GIT_ASKPASS``
    pointed at ``echo`` makes any GUI/helper askpass return an empty
    credential immediately instead of popping up a window. Either way,
    git fails fast with a normal, catchable error instead of hanging.

    Also pins the message locale; :func:`_english_message_locale` says why.
    """
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "echo"}
    _english_message_locale(env)
    return env


@dataclass
class MergeCheckResult:
    """Would this merge conflict, and in which files? Paths are repo-relative."""

    is_clean: bool
    conflicting_paths: list[Path]


def _extract_paths_from_modern_merge_tree(output: str) -> list[Path]:
    # Git prints three blocks, split by a blank line: the merged tree's id,
    # one conflicting path per line, then notes. The notes also name files
    # that merged fine ("Auto-merging clean.txt"), so stop at the blank line.
    lines = output.split("\n")[1:]
    paths: list[Path] = []
    for line in lines:
        if not line.strip():
            break
        paths.append(Path(line))
    return paths


def _extract_paths_from_legacy_merge_tree(stdout: bytes, stderr: bytes) -> list[Path]:
    # Old git prints a block for every file both branches changed, whether or
    # not it conflicts: a header, the base/our/their lines naming the file,
    # then its diff. Only a block whose diff holds a conflict marker is a real
    # conflict, so track which file each block is about and keep it only once
    # a marker shows up. Binary files get no marker; git names those on stderr.
    conflicting: set[str] = set()
    current: str | None = None

    for line in stdout.split(b"\n"):
        if line[:1] in (b" ", b"\t"):
            parts = _decode_git_output(line).split()
            if len(parts) >= 4 and parts[0] in ("base", "our", "their") and len(parts[2]) == 40:
                current = " ".join(parts[3:])
                continue
        if current and _MERGE_CONFLICT_MARKER in line:
            conflicting.add(current)

    for line in _decode_git_output(stderr).split("\n"):
        marker = _BINARY_CONFLICT_WARNING.decode()
        if marker in line:
            named = line.split(marker, 1)[1].lstrip(": ")
            # git appends " (.our vs. .their)"; a path may itself contain " (".
            cut = named.rfind(" (")
            conflicting.add(named[:cut] if cut > 0 else named)

    return [Path(p) for p in sorted(conflicting)]

# ============================================================
#  GitRunnerProtocol — the boundary other rings type against
# ============================================================


@dataclass(frozen=True, slots=True)
class ToolRun:
    """What a non-Git command-line tool answered.

    ``ran`` is ``False`` when the tool is not installed at all, which is an
    ordinary answer rather than a failure: a caller decides whether to print
    the command for the user to run, or to give up. When it did run,
    ``returncode``, ``stdout`` and ``stderr`` are exactly what it produced.
    """

    ran: bool
    returncode: int = -1
    stdout: str = ""
    stderr: str = ""

    @property
    def ok(self) -> bool:
        return self.ran and self.returncode == 0

    @property
    def message(self) -> str:
        """Whatever the tool said, wherever it said it."""
        return self.stderr.strip() or self.stdout.strip()


@runtime_checkable
class GitRunnerProtocol(Protocol):
    """Structural contract for anything that can stand in for :class:`GitRunner`.

    Lists every public method `GitRunner` exposes, with its exact signature,
    so callers elsewhere in the codebase (``orchestre/``'s `Orchestre` /
    `ComplexGitSyncClient`, `operations/`, `git_tree.py`, `master.py`) can
    eventually type against this Protocol instead of the concrete class, and
    so tests can hand a hand-written fake instead of a `GitRunner` instance
    or a `unittest.mock.Mock`.

    Marked ``@runtime_checkable`` so ``isinstance(obj, GitRunnerProtocol)``
    works as a cheap sanity check (e.g. in tests asserting a fake satisfies
    the contract). `runtime_checkable` only verifies that the named methods
    *exist* on the object — it does not check signatures or return types, so
    this is a smoke check, not a substitute for the static type checker
    actually verifying call sites against the Protocol.
    """

    def remote_branch_exists(self, remote_url: str, branch: str) -> bool: ...

    def remote_branch_sha(self, remote_url: str, branch: str) -> str | None: ...

    def remote_ref_commit(self, repo_path: Path | str, remote: str, ref: str) -> str | None: ...

    def remote_ref_contains(self, repo_path: Path | str, remote: str, ref: str, sha: str) -> bool | None: ...

    def remote_tag_exists(self, remote_url: str, tag: str) -> bool: ...

    def remote_get_url(self, repo_path: Path | str, remote_name: str = "origin") -> str | None: ...

    def configure_remote(self, repo_path: Path | str, remote_name: str, remote_url: str) -> None: ...

    def remove_remote(self, repo_path: Path | str, remote_name: str) -> None: ...

    def clone(self, remote_url: str, destination: Path | str, *, branch: str) -> None: ...

    def remote_reachable(self, remote_url: str) -> bool: ...

    def remote_refs(self, remote_url: str) -> tuple[dict[str, str] | None, str]: ...

    def remote_head_branch(self, remote_url: str) -> str | None: ...

    def remote_holds_commit(self, remote_url: str, sha: str) -> bool: ...

    def is_repository_root(self, path: Path | str) -> bool: ...

    def checkout_commit(
        self, repo_path: Path | str, sha: str, *, branch: str | None = None
    ) -> None: ...

    def init_repository(self, repo_path: Path | str, *, branch: str) -> None: ...

    def run_tool(self, executable: str, *args: str) -> ToolRun: ...

    def ensure_fetch_refspec(self, repo_path: Path | str, *, remote: str = "origin") -> bool: ...

    def rev_parse_head(self, repo_path: Path | str) -> str: ...

    def head_commit_sha_or_none(self, repo_path: Path | str) -> str | None: ...

    def tip_commit(self, repo_path: Path | str) -> tuple[str, str, str] | None: ...

    def configured_email(self, repo_path: Path | str) -> str | None: ...

    def commit_authored_at(self, repo_path: Path | str, sha: str) -> str: ...

    def current_branch(self, repo_path: Path | str) -> str | None: ...

    def local_branch_exists(self, repo_path: Path | str, branch: str) -> bool: ...

    def local_branches(self, repo_path: Path | str) -> list[str]: ...

    def remote_tracking_branches(self, repo_path: Path | str, remote: str = "origin") -> list[str]: ...

    def branch_known(
        self, repo_path: Path | str, branch: str, *, remote: str = "origin"
    ) -> bool: ...

    def remote_tracking_branch_exists(
        self, repo_path: Path | str, branch: str, *, remote: str = "origin"
    ) -> bool: ...

    def create_branch(
        self, repo_path: Path | str, branch: str, *, start_point: str | None = None, track: bool = True
    ) -> None: ...

    def checkout(self, repo_path: Path | str, branch: str) -> None: ...

    def create_orphan_branch(self, repo_path: Path | str, branch: str) -> None: ...

    def rename_branch(self, repo_path: Path | str, old_name: str, new_name: str) -> None: ...

    def push_ref_as(
        self,
        repo_path: Path | str,
        local_ref: str,
        remote_ref: str,
        *,
        remote: str = "origin",
    ) -> None: ...

    def delete_remote_branch(
        self, repo_path: Path | str, branch: str, *, remote: str = "origin"
    ) -> None: ...

    def remove_tracked_path(self, repo_path: Path | str, relative_path: str) -> None: ...

    def has_uncommitted_changes(self, repo_path: Path | str) -> bool: ...

    def status_porcelain(self, repo_path: Path | str) -> list[str]: ...

    def tracked_gitlink_paths(self, repo_path: Path | str) -> set[Path]: ...

    def tracked_files(self, repo_path: Path | str) -> list[Path]: ...

    def has_staged_changes(self, repo_path: Path | str) -> bool: ...

    def stage_all(self, repo_path: Path | str) -> None: ...

    def stage_path(self, repo_path: Path | str, relative_path: str) -> None: ...

    def commit(
        self,
        repo_path: Path | str,
        message: str,
        *,
        user_name: str | None = None,
        user_email: str | None = None,
        allow_empty: bool = False,
        sign: bool = False,
    ) -> None: ...

    def push(
        self,
        repo_path: Path | str,
        *,
        remote: str = "origin",
        ref_name: str | None = None,
        set_upstream: bool = False,
    ) -> None: ...

    def pull(
        self,
        repo_path: Path | str,
        *,
        remote: str = "origin",
        ref_name: str | None = None,
    ) -> None: ...

    def force_pull(
        self,
        repo_path: Path | str,
        *,
        remote: str = "origin",
        ref_name: str | None = None,
    ) -> bool: ...

    def merge(
        self,
        repo_path: Path | str,
        ref_name: str,
        *,
        ff_only: bool = False,
        no_ff: bool = False,
        message: str | None = None,
        allow_unrelated: bool = False,
        user_name: str | None = None,
        user_email: str | None = None,
        strategy_option: Literal["ours", "theirs"] | None = None,
    ) -> None: ...

    def can_merge_cleanly(
        self, repo_path: Path | str, ref_name: str, *, into: str | None = None, strategy_option: Literal["ours", "theirs"] | None = None
    ) -> MergeCheckResult: ...

    def is_ancestor(self, repo_path: Path | str, ancestor: str, descendant: str) -> bool: ...

    def merge_base(self, repo_path: Path | str, ref_a: str, ref_b: str) -> str | None: ...

    def added_paths(
        self, repo_path: Path | str, ref_a: str, ref_b: str, *, subdir: str | None = None
    ) -> list[str]: ...

    def show_file(self, repo_path: Path | str, ref: str, path: str) -> str | None: ...

    def ref_sha(self, repo_path: Path | str, ref: str) -> str | None: ...

    def commit_signature(self, repo_path: Path | str, sha: str) -> str: ...

    def branch_refs(self, repo_path: Path | str) -> dict[str, str]: ...

    def exclusive_commits(
        self, repo_path: Path | str, tip: str, exclude: list[str] | tuple[str, ...]
    ) -> list[str]: ...

    def unnamed_head_commits(self, repo_path: Path | str) -> list[str]: ...

    def tree_blobs(self, repo_path: Path | str, ref: str, prefix: str) -> dict[str, str]: ...

    def create_root_commit(self, repo_path: Path | str, message: str) -> str: ...

    def commit_keeping_tree(self, repo_path: Path | str, base: str, other: str, message: str, *, user_name: str | None = None, user_email: str | None = None) -> str: ...

    def commit_taking_tree(self, repo_path: Path | str, base: str, other: str, message: str, *, user_name: str | None = None, user_email: str | None = None) -> str: ...

    def update_branch(
        self, repo_path: Path | str, branch: str, new_sha: str, old_sha: str | None
    ) -> None: ...

    def delete_local_branch(self, repo_path: Path | str, branch: str, expected_sha: str) -> None: ...

    def preserved_tips(self, repo_path: Path | str, ref: str) -> list[tuple[str, str]]: ...

    def merge_abort(self, repo_path: Path | str) -> None: ...

    def configured_merge_tool(self, repo_path: Path | str) -> str | None: ...

    def mergetool(
        self,
        repo_path: Path | str,
        *,
        tool: str | None = None,
        tool_command: str | None = None,
    ) -> None: ...

    def fetch(
        self,
        repo_path: Path | str,
        *,
        remote: str = "origin",
        ref_name: str | None = None,
        prune: bool = False,
    ) -> None: ...

    def fetch_branch_if_remote_has_it(
        self,
        repo_path: Path | str,
        remote_url: str,
        branch: str,
        *,
        remote: str = "origin",
    ) -> bool: ...

    def clean_untracked(self, repo_path: Path | str) -> None: ...

    def reset_hard(self, repo_path: Path | str) -> None: ...

    def rm_cached(self, repo_path: Path | str, path: str) -> None: ...

    def remove(self, repo_path: Path | str, path: str) -> None: ...

    def create_tag(self, repo_path: Path | str, tag_name: str) -> None: ...

    def create_annotated_tag(self, repo_path: Path | str, tag_name: str, message: str) -> None: ...

    def fetch_tags(self, repo_path: Path | str, pattern: str, *, remote: str = "origin") -> None: ...

    def tag_records(self, repo_path: Path | str, pattern: str) -> list[tuple[str, str, str, str, str]]: ...

    def remote_exists(self, repo_path: Path | str, remote: str = "origin") -> bool: ...

    def tag_exists(self, repo_path: Path | str, tag_name: str) -> bool: ...

    def has_unresolved_merge(self, repo_path: Path | str) -> bool: ...

    def branch_tracking_state(self, repo_path: Path | str) -> SyncState | None: ...

    def upstream_ref(self, repo_path: Path | str) -> str | None: ...

    def branch_tracking_counts(self, repo_path: Path | str) -> tuple[int, int] | None: ...

    def local_only_commit_count(self, repo_path: Path | str, ref: str = "HEAD") -> int: ...

    def commits_force_pull_would_drop(self, repo_path: Path | str, ref_name: str) -> int: ...

    def has_upstream(self, repo_path: Path | str) -> bool: ...

    def upstream_configured(self, repo_path: Path | str) -> bool: ...


# ============================================================
#  GitRunner — the concrete Ring-2 implementation
# ============================================================


@dataclass(slots=True)
class GitRunner:
    """Git subprocess wrapper — executes git commands for clone/checkout/push actions."""

    # ``error`` and ``scratch`` are the two arguments ``injected.py`` explains.
    executable: str = "git"
    error: type[Exception] = GitRepoError
    scratch: Scratch = scratch_directory

    def remote_branch_exists(self, remote_url: str, branch: str) -> bool:
        return self._remote_ref_exists(remote_url, "--heads", branch)

    def remote_tag_exists(self, remote_url: str, tag: str) -> bool:
        return self._remote_ref_exists(remote_url, "--tags", tag)

    def remote_branch_sha(self, remote_url: str, branch: str) -> str | None:
        """The commit *remote_url* holds *branch* at right now, or ``None`` when it has none."""
        for line in self._run("ls-remote", "--heads", remote_url, f"refs/heads/{branch}").stdout.splitlines():
            sha, _, ref = line.partition("\t")
            if ref == f"refs/heads/{branch}":
                return sha
        return None

    def remote_ref_commit(self, repo_path: Path | str, remote: str, ref: str) -> str | None:
        """The commit *remote* holds *ref* at right now, asked from *repo_path*.

        Three answers, kept apart on purpose: a commit id; ``""`` when the
        remote answered and holds no such ref; ``None`` when it could not be
        asked at all. A question, never an error — ``ls-remote`` downloads
        nothing, and it runs in the repository so the remote is reached the
        way the push reached it.
        """
        completed = self._query("ls-remote", remote, ref, cwd=repo_path)
        if completed.returncode != 0:
            return None
        for line in completed.stdout.splitlines():
            sha, _, name = line.partition("\t")
            if name == ref:
                return sha
        return ""

    def remote_ref_contains(self, repo_path: Path | str, remote: str, ref: str, sha: str) -> bool | None:
        """Whether *remote*'s *ref* is *sha* or has moved on from it fast-forward.

        ``None`` when the remote cannot be asked. When the remote's tip is not
        in *repo_path* yet it is fetched into ``FETCH_HEAD`` alone, so no
        branch or remote-tracking ref of the caller's moves.
        """
        tip = self.remote_ref_commit(repo_path, remote, ref)
        if tip is None:
            return None
        if tip == "":
            return False
        if tip == sha:
            return True
        if self._query("cat-file", "-e", f"{tip}^{{commit}}", cwd=repo_path).returncode != 0 and (
            self._query("fetch", "-q", remote, ref, cwd=repo_path).returncode != 0
        ):
            return None
        return self._query("merge-base", "--is-ancestor", sha, tip, cwd=repo_path).returncode == 0

    def _remote_ref_exists(self, remote_url: str, ref_selector: str, ref_name: str) -> bool:
        completed = self._run("ls-remote", ref_selector, remote_url, ref_name)
        return bool(completed.stdout.strip())

    def remote_get_url(self, repo_path: Path | str, remote_name: str = "origin") -> str | None:
        """Return the URL configured for *remote_name*, or ``None`` when unset.

        Used by :meth:`ComplexGitSyncClient.discover_repos` to recover a
        checked-out repository's upstream address. A repository with no such
        remote is a normal, reportable condition — not an error — so the
        missing case is returned as ``None`` rather than raised.
        """
        try:
            url = self._run("remote", "get-url", remote_name, cwd=repo_path).stdout.strip()
        except self.error:
            return None
        return url or None

    def configure_remote(self, repo_path: Path | str, remote_name: str, remote_url: str) -> None:
        """Add or update *remote_name* in *repo_path*."""
        try:
            existing = self._run("remote", "get-url", remote_name, cwd=repo_path).stdout.strip()
        except self.error:
            self._run("remote", "add", remote_name, remote_url, cwd=repo_path)
            return
        if existing != remote_url:
            self._run("remote", "set-url", remote_name, remote_url, cwd=repo_path)

    def remove_remote(self, repo_path: Path | str, remote_name: str) -> None:
        """Remove *remote_name* and its remote-tracking refs from *repo_path*; no commit is touched."""
        self._run("remote", "remove", remote_name, cwd=repo_path)

    def clone(self, remote_url: str, destination: Path | str, *, branch: str) -> None:
        destination_path = Path(destination)
        if destination_path.exists():
            if not destination_path.is_dir() or any(destination_path.iterdir()):
                raise self.error(f"Clone destination already exists and is not empty: {destination_path}")
        destination_path.parent.mkdir(parents=True, exist_ok=True)
        args: list[str] = []
        if self._uses_file_transport(remote_url):
            args.extend(["-c", "protocol.file.allow=always"])
        args.extend(
            ["clone", "--branch", branch, "--single-branch", remote_url, str(destination_path)]
        )
        self._run(*args)
        # --single-branch limits the download *and* narrows the stored fetch
        # refspec. Keep the cheap download; widen what the clone remembers.
        self.ensure_fetch_refspec(destination_path)

    def ensure_fetch_refspec(self, repo_path: Path | str, *, remote: str = "origin") -> bool:
        """Make *remote*'s fetch refspec map every branch. Idempotent.

        Returns ``True`` when it changed the configuration, ``False`` when the
        repository already mapped every branch — so a caller may repair a
        workspace on every invocation without writing anything after the
        first.

        Why this exists: ``git clone --single-branch`` writes
        ``+refs/heads/B:refs/remotes/origin/B`` into ``remote.origin.fetch``
        and leaves it there. ``git push -u origin X`` then does half its job —
        it writes ``branch.X.remote`` and ``branch.X.merge``, but it can only
        create ``refs/remotes/origin/X`` if the fetch refspec maps that
        branch. ``@{upstream}`` needs the *remote-tracking ref*, not the
        config, so it fails on every branch made after the clone. Widening the
        refspec is enough on its own: no extra fetch is needed, because
        ``push -u`` writes the tracking ref itself once the mapping exists.

        A repository whose refspec was configured by hand keeps what it has —
        the wide one is *added* rather than substituted. Only the
        branch-specific form that ``--single-branch`` writes is replaced,
        since it is exactly the thing being repaired and is redundant once the
        wildcard covers it.
        """
        wanted = _WIDE_FETCH_REFSPEC.format(remote=remote)
        configured = [
            line.strip()
            for line in self._query(
                "config", "--get-all", f"remote.{remote}.fetch", cwd=repo_path
            ).stdout.splitlines()
            if line.strip()
        ]
        if wanted in configured:
            return False
        clone_written = configured and all(
            _is_clone_written_refspec(value, remote) for value in configured
        )
        flag = "--replace-all" if clone_written else "--add"
        self._run("config", flag, f"remote.{remote}.fetch", wanted, cwd=repo_path)
        return True

    def rev_parse_head(self, repo_path: Path | str) -> str:
        return self._run("rev-parse", "HEAD", cwd=repo_path).stdout.strip()

    def tip_commit(self, repo_path: Path | str) -> tuple[str, str, str] | None:
        """``(sha, author email, message)`` of ``HEAD``, or ``None`` on an unborn branch.

        Read-only. The message is exactly what Git stored, so a caller can
        judge it as it is and never as a shell would have rewritten it.
        """
        completed = self._query("log", "-1", "--format=%H%x00%ae%x00%B", cwd=repo_path)
        if completed.returncode != 0 or not completed.stdout.strip():
            return None
        sha, email, message = completed.stdout.split("\x00", 2)
        return sha.strip(), email.strip(), message.rstrip("\n")

    def configured_email(self, repo_path: Path | str) -> str | None:
        """The ``user.email`` Git would commit with in *repo_path*, or ``None`` when none is set."""
        completed = self._query("config", "user.email", cwd=repo_path)
        return completed.stdout.strip() or None if completed.returncode == 0 else None

    def head_commit_sha_or_none(self, repo_path: Path | str) -> str | None:
        """:meth:`rev_parse_head`, degrading to ``None`` for an unborn
        branch instead of raising.

        A question (:meth:`_query`, never raises for "no commit"), not an
        operation: `_refresh_repo_after_checkout` calls this for *every*
        repository a tree-wide checkout visits, including one freshly
        discovered with no commit of its own yet (a just-adopted
        self-history mount, most concretely) — a state `commit_sha: str |
        None` (`git_repo.py`) already models, so answering `None` here is
        not a new relaxation, only this method actually using it. Every
        other caller of `rev_parse_head` runs after an operation that
        guarantees a commit exists (a `commit`, a `checkout` of a branch
        already known to have one); those keep raising on purpose, since
        an unresolved HEAD there is a real bug, not a normal shape.
        """
        completed = self._query("rev-parse", "HEAD", cwd=repo_path)
        return completed.stdout.strip() if completed.returncode == 0 else None

    def commit_authored_at(self, repo_path: Path | str, sha: str) -> str:
        """When a commit was authored, as the memory records it.

        A question, not an operation: a commit that cannot be read — one
        rewritten away between the write and the recording — answers with an
        empty string rather than raising, because a missing date is not a
        reason to lose the message it belongs to.
        """
        completed = self._query("show", "-s", "--format=%aI", sha, cwd=repo_path)
        return completed.stdout.strip() if completed.returncode == 0 else ""

    def current_branch(self, repo_path: Path | str) -> str | None:
        """The branch HEAD points at, or ``None`` for a detached HEAD.

        A question (:meth:`_query`, never raises), not an operation — an
        **unborn** branch (freshly `init_repository`-d, no commit yet, the
        shape a just-adopted self-history mount has before its first
        `self-history add`) still has a real name here, because
        `symbolic-ref` reads which ref HEAD points *at*, not whether that
        ref resolves to a commit. `git rev-parse --abbrev-ref HEAD` answers
        a related but different question — what commit-ish does HEAD name
        — and raises outright on an unborn branch instead of degrading,
        which crashed both `memory push`/`memory reboot` (AgentReport WP2)
        and `pull`'s post-discovery checkout on exactly this repository
        shape before this method moved to `symbolic-ref`.

        A deleted repository directory is a different, more severe
        condition than "no branch name" and still raises, matching
        :meth:`_run`'s own guard — `_query` has no cwd pre-check of its own
        (its callers' questions are meant to fail soft), so this repeats it
        rather than letting a bare ``FileNotFoundError`` escape.
        """
        if not Path(repo_path).is_dir():
            command = " ".join([self.executable, "symbolic-ref", "--short", "-q", "HEAD"])
            raise self.error(f"Git command failed ({command}): no such directory '{repo_path}'.")
        completed = self._query("symbolic-ref", "--short", "-q", "HEAD", cwd=repo_path)
        return completed.stdout.strip() or None if completed.returncode == 0 else None

    def local_branches(self, repo_path: Path | str) -> list[str]:
        """Names of every local branch in *repo_path*, sorted; empty when it has none."""
        completed = self._query(
            "for-each-ref", "--format=%(refname:short)", "--sort=refname", "refs/heads", cwd=repo_path
        )
        if completed.returncode != 0:
            return []
        return [line for line in completed.stdout.splitlines() if line]

    def remote_tracking_branches(self, repo_path: Path | str, remote: str = "origin") -> list[str]:
        """Branches *remote* held at the last fetch, sorted; empty when there are none.

        Reads ``refs/remotes/<remote>`` only — no network. The remote's own
        ``HEAD`` pointer is not a branch and is left out.
        """
        prefix = f"refs/remotes/{remote}/"
        completed = self._query(
            "for-each-ref", "--format=%(refname)", "--sort=refname", prefix, cwd=repo_path
        )
        if completed.returncode != 0:
            return []
        names = (line.removeprefix(prefix) for line in completed.stdout.splitlines() if line)
        return [name for name in names if name != "HEAD"]

    def local_branch_exists(self, repo_path: Path | str, branch: str) -> bool:
        """Return ``True`` if *branch* exists as a local branch in *repo_path*."""
        try:
            self._run("rev-parse", "--verify", f"refs/heads/{branch}", cwd=repo_path)
            return True
        except self.error:
            return False

    def branch_known(
        self, repo_path: Path | str, branch: str, *, remote: str = "origin"
    ) -> bool:
        """Whether *branch* exists locally **or** as a remote-tracking ref.

        Offline: reads the refs this clone already has, and never contacts
        the remote. :meth:`remote_branch_exists` is the one that asks the
        network, and takes a URL rather than a path because it can run
        before a clone exists.

        Used to decide whether a derived branch is real, on a code path —
        ``checkout`` — that must keep working with no network.
        """
        if self.local_branch_exists(repo_path, branch):
            return True
        return self.remote_tracking_branch_exists(repo_path, branch, remote=remote)

    def remote_tracking_branch_exists(
        self, repo_path: Path | str, branch: str, *, remote: str = "origin"
    ) -> bool:
        """Whether ``refs/remotes/<remote>/<branch>`` exists in *repo_path*.

        The half of :meth:`branch_known` that says the branch came from
        somebody else. A caller about to *create* a local branch needs that
        distinction: starting it at ``HEAD`` when the remote already has a
        branch of that name forks a second, unrelated history under a name
        the user believes they are joining.

        Offline, like :meth:`branch_known`: it reads the refs this clone
        already holds. Whether they are current is the business of whatever
        last fetched.
        """
        return (
            self._query(
                "rev-parse", "--verify", f"refs/remotes/{remote}/{branch}", cwd=repo_path
            ).returncode
            == 0
        )

    def resolve_merge_ref(
        self, repo_path: Path | str, ref_name: str, *, remote: str = "origin"
    ) -> str:
        """Resolve a merge ref to a name ``git merge`` can understand.

        If *ref_name* is not a valid local branch but exists as a
        remote-tracking ref (``refs/remotes/<remote>/<ref_name>``), return
        the qualified ref ``<remote>/<ref_name>`` so that ``git merge-base``
        and ``git merge`` can both resolve it. Otherwise return *ref_name*
        unchanged.

        Used by :meth:`can_merge_cleanly` and :meth:`merge` to handle branches
        that exist only on the remote and have never been checked out locally.
        """
        if self.local_branch_exists(repo_path, ref_name):
            return ref_name
        if self.remote_tracking_branch_exists(repo_path, ref_name, remote=remote):
            return f"{remote}/{ref_name}"
        return ref_name

    def create_branch(
        self, repo_path: Path | str, branch: str, *, start_point: str | None = None, track: bool = True
    ) -> None:
        """Create *branch* in *repo_path* without switching to it (``git branch``).

        *start_point* is where the branch begins, defaulting to ``HEAD``.
        Given a remote-tracking ref it is passed with ``--track``, so the new
        branch both starts from that history and records it as its upstream —
        which is what makes ``status`` measure it from the first command. ``track=False``
        starts it there with no upstream, for a branch that must not follow another.
        """
        if start_point is None:
            self._run("branch", branch, cwd=repo_path)
            return
        self._run("branch", "--track" if track else "--no-track", branch, start_point, cwd=repo_path)

    def checkout(self, repo_path: Path | str, branch: str) -> None:
        """Switch *repo_path* to *branch* (``git checkout``), past an untracked twin (:meth:`_checkout_past_twins`)."""
        self._checkout_past_twins(repo_path, branch, branch)

    def _checkout_past_twins(self, repo_path: Path | str, ref: str, *args: str) -> None:
        """``git checkout <args>``, past any untracked file *ref* holds as Git would store it.

        Git refuses to overwrite an untracked file even when the checkout
        writes back the same content. ``bootstrap`` leaves one in every
        root, the ``.gitignore`` naming its children: a branch commits it and
        a protected ``main`` never receives it, so a second install could not
        reach that branch. Git's named files are set aside and the checkout
        retried only when each is a twin by blob id (``hash-object --path``
        applies ``core.autocrlf``; Windows copies are CRLF, blobs LF); any
        other file is Git's refusal, and a failed retry puts every twin back.
        """
        root = Path(repo_path)
        try:
            self._run("checkout", *args, cwd=root)
            return
        except self.error as error:
            named = [line.strip() for line in str(error).splitlines() if line.startswith("\t")]
            twins = {name: (root / name).read_bytes() for name in named if (root / name).is_file()}
            if "would be overwritten by checkout" not in str(error) or not named or len(twins) < len(named):
                raise
            ids = {name: (self._query("hash-object", f"--path={name}", name, cwd=root).stdout.strip(), self._query("rev-parse", f"{ref}:{name}", cwd=root).stdout.strip()) for name in twins}
            if any(not mine or mine != theirs for mine, theirs in ids.values()):
                raise
        for name in twins:
            (root / name).unlink()
        try:
            self._run("checkout", *args, cwd=root)
        except self.error:
            for name, kept in twins.items():
                (root / name).write_bytes(kept)
            raise

    def create_orphan_branch(self, repo_path: Path | str, branch: str) -> None:
        """Switch to a brand-new *branch* with no parent commit (``git checkout --orphan``).

        The index and worktree carry over from whatever was checked out
        before — nothing is cleared here. Used by `memory reboot`
        (`memory-dev_1-4_MemoryReboot_DevPlanTicket.md`) once *branch*'s old
        name has been renamed out of the way, so the fresh branch inherits no
        history at all; :meth:`remove_all_tracked` is the caller's next step.
        """
        self._run("checkout", "--orphan", branch, cwd=repo_path)

    def rename_branch(self, repo_path: Path | str, old_name: str, new_name: str) -> None:
        """Rename a local branch in place (``git branch -m``), keeping its history."""
        self._run("branch", "-m", old_name, new_name, cwd=repo_path)

    def push_ref_as(
        self,
        repo_path: Path | str,
        local_ref: str,
        remote_ref: str,
        *,
        remote: str = "origin",
    ) -> None:
        """Push *local_ref* to *remote* under *remote_ref*'s name.

        Git has no native "rename a remote branch" — the safe way to do it
        is to push the commits under the new name first (so they are always
        reachable under *some* name on the remote) and only then remove the
        old one with :meth:`delete_remote_branch`. Never force: a name
        collision on the remote fails loudly rather than overwriting
        history that was pushed there under the same name by someone else.
        """
        self._run("push", remote, f"{local_ref}:refs/heads/{remote_ref}", cwd=repo_path)

    def delete_remote_branch(
        self, repo_path: Path | str, branch: str, *, remote: str = "origin"
    ) -> None:
        """Remove *branch* from *remote* (``git push --delete``).

        Only ever the second half of a rename (:meth:`push_ref_as` first) —
        by the time this runs, the same commits are already reachable under
        the new name, so nothing the memory ever recorded becomes
        unreachable, even for the instant between the two calls.
        """
        self._run("push", remote, "--delete", branch, cwd=repo_path)

    def remove_tracked_path(self, repo_path: Path | str, relative_path: str) -> None:
        """Clear *relative_path* from the index and the worktree (``git rm -rf``).

        Used after :meth:`create_orphan_branch` to empty specific
        directories the inherited index and worktree still carry, leaving
        any sibling path untouched — `memory reboot`
        (`memory-dev_1-4_MemoryReboot_DevPlanTicket.md` §1.4) clears
        States, the ledger, commit logs and run logs this way while
        leaving `.cgs/`'s versioned exports (§2) alone, so a per-path call
        rather than a blanket ``git rm -rf .``. A no-op when nothing under
        *relative_path* is tracked — `git rm` refuses a pathspec that
        matches no file, and an untouched orphan branch is not an error.
        """
        if not self._query("ls-files", "--", relative_path, cwd=repo_path).stdout.strip():
            return
        self._run("rm", "-rf", "--", relative_path, cwd=repo_path)

    def has_uncommitted_changes(self, repo_path: Path | str) -> bool:
        """Return ``True`` if *repo_path* has any tracked or staged modifications."""
        result = self._run("status", "--porcelain", cwd=repo_path)
        return bool(result.stdout.strip())

    def status_porcelain(self, repo_path: Path | str) -> list[str]:
        """Return ``git status --porcelain`` lines for *repo_path*."""
        result = self._run("status", "--porcelain", cwd=repo_path)
        return [line for line in result.stdout.splitlines() if line.strip()]

    def tracked_gitlink_paths(self, repo_path: Path | str) -> set[Path]:
        """Return paths tracked as gitlinks (mode ``160000``) in *repo_path*."""
        result = self._run("ls-files", "--stage", cwd=repo_path)
        gitlinks: set[Path] = set()
        for line in result.stdout.splitlines():
            if not line.startswith("160000 "):
                continue
            try:
                path = line.split("\t", 1)[1]
            except IndexError:
                continue
            gitlinks.add(Path(path))
        return gitlinks

    def tracked_files(self, repo_path: Path | str) -> list[Path]:
        """Every path Git tracks in *repo_path*, relative to it, staged or committed.

        ``git ls-files`` — includes what is staged but not yet committed,
        which is what a migration moving a repository's worktree needs: a
        file only in the index, not yet committed, is still part of the
        repository and must move with it.
        """
        result = self._run("ls-files", cwd=repo_path)
        return [Path(line) for line in result.stdout.splitlines() if line.strip()]

    def has_staged_changes(self, repo_path: Path | str) -> bool:
        """Return ``True`` if *repo_path* has changes staged for the next commit."""
        result = self._run("diff", "--cached", "--name-only", cwd=repo_path)
        return bool(result.stdout.strip())

    def stage_all(self, repo_path: Path | str) -> None:
        """Stage all changes in *repo_path* (``git add --all``)."""
        self._run("add", "--all", cwd=repo_path)

    def stage_path(self, repo_path: Path | str, relative_path: str) -> None:
        """Stage a single path in *repo_path* (``git add -- <relative_path>``)."""
        self._run("add", "--", relative_path, cwd=repo_path)

    def commit(
        self,
        repo_path: Path | str,
        message: str,
        *,
        user_name: str | None = None,
        user_email: str | None = None,
        allow_empty: bool = False,
        sign: bool = False,
    ) -> None:
        """Commit staged changes in *repo_path* with *message* (``git commit``).

        *allow_empty* (``--allow-empty``) is for a repository whose first
        commit is meant to have no content of its own — self-history's own
        "empty but initiated" mount (AgentReport WP2), given a real commit
        the moment it is adopted so it is never an unborn branch for
        `current_branch`/`head_commit_sha_or_none`/`is_ready()` to disagree
        about later.

        *sign* signs it (``--gpg-sign``); with no usable key the commit is refused, never made unsigned.
        """
        args: list[str] = []
        if user_name is not None:
            args.extend(["-c", f"user.name={user_name}"])
        if user_email is not None:
            args.extend(["-c", f"user.email={user_email}"])
        args.extend(["commit", "-m", message])
        if allow_empty:
            args.append("--allow-empty")
        if sign:
            args.append("--gpg-sign")
        self._run(*args, cwd=repo_path)

    def push(
        self,
        repo_path: Path | str,
        *,
        remote: str = "origin",
        ref_name: str | None = None,
        set_upstream: bool = False,
    ) -> None:
        """Push *remote* (and optionally *ref_name*) in *repo_path* (``git push``)."""
        args = ["push"]
        if set_upstream:
            args.append("-u")
        args.append(remote)
        if ref_name:
            args.append(ref_name)
        self._run(*args, cwd=repo_path)

    def pull(
        self,
        repo_path: Path | str,
        *,
        remote: str = "origin",
        ref_name: str | None = None,
    ) -> None:
        """Pull *remote* (and optionally *ref_name*) in *repo_path* (``git pull --ff-only``)."""
        args = ["pull", "--ff-only", remote]
        if ref_name:
            args.append(ref_name)
        self._run(*args, cwd=repo_path)

    def force_pull(
        self,
        repo_path: Path | str,
        *,
        remote: str = "origin",
        ref_name: str | None = None,
    ) -> bool:
        """Force the local branch to match *remote/ref_name*; returns whether work was stashed first.

        Uncommitted and untracked work is saved with ``git stash push -u``, so it can be
        brought back with ``git stash pop``. A commit no remote holds is refused, never dropped.
        """
        # Deliberately not git_branch.DEFAULT_BRANCH: this module knows
        # nothing about a .cgs and must stay usable on a bare repository
        # path with no tree behind it. Reaching a literal here means both
        # the caller's ref and the checkout's own branch were unreadable —
        # a last resort before `git fetch`, not a link in the .cgs fallback
        # chain that git_branch.py owns.
        selected_ref = ref_name or self.current_branch(repo_path) or "main"
        self._run("fetch", remote, selected_ref, cwd=repo_path)
        # ComplexGitSync rewrites nothing (AdditionalSpecs.md, *The hard prohibitions*): a
        # forced pull never leaves a commit on no branch. Push or merge it first.
        dropped = self.commits_force_pull_would_drop(repo_path, selected_ref)
        if dropped:
            raise self.error(
                f"{repo_path}: pull --force would leave {dropped} commit(s) on no branch, because no "
                "remote holds them. Nothing was changed. Push them, or merge, and run it again."
            )
        # Uncommitted and untracked work is set aside, not discarded: `git stash push -u`.
        stashed = bool(self.status_porcelain(repo_path))
        if stashed:
            self._run(
                "-c", "user.name=cgitsync", "-c", "user.email=cgitsync@localhost",
                "stash", "push", "-u", "-m", "cgitsync pull --force: work set aside before the resync",
                cwd=repo_path,
            )
        self._run("checkout", "-B", selected_ref, "FETCH_HEAD", cwd=repo_path)
        self.clean_untracked(repo_path)
        return stashed

    def merge(
        self,
        repo_path: Path | str,
        ref_name: str,
        *,
        ff_only: bool = False,
        no_ff: bool = False,
        message: str | None = None,
        remote: str = "origin",
        allow_unrelated: bool = False,
        user_name: str | None = None,
        user_email: str | None = None,
        strategy_option: Literal["ours", "theirs"] | None = None,
    ) -> None:
        """Merge *ref_name* into the current branch of *repo_path* (``git merge``).

        *allow_unrelated* lets two histories with no common commit meet in one
        merge commit; it adds a commit and changes none.

        ``ff_only`` and ``no_ff`` map to Git's own flags and are mutually
        exclusive. With neither, Git's default applies: fast-forward when it
        can, a merge commit when it cannot.

        Raises :exc:`~.errors.GitSyncError` on a conflict, leaving the merge
        in progress exactly as ``git`` does — the caller decides whether to
        :meth:`merge_abort`. Ask :meth:`can_merge_cleanly` first to avoid
        getting there at all.
        """
        if ff_only and no_ff:
            raise ValueError("merge: ff_only and no_ff are mutually exclusive")
        resolved_ref = self.resolve_merge_ref(repo_path, ref_name, remote=remote)
        args: list[str] = []
        if user_name is not None:
            args.extend(["-c", f"user.name={user_name}"])
        if user_email is not None:
            args.extend(["-c", f"user.email={user_email}"])
        args.append("merge")
        if ff_only:
            args.append("--ff-only")
        if no_ff:
            args.append("--no-ff")
        if allow_unrelated:
            args.append("--allow-unrelated-histories")
        args.extend(["-X", strategy_option] if strategy_option else [])
        if message is not None:
            args.extend(["-m", message])
        args.append(resolved_ref)
        self._run(*args, cwd=repo_path)

    def can_merge_cleanly(
        self, repo_path: Path | str, ref_name: str, *, into: str | None = None, remote: str = "origin", strategy_option: Literal["ours", "theirs"] | None = None
    ) -> MergeCheckResult:
        """Whether merging *ref_name* would apply without a conflict.

        *into* names the branch being merged **into**, defaulting to whatever
        is checked out. Passing it is what lets a caller ask about a merge
        into a branch that is not checked out — which `merge --into` must do
        for every repository before it checks out anything, since a check
        that required the checkout first could not report a conflict without
        having already moved the tree.

        **Read-only.** Neither branch below touches the worktree, the index,
        or ``HEAD`` — which is what makes it safe to ask about every
        repository in a tree before merging any of them. A trial
        ``git merge`` would answer the same question but would leave a
        repository mid-merge if the process died between the merge and the
        abort, and a preflight must not be able to break what it is checking.

        Two ways to ask, because the answer depends on the Git in front of
        us. ``merge-tree --write-tree`` (Git 2.38+) prints the merged tree's
        OID and exits 0 when the merge applies, or exits 1 and lists the
        conflicted paths. Older Git knows only the three-argument form, which
        needs an explicit merge base and reports conflicts as markers inside
        a diff, exiting 0 either way — and that diff carries the *content* of
        the conflicting files, which is why this branch reads raw bytes: a
        repository holding a PDF, an image, or a latin-1 file must still get
        an answer rather than a decoding error. ``<<<<<<<`` is ASCII, so
        searching the bytes for it is exact regardless of what surrounds it.

        A repository that cannot name *ref_name*, shares no history with it, or fails either form unexpectedly
        is unmergeable (``is_clean=False``, no paths), never assumed clean: this is a question, not an operation.

        *strategy_option* asks it of ``git merge -X``; older Git cannot, so it says ``is_clean=False``.
        """
        head = into or self.current_branch(repo_path) or "HEAD"
        resolved_ref = self.resolve_merge_ref(repo_path, ref_name, remote=remote)

        option = ["-X", strategy_option] if strategy_option else []
        modern = self._query("merge-tree", "--write-tree", "--name-only", *option, head, resolved_ref, cwd=repo_path)
        if modern.returncode == 0:
            return MergeCheckResult(is_clean=True, conflicting_paths=[])
        if modern.returncode == 1 and modern.stdout.strip():
            paths = _extract_paths_from_modern_merge_tree(modern.stdout)
            return MergeCheckResult(is_clean=False, conflicting_paths=paths)

        # Anything else from the modern form — a usage error on old Git
        # (exit 129 before 2.38, where --write-tree does not exist), a bad
        # ref — means fall through and ask the way old Git understands.
        base = self._query("merge-base", head, resolved_ref, cwd=repo_path)
        if strategy_option or base.returncode != 0 or not base.stdout.strip():
            return MergeCheckResult(is_clean=False, conflicting_paths=[])
        legacy = self._query_bytes(
            "merge-tree", base.stdout.strip(), head, resolved_ref, cwd=repo_path
        )
        if legacy.returncode != 0:
            return MergeCheckResult(is_clean=False, conflicting_paths=[])

        has_conflict_marker = _MERGE_CONFLICT_MARKER in legacy.stdout
        has_binary_conflict = _BINARY_CONFLICT_WARNING in legacy.stderr
        is_clean = not (has_conflict_marker or has_binary_conflict)

        if is_clean:
            return MergeCheckResult(is_clean=True, conflicting_paths=[])
        else:
            paths = _extract_paths_from_legacy_merge_tree(legacy.stdout, legacy.stderr)
            return MergeCheckResult(is_clean=False, conflicting_paths=paths)

    def tool_version(self, executable: str) -> str | None:
        """The version string *executable* reports, or ``None`` if it has none.

        Not a Git question, and here anyway: besides ``data_runner.py`` this is
        the project's only ``import subprocess``, and another importer would break the
        rule that makes the decoding and environment policies inescapable.
        The memory workstream records which tools produced each ledger entry
        (``.agent/.local/.localSpec/AdditionalSpecs.md``, *The hash-chained ledger*), and
        that answer has to come from somewhere.

        ``None`` means "not installed" — a missing executable is an ordinary
        answer here, not a failure. The caller decides what to record.
        """
        try:
            completed = subprocess.run(
                [executable, "--version"],
                capture_output=True,
                check=False,
                env=_non_interactive_git_env(),
            )
        except (OSError, ValueError):
            return None
        if completed.returncode != 0:
            return None
        reported = _decode_git_output(completed.stdout).strip()
        return reported.splitlines()[0].strip() if reported else None

    def run_tool(self, executable: str, *args: str) -> ToolRun:
        """Run a command-line tool that is not Git, and report what it said.

        Here for the same reason :meth:`tool_version` is: besides ``data_runner.py``
        this is the project's only ``import subprocess``, and another importer would
        break the rule that makes the decoding and environment policies
        inescapable. What to run is decided in ``provider.py``, which knows
        about providers and nothing about processes.

        The tool inherits :func:`_non_interactive_git_env`, so a provider's
        CLI cannot stop and wait for a password on a terminal nobody is
        watching. Its credentials are its own business — this project stores
        none and passes none.
        """
        try:
            completed = subprocess.run(
                [executable, *args],
                capture_output=True,
                check=False,
                env=_non_interactive_git_env(),
            )
        except (OSError, ValueError):
            return ToolRun(ran=False)
        return ToolRun(
            ran=True,
            returncode=completed.returncode,
            stdout=_decode_git_output(completed.stdout),
            stderr=_decode_git_output(completed.stderr),
        )

    def remote_reachable(self, remote_url: str) -> bool:
        """Whether a repository exists at *remote_url* and can be read.

        Asked with ``ls-remote``, which answers for a repository that exists
        but holds no refs at all — the state a freshly created one is in, and
        the state this question is mostly asked about. A repository that is
        not there, and one the credentials on this machine cannot see, both
        answer ``False``: from here they are the same situation.
        """
        return self._query("ls-remote", remote_url).returncode == 0

    def remote_refs(self, remote_url: str) -> tuple[dict[str, str] | None, str]:
        """Every ref *remote_url* lists (name to commit), or ``(None, <what Git said>)`` when it cannot be read."""
        answer = self._query("ls-remote", remote_url)
        if answer.returncode != 0:
            return None, (answer.stderr.strip() or answer.stdout.strip() or "unknown git error")
        pairs = (line.partition("\t") for line in answer.stdout.splitlines())
        return {name: sha for sha, _, name in pairs if name}, ""

    def remote_head_branch(self, remote_url: str) -> str | None:
        """The branch a remote's ``HEAD`` points at — its own active branch.

        A question, never an error: ``None`` when the remote cannot be read,
        is empty, or has a ``HEAD`` that names no branch. Asked with
        ``ls-remote --symref``, so nothing is downloaded.
        """
        completed = self._query("ls-remote", "--symref", remote_url, "HEAD")
        if completed.returncode != 0:
            return None
        for line in completed.stdout.splitlines():
            match = re.match(r"^ref:\s+refs/heads/(?P<branch>\S+)\s+HEAD$", line)
            if match:
                return match.group("branch")
        return None

    def remote_holds_commit(self, remote_url: str, sha: str) -> bool:
        """Whether the repository at *remote_url* can still hand out commit *sha*.

        Two asks, cheapest first. ``ls-remote`` answers for a commit that is
        the tip of some ref. Anything older needs the remote to be asked for
        the object itself, which is done in a throwaway bare repository so
        that no directory of the caller's is touched — the point of asking
        *before* a clone is that a refusal leaves the disk as it was.
        """
        listed = self._query("ls-remote", remote_url)
        if listed.returncode != 0:
            return False
        if any(line.split("\t", 1)[0] == sha for line in listed.stdout.splitlines()):
            return True
        with self.scratch("cgitsync-probe-") as scratch:
            if self._query("init", "--bare", "-q", scratch).returncode != 0:
                return False
            args: list[str] = []
            if self._uses_file_transport(remote_url):
                args.extend(["-c", "protocol.file.allow=always"])
            args.extend(["fetch", "-q", "--depth=1", remote_url, sha])
            return self._query(*args, cwd=scratch).returncode == 0

    def is_repository_root(self, path: Path | str) -> bool:
        """Whether *path* is itself the top level of a Git checkout.

        A directory that merely sits inside some other repository is not one:
        ``rev-parse --show-toplevel`` would answer with the outer path, which
        is why the answer is compared instead of its exit code. A detached
        ``HEAD`` and an unborn branch are both still a checkout.
        """
        target = Path(path)
        if not target.is_dir():
            return False
        completed = self._query("rev-parse", "--show-toplevel", cwd=target)
        if completed.returncode != 0:
            return False
        return Path(completed.stdout.strip()).resolve() == target.resolve()

    def checkout_commit(
        self, repo_path: Path | str, sha: str, *, branch: str | None = None
    ) -> None:
        """Put *repo_path* on commit *sha*.

        With *branch*, that branch is (re)pointed at *sha* and checked out
        (``git checkout -B``), so the repository is still on a branch — behind
        its remote, which is a fact about the remote, not a detached state.
        Without one, ``HEAD`` is detached at *sha*.
        """
        if branch:
            self._checkout_past_twins(repo_path, sha, "-B", branch, sha)
        else:
            self._checkout_past_twins(repo_path, sha, "--detach", sha)

    def init_repository(self, repo_path: Path | str, *, branch: str) -> None:
        """Make *repo_path* a repository whose first branch is *branch*.

        ``git init`` leaves every file already in the directory exactly where
        it is and untracked, which is the whole reason a memory can be
        adopted rather than cloned over.
        """
        self._run("init", "-b", branch, cwd=repo_path)

    def _query_bytes(
        self,
        *args: str,
        cwd: Path | str | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        """Run a git command for its answer, undecoded; never raises.

        The raw boundary. A caller that searches git's output for an ASCII
        marker inside content it does not control — ``can_merge_cleanly``'s
        legacy conflict check — wants the bytes exactly as git wrote them,
        with no decoding step able to fail or to alter what it is searching
        for. Everything else should use :meth:`_query`.
        """
        return subprocess.run(
            [self.executable, *args],
            cwd=str(cwd) if cwd is not None else None,
            capture_output=True,
            check=False,
            env=_non_interactive_git_env(),
        )

    def _query(
        self,
        *args: str,
        cwd: Path | str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Run a git command for its answer, not its effect; never raises.

        :meth:`_run` raises on a non-zero exit because its callers are
        performing an operation. A caller asking a *question* needs the exit
        code itself, so this returns the completed process untouched.

        Output is decoded under this module's replacement policy (see
        :func:`_decode_git_output`), so undecodable bytes anywhere in the
        answer can never turn a question into an exception.
        """
        completed = self._query_bytes(*args, cwd=cwd)
        return subprocess.CompletedProcess(
            completed.args,
            completed.returncode,
            _decode_git_output(completed.stdout),
            _decode_git_output(completed.stderr),
        )

    def is_ancestor(self, repo_path: Path | str, ancestor: str, descendant: str) -> bool:
        """Whether *ancestor* is reachable from *descendant*.

        Which is the same question as "would merging *descendant* into
        *ancestor* be a fast-forward?". Worth telling apart from an ordinary
        merge because a fast-forward explains why nothing appeared to
        happen: no commit is made, and the branch simply moves.

        A ref either side cannot name is not an ancestor — a question, not
        an operation, so an unknown ref answers ``False`` rather than
        raising.
        """
        return (
            self._query(
                "merge-base", "--is-ancestor", ancestor, descendant, cwd=repo_path
            ).returncode
            == 0
        )

    def show_file(self, repo_path: Path | str, ref: str, path: str) -> str | None:
        """The contents of *path* as of *ref*, without checking *ref* out.

        ``None`` when the ref or the path is not there. Used to read what a
        branch holds before moving to it — which is how a tree that manages
        its own source can say that the build it is about to install is
        older than the one running.
        """
        answer = self._query("show", f"{ref}:{path}", cwd=repo_path)
        return answer.stdout if answer.returncode == 0 else None

    def ref_sha(self, repo_path: Path | str, ref: str) -> str | None:
        """The commit *ref* names, or ``None`` when it names none; read-only."""
        answer = self._query("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", cwd=repo_path)
        return answer.stdout.strip() or None if answer.returncode == 0 else None

    def commit_signature(self, repo_path: Path | str, sha: str) -> str:
        """Git's one-letter verdict on *sha*'s signature (``%G?``): ``G`` good, ``N`` none, ``B`` bad; ``N`` when Git cannot say. Read-only."""
        answer = self._query("log", "-1", "--format=%G?", sha, "--", cwd=repo_path)
        return answer.stdout.strip() or "N" if answer.returncode == 0 else "N"

    def branch_refs(self, repo_path: Path | str) -> dict[str, str]:
        """Every local and remote-tracking branch, full ref name to commit; read-only.

        A remote's symbolic ``HEAD`` is left out: it is another name for a
        branch already listed, not a branch.
        """
        answer = self._query(
            "for-each-ref", "--format=%(refname) %(objectname) %(symref)", "refs/heads", "refs/remotes",
            cwd=repo_path,
        )
        refs: dict[str, str] = {}
        for line in answer.stdout.splitlines():
            name, sha, *symref = line.split(" ")
            if not any(symref):
                refs[name] = sha
        return refs

    def exclusive_commits(
        self, repo_path: Path | str, tip: str, exclude: list[str] | tuple[str, ...]
    ) -> list[str]:
        """The commits *tip* reaches that none of *exclude* reaches (``git rev-list tip --not ...``).

        What deleting *tip*'s only name would make unreachable, when
        *exclude* is every other name in the repository. Raises when *tip*
        names nothing: asking what an absent branch holds is a caller's mistake.
        """
        return self._run("rev-list", tip, "--not", *exclude, "--", cwd=repo_path).stdout.split()

    def unnamed_head_commits(self, repo_path: Path | str) -> list[str]:
        """The commits ``HEAD`` reaches that no branch, remote-tracking branch or tag names.

        What moving a detached ``HEAD`` away would leave in the reflog alone.
        Read-only; empty on a branch, which is itself a name.
        """
        if self.current_branch(repo_path) is not None:
            return []
        return self._run("rev-list", "HEAD", "--not", "--branches", "--remotes", "--tags", "--", cwd=repo_path).stdout.split()

    def tree_blobs(self, repo_path: Path | str, ref: str, prefix: str) -> dict[str, str]:
        """Every file under *prefix* as of *ref*, path to blob id; empty when there is none."""
        answer = self._query("ls-tree", "-r", ref, "--", prefix, cwd=repo_path)
        blobs: dict[str, str] = {}
        for line in answer.stdout.splitlines():
            meta, _, path = line.partition("\t")
            parts = meta.split()
            if len(parts) == 3 and parts[1] == "blob":
                blobs[path] = parts[2]
        return blobs

    def create_root_commit(self, repo_path: Path | str, message: str) -> str:
        """Write a commit with no parent and an empty tree, and return it.

        No ref moves and no worktree is touched: the caller names it with
        :meth:`update_branch`. This is how the ``ancestors`` branch starts.
        """
        empty_tree = self._run("hash-object", "-w", "-t", "tree", os.devnull, cwd=repo_path).stdout.strip()
        return self._run("commit-tree", empty_tree, "-m", message, cwd=repo_path).stdout.strip()

    def commit_keeping_tree(
        self,
        repo_path: Path | str,
        base: str,
        other: str,
        message: str,
        *,
        user_name: str | None = None,
        user_email: str | None = None,
    ) -> str:
        """A merge of *other* into *base* that keeps *base*'s tree, written without a checkout.

        The same commit ``git merge -s ours --no-ff --allow-unrelated-histories``
        makes on a checked-out *base*, built with ``commit-tree`` so the
        branch it extends never has to be checked out. *other* becomes the
        second parent, so its whole history is reachable from the result.
        Moves no ref. *user_name* and *user_email* sign the commit when Git
        has no identity of its own.
        """
        return self._commit_merge(repo_path, base, base, other, message, user_name, user_email)

    def commit_taking_tree(
        self,
        repo_path: Path | str,
        base: str,
        other: str,
        message: str,
        *,
        user_name: str | None = None,
        user_email: str | None = None,
    ) -> str:
        """:meth:`commit_keeping_tree`'s mirror: *base* first parent, but *other*'s tree.

        What a merge that keeps the incoming side whole looks like — both
        histories reachable, one side's files, nothing spliced and nothing
        rewritten. Moves no ref.
        """
        return self._commit_merge(repo_path, other, base, other, message, user_name, user_email)

    def _commit_merge(
        self,
        repo_path: Path | str,
        tree_of: str,
        base: str,
        other: str,
        message: str,
        user_name: str | None,
        user_email: str | None,
    ) -> str:
        identity = ["-c", f"user.name={user_name}", "-c", f"user.email={user_email}"] if user_name and user_email else []
        return self._run(
            *identity, "commit-tree", f"{tree_of}^{{tree}}", "-p", base, "-p", other, "-m", message, cwd=repo_path
        ).stdout.strip()

    def update_branch(
        self, repo_path: Path | str, branch: str, new_sha: str, old_sha: str | None
    ) -> None:
        """Point *branch* at *new_sha*, only if it still points at *old_sha*.

        ``old_sha=None`` means the branch must not exist yet. Git refuses
        the update otherwise, so a branch someone else moved meanwhile is
        never overwritten.
        """
        self._run("update-ref", f"refs/heads/{branch}", new_sha, old_sha or "", cwd=repo_path)

    def delete_local_branch(self, repo_path: Path | str, branch: str, expected_sha: str) -> None:
        """Remove the local *branch*, only if it still points at *expected_sha*.

        ``update-ref -d`` with the expected value, rather than ``branch -D``:
        the caller has checked that *expected_sha* is kept elsewhere, and a
        branch that moved since then must not go with it.
        """
        self._run("update-ref", "-d", f"refs/heads/{branch}", expected_sha, cwd=repo_path)

    def preserved_tips(self, repo_path: Path | str, ref: str) -> list[tuple[str, str]]:
        """Each history *ref* preserves by a keep-tree merge: ``(second parent, subject)``.

        Walks *ref*'s first-parent chain, newest first, so it reads the
        ``ancestors`` branch exactly as :meth:`commit_keeping_tree` built
        it. Empty when *ref* names nothing.
        """
        answer = self._query("log", "--first-parent", "--merges", "--format=%P%x09%s", ref, "--", cwd=repo_path)
        if answer.returncode != 0:
            return []
        tips: list[tuple[str, str]] = []
        for line in answer.stdout.splitlines():
            parents, _, subject = line.partition("\t")
            parent_list = parents.split()
            if len(parent_list) >= 2:
                tips.append((parent_list[1], subject))
        return tips

    def merge_base(self, repo_path: Path | str, ref_a: str, ref_b: str) -> str | None:
        """The best common ancestor of *ref_a* and *ref_b* (``git
        merge-base``), or ``None`` if the two share no history.

        Read-only and worktree-free, unlike :meth:`merge` — a caller that
        needs to know *what* changed on each side of a divergence before
        deciding how to reconcile it asks this first, the same way
        :meth:`can_merge_cleanly` already separates asking from acting.
        """
        answer = self._query("merge-base", ref_a, ref_b, cwd=repo_path)
        if answer.returncode != 0:
            return None
        return answer.stdout.strip() or None

    def added_paths(
        self, repo_path: Path | str, ref_a: str, ref_b: str, *, subdir: str | None = None
    ) -> list[str]:
        """Paths that exist at *ref_b* but not at *ref_a* (``git diff
        --name-only --diff-filter=A``), optionally restricted to *subdir*.

        Used to find what a branch appended since a common ancestor to a
        write-once, one-file-per-entry store (a ledger's ``lgr/``) without
        assuming anything about how many entries there are or what they
        are named — a plain rename or edit inside *subdir* is deliberately
        excluded (``--diff-filter=A``, additions only), since anything
        this project's own write-once stores do is an addition or nothing.
        """
        args = ["diff", "--name-only", "--diff-filter=A", ref_a, ref_b]
        if subdir is not None:
            args.extend(["--", subdir])
        answer = self._query(*args, cwd=repo_path)
        if answer.returncode != 0:
            return []
        return [line for line in answer.stdout.splitlines() if line]

    def merge_abort(self, repo_path: Path | str) -> None:
        """Abort a merge left in progress (``git merge --abort``)."""
        self._run("merge", "--abort", cwd=repo_path)

    def configured_merge_tool(self, repo_path: Path | str) -> str | None:
        """The merge tool the user already configured, if any."""
        answer = self._query("config", "--get", "merge.tool", cwd=repo_path)
        if answer.returncode != 0:
            return None
        return answer.stdout.strip() or None

    def mergetool(
        self,
        repo_path: Path | str,
        *,
        tool: str | None = None,
        tool_command: str | None = None,
    ) -> None:
        """Open the conflicted files in a merge tool (``git mergetool``).

        Git stages each file the user resolves, so callers must not stage
        again. *tool_command* is passed for this one call: the user's own git
        config is never written.
        """
        # keepBackup=false: the .orig files git leaves otherwise are
        # untracked, so the next `cgitsync status` would call the repository
        # dirty and the next `cgitsync add` would stage them.
        args: list[str] = []
        if tool is not None:
            if tool_command is not None:
                args += ["-c", f"mergetool.{tool}.cmd={tool_command}"]
                args += ["-c", f"mergetool.{tool}.trustExitCode=true"]
            args += ["-c", f"merge.tool={tool}"]
        args += ["-c", "mergetool.keepBackup=false"]
        self._run(*args, "mergetool", "--no-prompt", cwd=repo_path)

    def fetch(
        self,
        repo_path: Path | str,
        *,
        remote: str = "origin",
        ref_name: str | None = None,
        prune: bool = False,
    ) -> None:
        """Update remote-tracking refs from *remote* (``git fetch``).

        *prune* also drops the remote-tracking ref of a branch deleted on
        *remote*; local branches are never touched either way.

        Touches no branch and no worktree — only ``refs/remotes``. Separate
        from :meth:`pull`, which fetches *and* merges into the current
        branch; a caller that wants to decide what to merge for itself needs
        the two halves apart.
        """
        args = ["fetch", "--prune", remote] if prune else ["fetch", remote]
        if ref_name:
            args.append(ref_name)
        self._run(*args, cwd=repo_path)

    def fetch_branch_if_remote_has_it(
        self,
        repo_path: Path | str,
        remote_url: str,
        branch: str,
        *,
        remote: str = "origin",
    ) -> bool:
        """Fetch *branch* into *repo_path* if *remote_url* actually has it.

        The one network round-trip
        :func:`~ComplexGitSync.tree.operations.create_global_branch` takes only
        for a branch this clone has neither locally nor as a cached
        remote-tracking ref — the exact ambiguity CheckoutForkGuard
        (``.agent/.local/.dev/DevTickets/archive/20260918_CheckoutForkGuard_DevPlanTicket.md``)
        traces to a silent fork: "genuinely new" and "real, just never
        fetched here" look identical to :meth:`remote_tracking_branch_exists`
        alone.

        Asks the remote first with :meth:`remote_branch_exists`
        (``git ls-remote --heads``, no download) so a caller creating a
        genuinely new branch pays no network cost at all. Only when the
        remote has it does this fetch that one ref — *repo_path*'s fetch
        refspec is already widened by :meth:`ensure_fetch_refspec` at clone
        time, so fetching a single named ref still populates
        ``refs/remotes/<remote>/<branch>``, which
        :meth:`remote_tracking_branch_exists` then finds.

        Returns whether the remote had it — the caller decides what to do
        with that fact; this method never creates or moves a branch itself.
        """
        if not self.remote_branch_exists(remote_url, branch):
            return False
        self.fetch(repo_path, remote=remote, ref_name=branch)
        return True

    def clean_untracked(self, repo_path: Path | str) -> None:
        """Remove untracked files and directories in *repo_path*."""
        self._run("clean", "-fd", cwd=repo_path)

    def reset_hard(self, repo_path: Path | str) -> None:
        """Index and worktree back to ``HEAD``, untracked files removed: a scratch worktree after a failed commit."""
        self._run("reset", "--hard", cwd=repo_path)
        self._run("clean", "-fd", cwd=repo_path)

    def rm_cached(self, repo_path: Path | str, path: str) -> None:
        """Remove *path* from the index (``git rm --cached``), keeping the working tree.

        Drops a tracked gitlink without deleting the child's working tree or
        its ``.git`` directory, preserving any local history inside the child.
        """
        self._run("rm", "--cached", path, cwd=repo_path)

    def remove(self, repo_path: Path | str, path: str) -> None:
        """Remove *path* from the working tree and stage the removal (``git rm -- <path>``).

        A plain tracked-file deletion, distinct from :meth:`rm_cached`
        (index-only, built for the submodule-to-plain-clone conversion).
        """
        self._run("rm", "--", path, cwd=repo_path)

    def create_tag(self, repo_path: Path | str, tag_name: str) -> None:
        """Create *tag_name* in *repo_path*."""
        self._run("tag", tag_name, cwd=repo_path)

    def create_annotated_tag(self, repo_path: Path | str, tag_name: str, message: str) -> None:
        """Create the annotated tag *tag_name* carrying *message* exactly as given."""
        self._run("tag", "-a", "--cleanup=verbatim", "-m", message, tag_name, cwd=repo_path)

    def fetch_tags(self, repo_path: Path | str, pattern: str, *, remote: str = "origin") -> None:
        """Bring *remote*'s tags matching *pattern* into *repo_path*, and nothing else.

        No branch, no worktree and no remote-tracking ref moves; a tag that
        already exists here is never overwritten.
        """
        self._run("fetch", "--no-tags", remote, f"refs/tags/{pattern}:refs/tags/{pattern}", cwd=repo_path)

    def tag_records(self, repo_path: Path | str, pattern: str) -> list[tuple[str, str, str, str, str]]:
        """``(name, object type, tagger, tagger date, message)`` for each tag matching *pattern*.

        The object type is ``tag`` for an annotated tag and ``commit`` for a
        lightweight one, whose message and tagger are left empty.
        """
        fields = "%(refname:lstrip=2)%1f%(objecttype)%1f%(taggername)%1f%(taggerdate:iso-strict)%1f%(contents)%1e"
        output = self._run("for-each-ref", f"--format={fields}", f"refs/tags/{pattern}", cwd=repo_path).stdout
        records: list[tuple[str, str, str, str, str]] = []
        for raw in output.split("\x1e"):
            parts = raw.lstrip("\n").split("\x1f")
            if len(parts) == 5 and parts[0]:
                name, kind, tagger, date, message = parts
                records.append((name, kind, tagger, date, message if kind == "tag" else ""))
        return records

    def remote_exists(self, repo_path: Path | str, remote: str = "origin") -> bool:
        """Return ``True`` when *remote* exists in *repo_path*."""
        try:
            self._run("remote", "get-url", remote, cwd=repo_path)
            return True
        except self.error:
            return False

    def _ref_query(self, *args: str, cwd: Path | str) -> bool:
        """Ask git a yes/no question that answers ``1`` for no. Never guesses.

        ``show-ref`` and ``rev-parse --verify`` report a missing ref as exit
        ``1`` and a real failure as anything else. Collapsing the two into
        ``False`` would report a damaged repository as a tag that is merely
        absent, so only ``1`` becomes ``False``; the rest raises.
        """
        completed = self._query(*args, cwd=cwd)
        if completed.returncode in (0, 1):
            return completed.returncode == 0
        command = " ".join([self.executable, *args])
        details = completed.stderr.strip() or completed.stdout.strip() or "unknown git error"
        raise self.error(f"Git command failed ({command}): {details}")

    def tag_exists(self, repo_path: Path | str, tag_name: str) -> bool:
        """Return ``True`` when *tag_name* already exists in *repo_path*."""
        return self._ref_query(
            "show-ref", "--verify", "--quiet", f"refs/tags/{tag_name}", cwd=repo_path
        )

    def has_unresolved_merge(self, repo_path: Path | str) -> bool:
        """Return ``True`` when *repo_path* has an in-progress merge conflict."""
        return self._ref_query("rev-parse", "--verify", "--quiet", "MERGE_HEAD", cwd=repo_path)

    def has_unmerged_paths(self, repo_path: Path | str) -> bool:
        """Return ``True`` when *repo_path* has unmerged paths in the index.

        Used to distinguish between "merge in progress with conflicts" (this
        returns True) and "merge in progress but all conflicts resolved and
        staged" (this returns False). The latter is safe to commit.
        """
        # git diff --name-only --diff-filter=U lists unmerged paths
        result = self._query(
            "diff", "--name-only", "--diff-filter=U", cwd=repo_path
        )
        return bool(result.stdout.strip())

    def branch_tracking_state(self, repo_path: Path | str) -> SyncState | None:
        """Return upstream tracking state for the current branch in *repo_path*."""
        counts = self.branch_tracking_counts(repo_path)
        if counts is None:
            return None
        ahead, behind = counts
        if ahead and behind:
            return SyncState.DIVERGED
        if ahead:
            return SyncState.AHEAD
        if behind:
            return SyncState.BEHIND
        return SyncState.ALIGNED

    def upstream_ref(self, repo_path: Path | str) -> str | None:
        """Return the upstream ref for the current branch, e.g. ``origin/main``."""
        upstream = self._query(
            "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}", cwd=repo_path
        )
        if upstream.returncode != 0:
            return None
        return upstream.stdout.strip() or None

    def branch_tracking_counts(self, repo_path: Path | str) -> tuple[int, int] | None:
        """Return ``(ahead, behind)`` counts against upstream for the current branch."""
        if self.upstream_ref(repo_path) is None:
            return None
        counts = self._run("rev-list", "--left-right", "--count", "HEAD...@{upstream}", cwd=repo_path)
        ahead_raw, behind_raw = counts.stdout.strip().split()
        return (int(ahead_raw), int(behind_raw))

    def local_only_commit_count(self, repo_path: Path | str, ref: str = "HEAD") -> int:
        """Count commits reachable from *ref* (``HEAD`` by default) that no remote-tracking ref holds.

        Read-only, and a sharper question than "is the branch ahead of its
        upstream": it is true of a branch with no upstream at all, and false
        of a detached HEAD parked on a commit the remote already has -- which
        is exactly what a submodule checkout looks like. ``0`` means every
        commit here can be fetched again.

        Returns ``0`` for a repository with no commits yet, since an unborn
        HEAD holds nothing to lose. A tag the remote also holds counts as published (TagPin).
        """
        counted = self._query("rev-list", "--count", ref, "--not", "--remotes", *RemoteTags.refs(self, repo_path), cwd=repo_path)
        if counted.returncode != 0:
            return 0
        raw = counted.stdout.strip()
        return int(raw) if raw.isdigit() else 0

    def commits_force_pull_would_drop(self, repo_path: Path | str, ref_name: str) -> int:
        """Commits only this repository holds that :meth:`force_pull` would leave on no branch.

        ``force_pull`` points the target branch at the remote's tip, and moves
        ``HEAD`` off wherever it was. Commits reachable from the target branch
        or from a detached ``HEAD`` that no remote-tracking ref holds would be left in
        the reflog alone; another checked-out branch keeps its own ref. Read-only. ``0`` means nothing would be lost.
        """
        target = ref_name
        dropped = self.local_only_commit_count(repo_path, f"refs/heads/{target}") if self.local_branch_exists(repo_path, target) else 0
        # A different checked-out *branch* keeps its own ref; only a detached HEAD is left on no branch.
        if self.current_branch(repo_path) is None:
            dropped += self.local_only_commit_count(repo_path, "HEAD")
        return dropped

    def upstream_configured(self, repo_path: Path | str) -> bool:
        """Return ``True`` when the current branch *names* an upstream.

        The other half of :meth:`has_upstream`, which asks whether the
        upstream **resolves**. The two answers differ exactly when a branch
        was pushed with ``-u`` into a repository whose fetch refspec does not
        map it: the configuration is written, the remote-tracking ref is not
        (see :meth:`ensure_fetch_refspec`). Telling them apart is what lets
        ``status`` say "never pushed" and "pushed, but unmeasurable" in
        different words instead of calling both ``unknown``.

        Reads ``branch.<current>.merge``, which is what ``git push -u`` and
        ``git branch --set-upstream-to`` write. A detached HEAD names no
        branch, so it names no upstream either: ``False``.
        """
        branch = self.current_branch(repo_path)
        if branch is None:
            return False
        return (
            self._query("config", "--get", f"branch.{branch}.merge", cwd=repo_path).returncode == 0
        )

    def has_upstream(self, repo_path: Path | str) -> bool:
        """Return ``True`` when the current branch has a *resolvable* upstream.

        True only when the remote-tracking ref exists, which is the question
        ``git rev-parse @{upstream}`` answers and the one a caller about to
        measure ahead/behind counts needs. :meth:`upstream_configured` asks
        the weaker question — whether the branch names one at all.
        """
        return self.upstream_ref(repo_path) is not None

    def _run(
        self,
        *args: str,
        cwd: Path | str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        command = " ".join([self.executable, *args])
        # subprocess raises a bare FileNotFoundError when cwd is gone, which
        # callers that degrade on GitSyncError never catch — a repository
        # deleted from under the loaded .gts crashed status instead of
        # showing an error row. Fail early, in this module's own error type.
        if cwd is not None and not Path(cwd).is_dir():
            raise self.error(f"Git command failed ({command}): no such directory '{cwd}'.")
        raw = subprocess.run(
            [self.executable, *args],
            cwd=str(cwd) if cwd is not None else None,
            capture_output=True,
            check=False,
            env=_non_interactive_git_env(),
        )
        # Same decoding policy as _query: an operation must fail with this
        # module's own error naming the command, never with a decoding
        # traceback from a non-UTF-8 path or a byte git echoed back.
        completed = subprocess.CompletedProcess(
            raw.args,
            raw.returncode,
            _decode_git_output(raw.stdout),
            _decode_git_output(raw.stderr),
        )
        if completed.returncode != 0:
            details = completed.stderr.strip() or completed.stdout.strip() or "unknown git error"
            raise self.error(f"Git command failed ({command}): {details}")
        return completed

    @staticmethod
    def _uses_file_transport(remote_url: str) -> bool:
        parsed = urlsplit(remote_url)
        if parsed.scheme == "file":
            return True
        drive_letter = len(parsed.scheme) == 1 and parsed.scheme.isalpha()
        if drive_letter and len(remote_url) >= 2 and remote_url[1] == ":":
            return True
        if parsed.scheme:
            return False
        return bool(remote_url) and not remote_url.startswith("git@")


__all__ = [
    "GitRunner",
    "GitRunnerProtocol",
    "MergeCheckResult",
    "ToolRun",
]
