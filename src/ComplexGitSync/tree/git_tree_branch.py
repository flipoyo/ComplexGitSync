"""git_tree_branch — the tree's branch, and which branch each repository follows.

Ring: 2 (reads live branches through an injected GitRunner-shaped object,
    the same ring git_runner.py sits in)
Contract: given a WorkingGitTree — and a GitRunner, for anything that reads
    disk — answer which branch the tree is on, which branch a repository
    targets when the tree moves, which branch it is actually on, and where
    those two disagree. Holds no branch *rule* of its own.
Imports: errors, git_branch, git_repo, git_tree, memory, mount_guard, parent_scale

Why this module exists
----------------------
"Which branch is the tree on, which branch should each repository be on
under it, and which is it actually on" was computed independently in four
places: ``validate_branch_topology`` and ``_collect_branch_alignment_diagnostics``
in ``operations/``, ``_branch_incoherence`` in ``orchestre/``, and the
root read at the top of ``_restart_tree_common``. Each read the root's
branch, walked the tree, called
:func:`~ComplexGitSync.git_repo.git_branch.resolve_propagated_ref` with
:func:`tree_project_name`, and compared — and the three that answer the
same question disagreed about the corners: one returned early on a
detached root, one recorded it as a conflict kind, one skipped the
repository.

That is the shape that produced ``git_branch.py``, which fixed the *rule*
after six copies of the fallback chain. This module is the other half:

    git_branch.py   the **rule** — the fallback chain, ``RefKind``,
                    ``private_local_branch``, ``resolve_propagated_ref``.
                    Pure; holds no tree.
    this module     the **state** — a live tree, a runner, and what Git
                    says right now. Never restates the rule; it asks
                    ``git_branch.py`` for every answer it gives.

The public surface
------------------
    tree_project_name   The project a private/local branch is named after
    BranchDeviation     One repository not on the branch the tree says
    ProjectBranch       One branch of the project, and which repositories have it
    GitTreeBranches     The tree's branches: the root's, each repo's target,
                        each repo's observed branch, and the deviations
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..errors import GitSyncError
from ..git_repo.git_branch import (
    DEFAULT_BRANCH,
    BranchResolution,
    BranchSource,
    behind_gate,
    closed_branch_origin,
    is_twin_branch,
    resolve_propagated_ref,
    targets_tag,
)
from ..git_repo.git_repo import RefKind, RepoLifecycleState, RepoScope, WorkingRepo
from .git_tree import (
    ROOT_REPO_ID,
    WorkingGitTree,
    _as_optional_str,
    iter_tree,
    iter_tree_leaf_first,
)
from .memory.repository import MOUNT_PATH
from .mount_guard import MountGuard
from .parent_scale import ParentScale

if TYPE_CHECKING:
    from pathlib import Path

    from ..orchestre import GitRunner


def tree_project_name(tree: WorkingGitTree) -> str | None:
    """The project's name, which is what a private/local branch is named after.

    ``GitTree.project_name``, the one source of it. ``None`` for a tree with
    no root, where the private/local rule cannot apply anyway.
    """
    return _as_optional_str(tree.project_name)


@dataclass(frozen=True, slots=True)
class BranchDeviation:
    """One repository that is not on the branch the tree says it should be.

    Data, not a message: the three callers that report deviations word them
    differently on purpose — a status warning, a blocking preflight
    diagnostic, and a topology conflict record — and only the comparison is
    shared.
    """

    repo: WorkingRepo
    expected: str
    observed: str


@dataclass(frozen=True, slots=True)
class ProjectBranch:
    """One branch of the project: a branch of its root, and who else has it.

    *name* is the branch as the project knows it, so a closed branch
    (`closed/<name>`) appears under its original name with *closed* set.
    *missing* names the repositories that follow the project and hold no
    branch for it, locally or on origin; *uncloned* those not on disk yet.
    *following* counts the cloned repositories that do hold it.
    """

    name: str
    local: bool
    on_origin: bool
    closed: bool
    current: bool
    following: int
    missing: tuple[str, ...]
    uncloned: tuple[str, ...]


class GitTreeBranches:
    """The branches of one :class:`~ComplexGitSync.tree.git_tree.WorkingGitTree`.

    Built around two questions that were previously asked separately by
    everyone who needed them:

    * **What branch is the tree on?** :attr:`tree_branch` — the root
      repository's. It is the branch ``checkout`` sets, the one private/local
      names are derived from, and the one a split tree is measured against.
    * **What should this repository be on under it?** :meth:`target`, which
      is :func:`~ComplexGitSync.git_repo.git_branch.resolve_propagated_ref` with this
      tree's project name filled in.

    *git_runner* is only needed for what reads disk (:meth:`observed`,
    :attr:`tree_branch`, :meth:`deviations`). A caller that is merely
    computing targets — ``propagate_global_branch`` is the case — may build
    an instance from the tree alone.

    **One pass, one instance.** Observed branches are read once per
    repository and cached, which is what lets ``status`` ask for the whole
    table and the split-tree warning while running one ``git`` call per
    repository instead of two. The cache makes an instance a *snapshot*: an
    instance held across a checkout or a pull is stale, so build a new one
    afterwards or call :meth:`refresh`.
    """

    __slots__ = ("_git_runner", "_observed", "_project_name", "_tree")

    def __init__(self, tree: WorkingGitTree, git_runner: GitRunner | None = None) -> None:
        self._tree = tree
        self._git_runner = git_runner
        self._project_name = tree_project_name(tree)
        self._observed: dict[Path, str | None] = {}

    @property
    def project_name(self) -> str | None:
        """The project a private/local repository's branch is named after."""
        return self._project_name

    @property
    def root(self) -> WorkingRepo | None:
        """The tree's root entry, or ``None`` for a tree that has none."""
        return self._tree.repos.get(ROOT_REPO_ID)

    @property
    def tree_branch(self) -> str | None:
        """The branch the tree is on — the root's — or ``None``.

        ``None`` covers three situations the caller may care to tell apart:
        the tree has no root, the root is on a detached ``HEAD``
        (:attr:`is_detached`), or Git could not be asked. Nothing can be
        propagated in any of them, which is why they share a value here.
        """
        root = self.root
        if root is None:
            return None
        try:
            return self.observed(root)
        except GitSyncError:
            return None

    @property
    def level(self) -> str | None:
        """The branch private and guest branches derive from: :attr:`tree_branch`, or (:meth:`level_of`)."""
        return self.level_of(self.tree_branch)

    def level_of(self, branch: str | None) -> str | None:
        """*branch*, or the root's recorded target while the root waits on its fallback (BehindGate, Q3).

        A root that fell back (``fallback_applied``) to its ``fallback_branch`` or ``main`` is waiting
        for its own branch, not on a new one: deriving from the fallback would create branches the next
        install abandons. ``checkout`` clears the flag, so a branch moved to on purpose is taken as it is.
        """
        root = self.root
        wanted = _as_optional_str(root.target_ref_name) if root is not None else None
        waiting = root is not None and root.fallback_applied and root.target_ref_kind is not RefKind.TAG
        if waiting and branch is not None and wanted not in (None, branch) and branch in (root.fallback_branch, DEFAULT_BRANCH):
            return wanted
        return branch

    def guest(self, repo: WorkingRepo) -> bool:
        """Whether *repo* is shared with other projects, so it is on ``<project>_<branch>`` (:func:`git_branch.behind_gate`).

        Every repository that is not private, in every tree (RootBareBranch): only the root is on the
        project's bare branch. What it follows is a tag only where the move is to one (:func:`resolve_propagated_ref`).
        """
        root = self.root
        return root is not None and repo is not root and behind_gate(repo)

    @property
    def is_detached(self) -> bool:
        """True when the root exists, Git answered, and it is on no branch."""
        root = self.root
        if root is None:
            return False
        try:
            return self.observed(root) is None
        except GitSyncError:
            return False

    def target(
        self,
        repo: WorkingRepo,
        ref_name: str,
        *,
        ref_kind: RefKind = RefKind.BRANCH,
        level: str | None = None,
    ) -> BranchResolution:
        """What *repo* targets when the tree moves to *ref_name* (a derived repository: to *level*, if given).

        A thin pass to :func:`~ComplexGitSync.git_repo.git_branch.resolve_propagated_ref`
        with this tree's project name filled in — the privacy rule itself
        stays there. This is the one place the two are paired, so no caller
        has to remember that a private/local repository needs the project's
        name to resolve at all. A twin tree's memory, and what it nests
        (``.self-history``), is filed under ComplexGitSync
        (:attr:`WorkingGitTree.memory_twin`); no other repository ever is.
        """
        if ref_kind is RefKind.BRANCH and (scale := ParentScale.of(self._tree, repo)) is not None:
            return ParentScale.resolve(self._tree, repo, scale)  # read-only under a nested Parent: its scale, never the tree's (ParentScaleBranch)
        twin = self._tree.memory_twin and self.in_memory(repo)
        # A nested Parent's own private repository is filed under <Parent>_<Project> (IntegrityMount).
        owner = None if twin else MountGuard.owner(self._tree, repo)
        guest = self.guest(repo)
        if level and (guest or (repo.effective_private and repo.effective_writable)):
            ref_name = level
        return resolve_propagated_ref(
            repo, ref_name, ref_kind=ref_kind, project_name=self._project_name, twin=twin, owner=owner, guest=guest,
            pinnable=guest,
            tree_default=self.root.default_branch if self.root is not None else None,
            nested_default=self._nested_default(repo, owner),
            inherited=self._inherited(repo, ref_name, level) if guest else None,
        )

    def _nested_default(self, repo: WorkingRepo, owner: str | None) -> str | None:
        """The ``default_branch`` the nested ``.cgs`` that declared *repo* fills in, so that it is not read as typed (E)."""
        return MountGuard.spec_default_branch(repo.source_cgs_path) if owner is not None else None

    def _inherited(self, repo: WorkingRepo, ref_name: str, level: str | None) -> str | None:
        """The D a shared repository inherits: the nearest ancestor that declares one, or ``None`` (SharedMainBranch).

        Only a name is passed down, never a computed branch, so ``<project>_`` is applied once. The walk
        follows ``parent_id`` up to the root, once per entry, so a cycle left in the registry cannot loop.
        """
        seen: set[str] = set()
        parent_id = repo.parent_id
        while parent_id is not None and parent_id in self._tree.repos and parent_id not in seen:
            seen.add(parent_id)
            parent = self._tree.repos[parent_id]
            if parent is self.root:
                return None
            if self.guest(parent):
                declared = self.target(parent, ref_name, level=level).declared
                if declared:
                    return declared
            parent_id = parent.parent_id
        return None

    def in_memory(self, repo: WorkingRepo) -> bool:
        """Whether *repo* is the tree's memory or a repository it nests (``.self-history``)."""
        memory = self.memory
        return memory is not None and repo.absolute_path is not None and (
            repo is memory or repo.absolute_path.is_relative_to(memory.absolute_path)
        )

    @property
    def memory(self) -> WorkingRepo | None:
        """The tree's own memory, mounted at the root's ``.cgitsync/.memory``, or ``None``.

        A memory a nested project mounts inside its own directory is that
        project's, not this tree's, and is never a twin's.
        """
        root = self.root
        if root is None or root.absolute_path is None:
            return None
        mount = root.absolute_path / MOUNT_PATH
        return next((repo for repo in self._tree.values() if repo is not root and repo.absolute_path == mount), None)

    def settle_memory_twin(self) -> bool:
        """Read back whether this tree is a twin, from the branch its memory is on.

        Decided once, at install; afterwards the memory's branch is the record, whichever
        ComplexGitSync runs next: the one Git has checked out, else the State's, and on the
        fallback base the State's target (MemoryMount). An uncloned memory gets its twin target.
        """
        memory = self.memory
        if memory is None or self._project_name is None:
            return self._tree.memory_twin
        branch = None
        if self._git_runner is not None and (memory.absolute_path / ".git").exists():
            try:
                branch = self.observed(memory)
            except GitSyncError:
                pass
        branch = branch or _as_optional_str(memory.current_ref_name) or _as_optional_str(memory.resolved_ref_name)
        if branch == (memory.fallback_branch or DEFAULT_BRANCH):
            branch = _as_optional_str(memory.target_ref_name) or branch
        if branch and is_twin_branch(self._project_name, branch):
            self._tree.memory_twin = True
            self.declare_targets()
        return self._tree.memory_twin

    def declare_targets(self) -> None:
        """Give every private/local repository the branch it targets *now*.

        Both ``target_ref_name`` and ``default_branch`` take it: for a
        private/local repository they are one fact, computed from the tree,
        and a nested ``.cgs``'s own default (its own project's) is not it.

        A ``.cgs`` says which branch a repository is on; for a private/local
        one that answer is a function of the tree (its project and the branch
        the tree is on), not something the entry can know — least of all an
        entry read from a nested ``.cgs`` that names a project of its own.
        Run after privacy has propagated, so the rule is asked of the
        *effective* flags, and with the root's declared branch, since nothing
        is checked out yet at load time. Everything else is left exactly as
        declared, and a tag is never rewritten.
        """
        root = self.root
        if root is None or self._project_name is None:
            return
        tree_ref = _as_optional_str(root.target_ref_name) or DEFAULT_BRANCH
        for repo in self._tree.values():
            if (
                repo is root
                or targets_tag(repo)
                or repo.repo_lifecycle_state is not RepoLifecycleState.DECLARED
            ):
                continue
            scale = ParentScale.of(self._tree, repo)
            if scale is not None:
                repo.scale_project = scale.project  # recorded in the .gts: the commit is the truth (ParentScaleBranch)
            if scale is not None or (repo.effective_private and repo.effective_writable) or self.guest(repo):
                resolution = self.target(repo, tree_ref)
                repo.target_ref_name = resolution.name
                if resolution.source is not BranchSource.REPO_DEFAULT and not (scale and resolution.declared):  # a typed default_branch stays as typed (E)
                    repo.default_branch = resolution.name

    def settle_recorded_tags(self) -> tuple[str, ...]:
        """Record the branch Git has checked out where a State recorded a tag.

        The ``freeze-release`` before ReleaseTags wrote its tag into every
        repository's current, resolved and target ref without checking it
        out, so a State it recorded says the tree is on the tag while Git has
        every repository on its branch. Read back, that sent the next
        ``push`` to the tag. Git wins (ReleaseTags D4): such a repository is
        recorded on its branch from here on. The State file itself is never
        rewritten. A detached repository really is on its tag and is left as
        it is, as is one not cloned yet. Only the old freeze's signature is
        settled — the root's target recorded as a tag, which that freeze wrote
        into every repository — so a ``.cgs`` that pins one repository to a
        tag keeps its pin.

        Returns the names of the repositories it settled.
        """
        root = self.root
        if root is None or root.target_ref_kind is not RefKind.TAG:
            return ()
        settled: list[str] = []
        for repo in iter_tree(self._tree):
            if RefKind.TAG not in (repo.current_ref_kind, repo.resolved_ref_kind):
                continue
            if not (repo.absolute_path / ".git").exists():
                continue
            try:
                branch = self.observed(repo)
            except GitSyncError:
                continue
            if branch is None:
                continue
            recorded_tag = repo.resolved_ref_name or repo.current_ref_name
            if repo.target_ref_kind is RefKind.TAG and repo.target_ref_name == recorded_tag:
                repo.target_ref_kind, repo.target_ref_name = RefKind.BRANCH, branch
            repo.current_ref_kind = repo.resolved_ref_kind = RefKind.BRANCH
            repo.current_ref_name = repo.resolved_ref_name = branch
            settled.append(repo.name)
        return tuple(settled)

    def expected(self, repo: WorkingRepo) -> str | None:
        """The branch *repo* should be on right now, or ``None`` if unmeasurable.

        ``None`` when :attr:`tree_branch` is ``None``: with nothing to
        propagate from, no repository is on the wrong branch.
        """
        tree_branch = self.tree_branch
        if tree_branch is None:
            return None
        return self.target(repo, tree_branch, level=self.level_of(tree_branch)).name

    def observed(self, repo: WorkingRepo) -> str | None:
        """The branch Git says *repo* is on, or ``None`` for a detached ``HEAD``.

        Read once per repository and cached. Raises
        :exc:`~ComplexGitSync.errors.GitSyncError` the way the runner does —
        a repository Git cannot answer for is not the same as one on no
        branch, and the callers that must block on the first do so.
        """
        path = repo.absolute_path
        if path not in self._observed:
            self._observed[path] = self._runner().current_branch(path)
        return self._observed[path]

    def deviations(
        self,
        *,
        scope: RepoScope = RepoScope.ALL,
        ignore_unreadable: bool = False,
    ) -> tuple[BranchDeviation, ...]:
        """Every repository in *scope* that is not on the branch it should be.

        Leaf-first, like every other tree-wide sweep. A detached repository
        is not a deviation here — it is reported in its own right by the
        detached-head checks — and neither is anything at all when
        :attr:`tree_branch` is ``None``, since there is then nothing to
        measure against.

        *ignore_unreadable* decides what an unanswerable repository means.
        A report (``status``) skips it and describes the rest; a gate
        (preflight) lets the error out, because refusing to block on a
        repository Git could not read would defeat the point of asking.
        """
        tree_branch = self.tree_branch
        if tree_branch is None:
            return ()
        level = self.level_of(tree_branch)
        found: list[BranchDeviation] = []
        for repo in iter_tree_leaf_first(self._tree, scope):
            try:
                current = self.observed(repo)
            except GitSyncError:
                if ignore_unreadable:
                    continue
                raise
            if current is None:
                continue
            expected = self.target(repo, tree_branch, level=level).name
            waiting = getattr(repo, "scale_project", None) and repo.fallback_applied and current in (repo.fallback_branch, DEFAULT_BRANCH)  # a line its Parent lacks
            if current != expected and not waiting:
                found.append(
                    BranchDeviation(repo=repo, expected=expected, observed=current)
                )
        return tuple(found)

    def project_branches(
        self, *, scope: RepoScope = RepoScope.ALL
    ) -> tuple[ProjectBranch, ...]:
        """Every branch of the project, live ones first, each with its coverage.

        A project branch is a branch of the root, local or on origin as of
        the last fetch (no network). Coverage asks `target` what each
        repository would be on under that branch, so the privacy rule stays
        in `git_branch.py`; a private/distant repository, which never
        follows the project, and a tag-pinned one are not counted.
        """
        root = self.root
        if root is None:
            return ()
        runner = self._runner()
        local = set(runner.local_branches(root.absolute_path))
        origin = set(runner.remote_tracking_branches(root.absolute_path))
        current = self.tree_branch
        followers = [
            repo
            for repo in iter_tree(self._tree, scope)
            if repo.target_ref_kind is not RefKind.TAG
            and not (repo.effective_private and not repo.effective_writable)
        ]
        held: dict[Path, set[str]] = {}
        uncloned: list[str] = []
        for repo in followers:
            if repo.absolute_path.is_dir():
                held[repo.absolute_path] = set(runner.local_branches(repo.absolute_path)) | set(
                    runner.remote_tracking_branches(repo.absolute_path)
                )
            else:
                uncloned.append(repo.name)
        found: list[ProjectBranch] = []
        for branch in sorted(local | origin):
            original = closed_branch_origin(branch)
            closed = original is not None
            name = original if original is not None else branch
            missing: list[str] = []
            following = 0
            if not closed:
                for repo in followers:
                    if repo.absolute_path not in held:
                        continue
                    if self.target(repo, name).name in held[repo.absolute_path]:
                        following += 1
                    else:
                        missing.append(repo.name)
            found.append(
                ProjectBranch(
                    name=name,
                    local=branch in local,
                    on_origin=branch in origin,
                    closed=closed,
                    current=not closed and branch == current,
                    following=following,
                    missing=tuple(missing),
                    uncloned=() if closed else tuple(uncloned),
                )
            )
        return tuple(sorted(found, key=lambda b: (b.closed, b.name)))

    def refresh(self) -> None:
        """Forget every observed branch, so the next read asks Git again."""
        self._observed.clear()

    def _runner(self) -> GitRunner:
        if self._git_runner is None:
            raise ValueError(
                "GitTreeBranches was built without a GitRunner, so it can only "
                "compute targets; reading a live branch needs one."
            )
        return self._git_runner


__all__ = [
    "BranchDeviation",
    "GitTreeBranches",
    "ProjectBranch",
    "tree_project_name",
]
