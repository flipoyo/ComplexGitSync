"""git_branch — the one owner of "which branch does this repository target?".

Ring: 0 (pure — no I/O, no clock, no environment)
Contract: given already-read declared fields (a ``.cgs``/``.gts`` repository
    mapping, or a live ``WorkingRepo``), return the branch or tag the
    repository targets together with the reason that branch was chosen.
    Decides nothing about the filesystem, the remote, or the tree's shape.
Imports: git_repo

The public statement of the rule this module implements is the user guide's section "The branch-naming
contract" (``docs/Text/user_guide.tex``); a change to the rule is a breaking change.

Why this module exists
----------------------
Three ``.cgs`` fields decide the branch a repository targets, and a fourth
the branch it falls back to when that target is missing on the remote:

    target:    repos[].default_branch -> project.default_branch -> DEFAULT_BRANCH ("main")
    fallback:  repos[].fallback_branch -> DEFAULT_BRANCH ("main")
               (private/local: repos[].fallback_branch -> repos[].default_branch)

Before this module, that chain was written out by hand in six places across five modules, and not one of them
read :data:`DEFAULT_BRANCH` — each spelled the literal ``"main"`` again and each stopped at a different link, so
changing the constant moved only one of them. ``CLAUDE.md`` already forbids a second repository-identifier parser
(``parse_repo_id`` is the only one); this module is that same rule applied to branches.

It is a **resolver, not a registry**. It holds no tree, no root and no
privacy state — ``git_tree.py`` owns those. Callers hand it the declared
fields and it hands back a :class:`BranchResolution`.

The public surface
------------------
    DEFAULT_BRANCH            The branch a ``.cgs`` that names none resolves to
    BranchSource              Which link of the chain supplied the answer
    BranchResolution          The answer: name, kind, source, and why
    apply_declared_defaults   Fill one entry's declared branch fields in place
    resolve_declared_ref      Target ref of one repository entry in a document
    resolve_entry_ref         Target ref of a live WorkingRepo
    private_local_branch      <project>_<branch> for a private/local repo,
                              ComplexGitSync_<project>[_<branch>] for a twin's memory
    is_twin_branch            Whether a branch is a twin's memory branch for a project
    behind_gate               Whether a repository takes <project>_<branch>: every one that is not private
                              (the root, which is on the bare branch, is ruled out by the tree)
    structural_name_problem   Why a new project or branch name may not be created, or None
    resolve_propagated_ref    Target ref under a tree-wide branch move (privacy)
    closed_branch_name        closed/<branch> — the name a closed branch is renamed to
    closed_branch_origin      The name a closed/<branch> was closed from, or None
    closeable                 Whether a branch may be closed (false for the project default)
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from .git_repo import RefKind

if TYPE_CHECKING:
    from collections.abc import Mapping, MutableMapping

    from .git_repo import WorkingRepo

#: The branch a ``.cgs`` resolves to when neither the repository entry nor
#: the ``[project]`` table names one. This is the *language* default, for
#: other people's files; every ``.cgs`` this repository owns states its own
#: ``project.default_branch`` explicitly instead (see ``install.cgs``).
DEFAULT_BRANCH = "main"


class BranchSource(StrEnum):
    """Which link of the fallback chain supplied a resolved branch."""

    TAG = "tag"
    """The entry declares a tag, so no branch was consulted at all."""

    REPO_BRANCH = "repo_branch"
    """``repos[].branch`` — an explicit per-repository branch."""

    REPO_DEFAULT = "repo_default"
    """``repos[].default_branch``."""

    PROJECT_DEFAULT = "project_default"
    """``project.default_branch`` — inherited by the repository."""

    BUILTIN_DEFAULT = "builtin_default"
    """:data:`DEFAULT_BRANCH` — nothing in the document named a branch."""

    PRIVATE_DISTANT = "private_distant"
    """The repository is shared with other projects, so a tree-wide branch
    move left it on its own branch."""

    PRIVATE_LOCAL = "private_local"
    """The repository holds this project's own settings in a shared
    repository, so a tree-wide branch move gave it a branch derived from the
    project's: ``<base>_<branch>``."""

    OBSERVED = "observed"
    """Read from the repository as it currently sits on disk."""

    ENTRY_RESOLVED = "entry_resolved"
    """The ref the entry last landed on (``resolved_ref_name``)."""

    ENTRY_TARGET = "entry_target"
    """The ref the entry aims at (``target_ref_name``)."""

    FALLBACK = "fallback"
    """The declared ``fallback_branch`` was used because the target branch
    was not available."""

    BEHIND_GATE = "behind_gate"
    """The repository is shared with other projects (a nested Parent, or
    ComplexGitSync mounted by this one), so it takes a branch of this
    project's: ``<project>_<branch>``."""

    PARENT_SCALE = "parent_scale"
    """Read-only under a nested Parent: named at that Parent's scale."""


_SOURCE_REASONS: dict[BranchSource, str] = {
    BranchSource.TAG: "entry declares a tag",
    BranchSource.REPO_BRANCH: "repository entry declares 'branch'",
    BranchSource.REPO_DEFAULT: "repository entry declares 'default_branch'",
    BranchSource.PROJECT_DEFAULT: "inherited from 'project.default_branch'",
    BranchSource.BUILTIN_DEFAULT: (
        f"no branch declared anywhere; fell back to the built-in default "
        f"'{DEFAULT_BRANCH}'"
    ),
    BranchSource.PRIVATE_DISTANT: "repository is private and read-only, so the branch move left it alone",
    BranchSource.PRIVATE_LOCAL: (
        "repository is private and writable, so it follows the project's branch "
        "on a branch derived from it"
    ),
    BranchSource.OBSERVED: "read from the repository on disk",
    BranchSource.ENTRY_RESOLVED: "the ref this repository last landed on",
    BranchSource.ENTRY_TARGET: "the ref this repository targets",
    BranchSource.FALLBACK: "target branch unavailable; used the declared fallback",
    BranchSource.BEHIND_GATE: "a repository other projects share takes a branch of this project's: <project>_<branch>",
    BranchSource.PARENT_SCALE: "read-only under a nested Parent, so it is named at that Parent's scale",
}


@dataclass(frozen=True, slots=True)
class BranchResolution:
    """One resolved ref, and the reason it was chosen.

    *kind* is ``None`` only when the caller asked to keep whatever kind the
    entry already carried — :func:`resolve_propagated_ref` does that for a
    private repository, which must not have its tag/branch kind rewritten by
    a tree-wide branch move.
    """

    name: str | None
    kind: RefKind | None
    source: BranchSource
    fallback_applied: bool = False
    declared: str | None = None
    """For a shared repository: the name D the rule started from, when the entry or an ancestor declared one (SharedMainBranch)."""

    @property
    def reason(self) -> str:
        """Why this ref was chosen, in one sentence fit for a log line."""
        return _SOURCE_REASONS[self.source]

    def apply_to(self, entry: WorkingRepo) -> None:
        """Record this resolution as *entry*'s target ref.

        Writes ``target_ref_name``, ``target_ref_kind`` (only when this
        resolution carries one) and the ``fallback_applied``/
        ``fallback_reason`` pair, so the reason a branch was chosen is
        recorded once here rather than recomputed at each reader.
        """
        entry.target_ref_name = self.name
        if self.kind is not None:
            entry.target_ref_kind = self.kind
        entry.fallback_applied = self.fallback_applied
        entry.fallback_reason = self.reason if self.fallback_applied else None

    @classmethod
    def from_landed_ref(
        cls,
        entry: WorkingRepo,
        landed_name: str,
        landed_kind: RefKind,
        *,
        requested_name: str | None = None,
    ) -> BranchResolution:
        """Describe the ref a repository actually landed on after a clone.

        *landed_name* is what the working tree ended up on; *requested_name*
        is the ref the clone asked for, used only when the entry declares no
        target of its own. A mismatch between the two means the declared
        ``fallback_branch`` (or the remote's own default) took over, which is
        what ``fallback_applied`` records.

        The comparison itself is pure — the caller does the Git work and
        reports the outcome here rather than this module reaching for a
        remote.
        """
        expected = entry.target_ref_name or requested_name or landed_name
        applied = landed_name != expected
        return cls(
            name=landed_name,
            kind=landed_kind,
            source=BranchSource.FALLBACK if applied else BranchSource.ENTRY_TARGET,
            fallback_applied=applied,
        )

    def fallback_detail(self, entry: WorkingRepo) -> str | None:
        """The long-form fallback message, naming both refs, or ``None``.

        Kept separate from :attr:`reason` because a log line wants the two
        branch names in it and a status table does not.
        """
        if not self.fallback_applied:
            return None
        return (
            f"branch '{entry.target_ref_name}' not found on remote; "
            f"cloned '{self.name}' instead"
        )


def apply_declared_defaults(repo: MutableMapping[str, Any], project_default: str, project_fallback: str | None = None) -> None:
    """Fill *repo*'s ``default_branch`` and ``fallback_branch`` in place.

    This is the *authoring-time* half of the chain, applied by
    :func:`ComplexGitSync.tree.cgs_format.normalize_cgs` so that a normalized
    document carries no implicit branch anywhere: after this runs, every
    repository entry states in full both the branch it targets and the
    branch it falls back to.

    ``default_branch`` defaults to *project_default* (itself defaulted to
    :data:`DEFAULT_BRANCH`), ``fallback_branch`` to *project_fallback* (the
    project's own, when its ``.cgs`` declares one) and then :data:`DEFAULT_BRANCH`, so
    target and fallback never collapse into one branch (FallbackMain). A
    private/local entry falls back to its own ``default_branch`` instead —
    never another project's ``main`` — and its real target is computed later
    from the *tree's* project, which a document cannot know, by
    :meth:`~ComplexGitSync.tree.git_tree_branch.GitTreeBranches.declare_targets`.
    """
    default_branch = str(repo.get("default_branch") or project_default or DEFAULT_BRANCH)
    repo["default_branch"] = default_branch
    private_local = repo.get("private") is True and repo.get("writable") is True
    repo["fallback_branch"] = str(
        repo.get("fallback_branch") or (default_branch if private_local else project_fallback or DEFAULT_BRANCH)
    )


def declared_private_local_mismatch(
    repo: Mapping[str, Any],
    *,
    project_name: str | None,
    project_default: str | None,
) -> str | None:
    """The branch a private/local entry should carry, when its declared one disagrees.

    ``None`` when the entry is not private/local, names no project to derive
    from, or carries either the derived branch or the document's own
    ``project.default_branch`` — the value normalisation gives an entry that
    names none, which must keep passing so a document survives being written
    out and read back. A private/local repository's branch is a function of
    the project (:func:`private_local_branch`), so any other typed value is a
    near-certain authoring error — a name copied from another project's file
    and never updated is how ``molonari.cgs`` went stale — and is reported
    rather than obeyed.
    """
    if not project_name or repo.get("private") is not True or repo.get("writable") is not True:
        return None
    declared = _as_optional_str(repo.get("default_branch"))
    expected = private_local_branch(project_name, project_default or DEFAULT_BRANCH)
    if declared is None or declared in {expected, project_default or DEFAULT_BRANCH}:
        return None
    return expected


def resolve_declared_ref(
    repo: Mapping[str, Any],
    *,
    document_default_branch: str | None,
) -> BranchResolution:
    """Resolve the ref one repository entry of a document targets.

    *repo* is a repository mapping straight out of a ``.cgs`` or ``.gts``
    document — not a :class:`~ComplexGitSync.git_repo.git_repo.WorkingRepo`. A tag
    wins outright; otherwise the branch chain runs
    ``default_branch`` → *document_default_branch* → :data:`DEFAULT_BRANCH`.
    ``branch`` is not a key of an entry any more: ``default_branch`` is the one.
    """
    tag = _as_optional_str(repo.get("tag"))
    if tag:
        return BranchResolution(name=tag, kind=RefKind.TAG, source=BranchSource.TAG)

    candidates = (
        (_as_optional_str(repo.get("default_branch")), BranchSource.REPO_DEFAULT),
        (_as_optional_str(document_default_branch), BranchSource.PROJECT_DEFAULT),
        (DEFAULT_BRANCH, BranchSource.BUILTIN_DEFAULT),
    )
    return _first_named(candidates, kind=RefKind.BRANCH)


def resolve_entry_ref(
    entry: WorkingRepo,
    *,
    observed_branch: str | None = None,
) -> BranchResolution:
    """Resolve the branch a live tree entry is on, or should be on.

    *observed_branch* is what Git reports for the working tree right now,
    when the caller has already read it; it wins, because a repository that
    is sitting on a branch is on that branch whatever the document says.
    Below it the chain runs ``resolved_ref_name`` → ``target_ref_name`` →
    ``default_branch`` → :data:`DEFAULT_BRANCH`.
    """
    candidates = (
        (_as_optional_str(observed_branch), BranchSource.OBSERVED),
        (_as_optional_str(entry.resolved_ref_name), BranchSource.ENTRY_RESOLVED),
        (_as_optional_str(entry.target_ref_name), BranchSource.ENTRY_TARGET),
        (_as_optional_str(entry.default_branch), BranchSource.REPO_DEFAULT),
        (DEFAULT_BRANCH, BranchSource.BUILTIN_DEFAULT),
    )
    return _first_named(candidates, kind=RefKind.BRANCH)


PRIVATE_LOCAL_SEPARATOR = "_"
"""Separates a private/local repository's base branch from the project's.

An underscore, not a hyphen: hyphens already occur inside branch names —
``multi-branch`` is itself hyphenated — so ``ComplexGitSync-multi-branch``
is ambiguous about where the base stops and ``ComplexGitSync_multi-branch``
is not. It is the only structural separator in a branch name: a project or
branch name created from here on holds ``-`` and never ``_``
(:func:`structural_name_problem`).
"""

TWIN_BRANCH_OWNER = "ComplexGitSync"
"""Who a twin's memory is filed under: ``ComplexGitSync_<project>`` (EnvConnect C8).

A standalone tree (``bootstrap``) is a twin of its project, run by a
ComplexGitSync outside it, and its memory belongs to ComplexGitSync, not to
the project: the nested tree keeps ``<project>``, the twin gets
``ComplexGitSync_<project>``, and the two never share a memory branch. The
one reading left ambiguous — ComplexGitSync's own branch ``<project>`` — is
prevented where a memory branch is created, which refuses a name that
already exists.
"""


def private_local_branch(project_name: str, project_branch: str, *, twin: bool = False, owner: str | None = None) -> str:
    """The branch a private/local repository uses for *project_branch*.

    The one place the naming rule lives::

        X == "main"   ->  <project_name>
        otherwise     ->  <project_name>_<X>

    *owner* is the nested Parent a repository belongs to, when it sits under one: its base is
    ``<owner>_<project_name>``, so it never meets the Project's own repository on one branch
    (IntegrityMount, D1). *twin* is that rule for a twin tree's memory, whose owner is
    ComplexGitSync (:data:`TWIN_BRANCH_OWNER`). The suffix rule is the same.

    The base is the **project's name**, not anything the entry declares:
    a private/local repository holds one project's settings, filed on a
    branch named after that project, and the suffix says which of the
    project's branches the settings belong to. Deriving it from the entry's
    current branch instead would compound — ``P_feature`` would become
    ``P_feature_other`` — and lose the project's name for good.

    ``main`` takes no suffix because it is the project's own main line: its
    settings branch is simply ``<project_name>``, which is what every tree
    already has. Nothing else in the codebase composes these two strings.
    """
    owner = TWIN_BRANCH_OWNER if twin else owner
    base = f"{owner}{PRIVATE_LOCAL_SEPARATOR}{project_name}" if owner else project_name
    if project_branch == DEFAULT_BRANCH:
        return base
    return f"{base}{PRIVATE_LOCAL_SEPARATOR}{project_branch}"


LEVEL_FALLBACK = "CGS-ALPHA"
"""The branch every repository of a level tree falls back to (LinkAtCGS §7.1, ``tree/named_cgs.py``)."""


def foreign_tool(entry: WorkingRepo, *, project_name: str | None) -> bool:
    """Whether *entry* is ComplexGitSync mounted as a tool of another project, so none of this tree's commands owns it."""
    return not entry.effective_private and entry.repo_name == TWIN_BRANCH_OWNER and project_name not in (None, TWIN_BRANCH_OWNER)


def behind_gate(entry: WorkingRepo) -> bool:
    """Whether *entry* takes ``<project>_<branch>``: every repository that is not private (RootBareBranch).

    Only the root is on the project's bare branch, and :meth:`GitTreeBranches.guest` has already ruled the
    root and a tag out. A library, a Parent and what a Parent declares are shared with other projects alike.
    """
    return not entry.effective_private


def _declared_pin(
    entry: WorkingRepo, *, project_name: str | None, tree_default: str | None, nested_default: str | None = None
) -> str | None:
    """The name E a ``.cgs`` types as ``default_branch`` on a shared entry, which is that entry's D (SharedMainBranch).

    A tag is never one (it wins outright elsewhere). Normalisation fills an untyped ``default_branch``
    with the default of the document that declares the entry: the tree's (*tree_default*), or its nested
    project's (*nested_default*, for a leaf a nested ``.cgs`` declares). Neither is a pin, and a name in
    ``<project>_...`` or the bare project name is the derived one written back by ``declare_targets``, so
    it is not either. A derived ``default_branch`` also means the tool owns this
    entry: the ref beside it is where the tree landed, a record, and never a pin (CheckoutBareTip CD1).
    """
    if entry.target_ref_kind is RefKind.TAG:
        return None
    typed = _as_optional_str(entry.default_branch)
    derived = typed is not None and project_name is not None and (typed == project_name or typed.startswith(f"{project_name}{PRIVATE_LOCAL_SEPARATOR}"))
    return None if typed is None or derived or typed in {tree_default, nested_default} else typed


def is_twin_branch(project_name: str, branch_name: str) -> bool:
    """Whether *branch_name* is a twin's memory branch for *project_name*.

    The inverse of :func:`private_local_branch` with ``twin=True``:
    ``ComplexGitSync_<project_name>`` itself, or that base followed by
    ``_<branch>``. This is how a tree already installed remembers that it is a
    twin: the branch its memory is on says so, and nothing else is stored.
    """
    base = private_local_branch(project_name, DEFAULT_BRANCH, twin=True)
    return branch_name == base or branch_name.startswith(f"{base}{PRIVATE_LOCAL_SEPARATOR}")


def structural_name_problem(name: str, *, what: str) -> str | None:
    """Why a new project or branch *name* may not be created, or ``None``.

    ``_`` is the only structural separator in a branch name, so a name created
    from here on holds ``-`` and never ``_``: then ``ComplexGitSync_P_X`` reads
    one way only, twin of ``P``, branch ``X``. *what* is ``"project"`` or
    ``"branch"``, for the message. Only creation asks: a name that already
    exists is never renamed and keeps working.
    """
    if PRIVATE_LOCAL_SEPARATOR in name:
        return (
            f"a {what} name may not contain '{PRIVATE_LOCAL_SEPARATOR}', which separates the parts of "
            f"a private branch name; use '-' instead ({name.replace(PRIVATE_LOCAL_SEPARATOR, '-')!r})"
        )
    return None


CLOSED_BRANCH_PREFIX = "closed/"
"""Marks a branch as closed: renamed, not deleted, its history untouched.

A ``/``, not :data:`PRIVATE_LOCAL_SEPARATOR`'s ``_`` — the two schemes name
different things (which project a private/local branch belongs to, versus
whether any branch is closed) and must never be mistaken for each other.
Git permits ``/`` freely in branch names, and ``git branch -a`` already
groups a prefix like this together the same way ``feature/*`` would.
"""


def closed_branch_name(branch_name: str) -> str:
    """The name a closed branch is renamed to: ``closed/<branch_name>``.

    Pure — computes a string, touches nothing. ``BranchOperation.close_branch``
    performs the actual rename, via ``git_runner.py``'s ``rename_branch``,
    ``push_ref_as``, and ``delete_remote_branch``
    (`main_1-1_BranchClosing_DevPlanTicket.md` §1). Closing is a rename, not
    a deletion: the commits stay exactly as reachable as before, under a
    name that says what happened to them.
    """
    return f"{CLOSED_BRANCH_PREFIX}{branch_name}"


def closed_branch_origin(branch_name: str) -> str | None:
    """The name *branch_name* was closed from, or ``None`` if it is not a closed branch.

    The inverse of :func:`closed_branch_name`; pure, and the only place the
    ``closed/`` prefix is read back.
    """
    if not branch_name.startswith(CLOSED_BRANCH_PREFIX):
        return None
    return branch_name.removeprefix(CLOSED_BRANCH_PREFIX) or None


ANCESTORS_BRANCH = "ancestors"
"""The project branch that keeps every history a closed branch alone held.

One per project (BranchAncestors, ruling 1), named in each repository by
the same rule as any project branch: ``ancestors`` in a project repository,
``<project>_ancestors`` in a private/local one. It is permanent: never
checked out, never closed, never deleted, and it only ever gains commits.
"""


def closeable(branch_name: str, *, project_default_branch: str) -> bool:
    """Whether *branch_name* may be closed at all.

    ``False`` for the project's own default branch: every fallback chain
    :func:`resolve_declared_ref` computes eventually lands on it, so
    closing it would leave nothing for a repository with no branch of its
    own to fall back to. ``False`` for :data:`ANCESTORS_BRANCH` too, which
    holds what every closed branch alone held. ``True`` for every other name.

    Says nothing about whether a repository is *currently* on
    *branch_name* — that is tree state, which ``git_tree_branch.py`` owns,
    not a fact this Ring-0 module can answer; ``BranchOperation.close_branch``
    checks it separately before acting on any repository.
    """
    return branch_name not in (project_default_branch, ANCESTORS_BRANCH)


def targets_tag(entry: WorkingRepo) -> bool:
    """True when *entry* is pinned to a tag (``pinned_tag`` set): typed in a .cgs, inherited, or read from a .gts."""
    return bool(entry.pinned_tag)


def resolve_propagated_ref(
    entry: WorkingRepo,
    ref_name: str,
    *,
    ref_kind: RefKind = RefKind.BRANCH,
    project_name: str | None = None,
    twin: bool = False,
    owner: str | None = None,
    guest: bool = False,
    pinnable: bool = False,
    tree_default: str | None = None,
    nested_default: str | None = None,
    inherited: str | None = None,
) -> BranchResolution:
    """Resolve what *entry* targets when the whole tree moves to *ref_name*.

    Three answers, and which one applies is decided by the two privacy flags
    together. A **tag** reaches every repository whatever they say, private or
    not, so a frozen release stays reproducible; branches stop at a private
    repository and tags do not, which is the whole meaning of the field.

    **The root** follows the move to *ref_name*, the only repository on the project's bare
    branch; **any other repository that is not private** (SharedMainBranch) is on ``main`` when its D is ``main``,
    and on ``<project_name>_<D>`` otherwise. D is the ``default_branch`` its entry types (E), else the D its
    ancestors pass down (*inherited*), else *ref_name*. A name is passed down, never a computed branch, so the
    project's name is applied once. ``main`` is shared by every project that mounts the repository.

    **private/distant** (``private``) — the repository is private to its
    owner. This project reads it and cannot commit to it, so nothing this
    project does may move it: it stays on its declared ``default_branch``.

    **private/local** (``private, writable``) — the repository holds this
    project's own settings, filed in a shared repository but on a branch
    nobody else reads, and this project *does* commit to it. It therefore
    needs somewhere to record settings per project branch, so it targets
    :func:`private_local_branch` of *project_name* and *ref_name*:
    ``<project_name>`` on ``main``, ``<project_name>_<ref_name>`` elsewhere.

    *project_name* is the tree's project, and only the private/local case
    needs it. Without it that case cannot be resolved at all, so it falls
    back to behaving like private/distant rather than guessing a name.
    *twin* is true only for a twin tree's memory (:data:`TWIN_BRANCH_OWNER`); *owner* names the
    nested Parent of a repository that sits under one (:func:`private_local_branch`). *guest* is
    :func:`behind_gate`'s answer. Its E is read by :func:`_declared_pin` (*pinnable*), against *tree_default*, or
    against *nested_default* for a leaf a nested ``.cgs`` declares; the returned ``declared`` is E or *inherited*.

    For any private entry the returned ``kind`` is ``None``: the move must not
    rewrite the kind of ref that entry already carries.
    """
    if ref_kind is RefKind.BRANCH and targets_tag(entry):  # a pinned tag: no branch move reaches it (TagPin F1)
        return BranchResolution(name=str(entry.pinned_tag), kind=RefKind.TAG, source=BranchSource.TAG)
    if entry.effective_private and ref_kind is RefKind.BRANCH:
        declared = _as_optional_str(entry.default_branch) or DEFAULT_BRANCH
        if entry.effective_writable and project_name:
            return BranchResolution(
                name=private_local_branch(project_name, ref_name, twin=twin, owner=owner),
                kind=None,
                source=BranchSource.PRIVATE_LOCAL,
            )
        return BranchResolution(name=declared, kind=None, source=BranchSource.PRIVATE_DISTANT)
    if guest and project_name and ref_kind is RefKind.BRANCH:
        pin = _declared_pin(entry, project_name=project_name, tree_default=tree_default, nested_default=nested_default) if pinnable else None
        d = pin or inherited or ref_name
        name = d if d == DEFAULT_BRANCH else private_local_branch(project_name, d)
        return BranchResolution(
            name=name, kind=ref_kind, source=BranchSource.REPO_DEFAULT if pin else BranchSource.BEHIND_GATE, declared=pin or inherited
        )
    source = BranchSource.TAG if ref_kind is RefKind.TAG else BranchSource.REPO_BRANCH
    return BranchResolution(name=ref_name, kind=ref_kind, source=source)


def _first_named(
    candidates: tuple[tuple[str | None, BranchSource], ...],
    *,
    kind: RefKind,
) -> BranchResolution:
    """Return the first non-empty candidate, tagged with where it came from."""
    for name, source in candidates:
        if name:
            return BranchResolution(name=name, kind=kind, source=source)
    # Unreachable: the caller always ends its chain with DEFAULT_BRANCH.
    return BranchResolution(
        name=DEFAULT_BRANCH, kind=kind, source=BranchSource.BUILTIN_DEFAULT
    )


def _as_optional_str(value: Any) -> str | None:
    """Normalize a document value to a non-empty string, or ``None``.

    A local copy rather than an import: ``git_tree.py``'s identical helper
    lives in Ring 1, and importing it here would be an upward import.
    """
    if value is None:
        return None
    text = str(value).strip()
    return text or None


__all__ = [
    "ANCESTORS_BRANCH",
    "LEVEL_FALLBACK",
    "TWIN_BRANCH_OWNER",
    "behind_gate",
    "foreign_tool",
    "private_local_branch",
    "is_twin_branch",
    "structural_name_problem",
    "DEFAULT_BRANCH",
    "BranchResolution",
    "BranchSource",
    "apply_declared_defaults",
    "closeable",
    "closed_branch_name",
    "closed_branch_origin",
    "declared_private_local_mismatch",
    "resolve_declared_ref",
    "resolve_entry_ref",
    "resolve_propagated_ref",
    "targets_tag",
]
