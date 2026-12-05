"""push — Push, tag and release across the tree, leaf-first.

Ring: 2
Contract: Push, tag and release across the tree, leaf-first.
Imports: address_guard, data_command, data_guard, errors, git_repo, git_tree, orchestre, outcome, partial_failure, preflight, push_outcome, restart
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from ...errors import GitSyncError
from ...git_repo.git_branch import targets_tag
from ...git_repo.git_repo import (
    AccessProtocol,
    RefKind,
    RepoScope,
    WorkingRepo,
)
from ..data_command import DataCommand
from ..git_tree import (
    ROOT_REPO_ID,
    WorkingGitTree,
    iter_tree_leaf_first,
)

if TYPE_CHECKING:
    from ...orchestre import GitRunner

from .address_guard import AddressGuard
from .data_guard import DataGuard
from .encryption_guard import EncryptionGuard
from .outcome import RepoOutcome
from .partial_failure import TreeSweep
from .preflight import Preflight
from .push_outcome import PushNotComplete, PushOutcome
from .restart import RestartOperation
from .stray_repository_guard import StrayRepositoryGuard


class PushOperation:
    """Push, tag and release across the tree, leaf-first."""

    @staticmethod
    def push_tree(
        tree: WorkingGitTree,
        git_runner: GitRunner,
        *,
        force_access_protocol: AccessProtocol | None = None,
        scope: RepoScope = RepoScope.PROJECT,
        data: DataGuard | None = None,
    ) -> tuple[PushOutcome, ...]:
        """Push all repos to their remotes, leaf-first.

        Requires a ``READY`` tree (:exc:`~.errors.TreeNotReadyError` otherwise).

        The remote and branch used for each push are taken from
        ``repo.remote_name`` (defaulting to ``"origin"``) and
        ``repo.resolved_ref_name`` — unless that names a tag, which is never
        pushed: the checked-out branch is pushed instead, and a repository
        detached on a tag is refused before any push (ReleaseTags WP4).

        *force_access_protocol* rewrites each remote first (``--force-protocol``).

        With *data*, each data repository in scope that is not an input has
        its data published, and the remote verified to hold it, before its
        refs; one that fails either keeps its refs unpushed. A pointer naming data found nowhere refuses the whole push
        before any repository moves; the changed-data check is the caller's.

        Returns one :class:`PushOutcome` per planned repository; ``acted`` is
        true only when the remote-tracking ref moved. Every repository is
        tried: a ``GitSyncError`` (data included) ends as its ``failed``
        outcome, a recorded branch not checked out is ``skipped``, and then
        :exc:`PushNotComplete` carries every outcome (D6).
        """
        Preflight.assert_ready(tree)
        Preflight.run_preflight_checks(
            tree,
            git_runner,
            require_clean=False,
            operation_name="push",
            scope=scope,
        )
        EncryptionGuard.assert_encrypted(tree, git_runner, operation_name="push", scope=scope)
        # Every repository's branch is decided before any is pushed, so a
        # refusal leaves the whole tree unpushed.
        every = list(iter_tree_leaf_first(tree, scope))
        repos = [r for r in every if not targets_tag(r)]  # a tagged entry is not pushed, and has no branch to push (TagPin)
        refs = {r.repo_id: PushOperation._branch_to_push(r, git_runner) if r in repos else (None, None) for r in every}
        AddressGuard.assert_no_address(tree, git_runner, operation_name="push", scope=scope, refs=refs)
        if data is not None:
            data.assert_pushable(tree, scope=scope)

        def push_one(repo: WorkingRepo) -> PushOutcome:
            remote = repo.remote_name or "origin"
            current_branch, ref_name = refs[repo.repo_id]
            target = f"{remote}/{ref_name}" if ref_name else remote
            made = {"repo_id": repo.repo_id, "branch": ref_name, "remote": remote}
            if ref_name is not None and current_branch is not None and current_branch != ref_name:
                why = f"recorded branch '{ref_name}' is not the checked-out branch '{current_branch}'"
                return PushOutcome(name=repo.name, detail=why, result="skipped", reason=why, **made)
            try:
                RestartOperation.rewrite_remote_if_forced(git_runner, repo, remote, force_access_protocol)
                # Before the push: ``push -u`` needs the refspec to map the branch.
                RestartOperation.repair_fetch_refspec(git_runner, repo, remote)
                set_upstream = ref_name is not None and not git_runner.has_upstream(repo.absolute_path)
                tracking = f"refs/remotes/{remote}/{ref_name}"
                # Read before pushing: the remote moved only if this ref differs afterwards.
                before = git_runner.ref_sha(repo.absolute_path, tracking) if ref_name else None
                ahead = Preflight.commits_ahead_of_upstream(git_runner, repo)
                if data is not None and repo.data is not None and not data.is_input(repo):
                    # The data first: a pointer never reaches the Git remote ahead of what it names.
                    data.publish(repo, DataCommand.PUSH, ref_name or "HEAD")
                    data.verify(repo, DataCommand.PUSH, ref_name or "HEAD")
                git_runner.push(repo.absolute_path, remote=remote, ref_name=ref_name, set_upstream=set_upstream)
                after = git_runner.ref_sha(repo.absolute_path, tracking) if ref_name else None
            except GitSyncError as exc:
                return PushOutcome(name=repo.name, detail=str(exc), result="failed", reason=str(exc), **made)
            repo.commit_sha = git_runner.rev_parse_head(repo.absolute_path)
            if before is not None and before == after:
                return PushOutcome(name=repo.name, detail=f"{target} already up to date", result="up-to-date", **made)
            note = " (upstream set)" if set_upstream else f" (+{ahead})" if ahead else ""
            return PushOutcome(name=repo.name, detail=target + note, result="pushed", **made)

        outcomes = tuple(push_one(repo) for repo in repos)
        tree.recompute_tree_state()
        if any(o.result in ("skipped", "failed") for o in outcomes):
            raise PushNotComplete.of(outcomes, repos)
        return outcomes

    @staticmethod
    def _branch_to_push(repo: WorkingRepo, git_runner: GitRunner) -> tuple[str | None, str | None]:
        """``(current branch, ref to push)`` for *repo*; never a tag.

        The recorded ref wins when it is a branch — ``push`` has always pushed
        what the tree recorded. A recorded *tag* is what the old
        ``freeze-release`` wrote into every repository it released
        (ReleaseTags R1): pushing it sent nothing and reported success. The
        branch Git has checked out is pushed instead; with none, there is no
        branch to push and the repository is refused by name.
        """
        current_branch = git_runner.current_branch(repo.absolute_path)
        recorded = repo.resolved_ref_name
        recorded_is_tag = repo.resolved_ref_kind is RefKind.TAG or (
            recorded is not None
            and recorded != current_branch
            and not git_runner.local_branch_exists(repo.absolute_path, recorded)
            and git_runner.tag_exists(repo.absolute_path, recorded)
        )
        if recorded and not recorded_is_tag:
            return current_branch, recorded
        if current_branch is None:
            raise GitSyncError(
                f"push refused; no repository was pushed: {repo.name} is detached at "
                f"{recorded or 'a commit'}, so there is no branch to push. "
                "Check out a branch first (cgitsync checkout <branch>)."
            )
        return current_branch, current_branch

    @staticmethod
    def tag_tree(
        tree: WorkingGitTree,
        git_runner: GitRunner,
        tag_name: str,
        *,
        scope: RepoScope = RepoScope.WRITABLE,
    ) -> None:
        """Create and push *tag_name* across the tree, leaf-first.

        Tagging moves no ``HEAD``, so it changes no repository's recorded ref:
        every repository stays on the branch it was on, and only its commit is
        re-read (ReleaseTags D1). Writing the tag in as the current ref made
        the next ``push`` push the tag instead of the branch.
        """
        Preflight.assert_ready(tree)
        Preflight.run_preflight_checks(
            tree,
            git_runner,
            tag_name=tag_name,
            require_clean=True,
            operation_name="tag",
            # The same scope the loop below uses: a read-only configuration repo
            # is not tagged, so its state cannot block this.
            scope=scope,
        )
        AddressGuard.assert_no_address(tree, git_runner, operation_name="tag", scope=scope)  # a tag pushes commits too
        # WRITABLE, not ALL: a tag is created *and pushed* in the same step, and
        # a read-only configuration repo is one this project may not push to.
        # Reproducibility does not suffer -- the .gts snapshot records every
        # repo's exact commit_sha, read-only ones included, so the tree is
        # rebuilt from the snapshot rather than from tags.
        def tag_one(repo: WorkingRepo) -> RepoOutcome:
            # Preflight let through only a tag that already points at HEAD (an earlier
            # run of this same command): it is kept, and pushed again, which is a no-op.
            held = git_runner.tag_exists(repo.absolute_path, tag_name)
            if not held:
                git_runner.create_tag(repo.absolute_path, tag_name)
            git_runner.push(repo.absolute_path, remote=repo.remote_name or "origin", ref_name=tag_name)
            repo.commit_sha = git_runner.rev_parse_head(repo.absolute_path)
            return RepoOutcome(name=repo.name, acted=not held, detail=f"{tag_name} already tagged" if held else tag_name)

        TreeSweep.run("tag", list(iter_tree_leaf_first(tree, scope)), tag_one, retry=f"cgitsync tag {tag_name}")
        tree.recompute_tree_state()

    @staticmethod
    def freeze_release_tree(
        tree: WorkingGitTree,
        git_runner: GitRunner,
        tag_name: str,
        *,
        message: str | None = None,
        stage_all: bool = True,
        scope: RepoScope = RepoScope.WRITABLE,
        root_tag_message: Callable[[], str] | None = None,
        unpushed: frozenset[str] = frozenset(),
    ) -> None:
        """Freeze a release by committing, tagging, and pushing leaf-first.

        *scope* defaults to every repository this project may write, which is
        what the bare command has always frozen. ``--private`` narrows it to
        the writable configuration repositories, so a settings branch can be
        frozen on its own without freezing the project with it.

        Like :meth:`tag_tree`, it changes no repository's recorded ref: the
        tree stays on its branches, and the release is named by the tag and
        by the ledger's ``release`` row (ReleaseTags D1). When this step's own
        commit made a new commit, the branch is pushed with the tag, so the
        remote branch is never left behind the release it carries (R5).

        *unpushed* names, by ``repo_id``, the repositories
        :meth:`commit_release` found holding commits their remote lacks, whose
        branch this step still has to push.

        With *root_tag_message* (``release freeze``), the root is tagged last,
        once every commit is final, with an annotated tag whose message the
        callable writes: it reads the commits this loop recorded, and tagging
        moves none of them (ReleaseCommand D2).
        """
        PushOperation._prepare_release(tree, git_runner, tag_name, stage_all=stage_all, scope=scope)
        commit_message = message or f"freeze release {tag_name}"

        # The default is WRITABLE for the same reason as tag_tree: this commits,
        # tags *and* pushes, none of which this project may do to a read-only
        # configuration repo. Their exact SHAs are still recorded in the
        # snapshot this freeze writes.
        def freeze_one(repo: WorkingRepo) -> RepoOutcome:
            if stage_all:
                git_runner.stage_all(repo.absolute_path)
            fresh = git_runner.has_staged_changes(repo.absolute_path)
            if fresh:
                git_runner.commit(repo.absolute_path, commit_message)
            committed = fresh or repo.repo_id in unpushed
            annotated_root = root_tag_message is not None and repo.repo_id == ROOT_REPO_ID
            # A tag already at HEAD is an earlier run of this same release, cut short:
            # kept and pushed again. Preflight refused any tag that points elsewhere.
            held = not annotated_root and git_runner.tag_exists(repo.absolute_path, tag_name)
            if not annotated_root and not held:
                git_runner.create_tag(repo.absolute_path, tag_name)
            remote = repo.remote_name or "origin"
            if committed:
                branch = git_runner.current_branch(repo.absolute_path)
                if branch is not None:
                    RestartOperation.repair_fetch_refspec(git_runner, repo, remote)
                    git_runner.push(
                        repo.absolute_path,
                        remote=remote,
                        ref_name=branch,
                        set_upstream=not git_runner.has_upstream(repo.absolute_path),
                    )
            if not annotated_root:
                git_runner.push(repo.absolute_path, remote=remote, ref_name=tag_name)
            repo.commit_sha = git_runner.rev_parse_head(repo.absolute_path)
            if annotated_root:
                # The root is last, so every commit it names is final; its tag is what
                # says the release is complete.
                tree.recompute_tree_state()
                git_runner.create_annotated_tag(repo.absolute_path, tag_name, root_tag_message())
                git_runner.push(repo.absolute_path, remote=remote, ref_name=tag_name)
            return RepoOutcome(name=repo.name, acted=committed or not held, detail=f"{tag_name} already tagged" if held else tag_name)

        TreeSweep.run("freeze release", list(iter_tree_leaf_first(tree, scope)), freeze_one, retry="cgitsync release freeze")
        tree.recompute_tree_state()

    @staticmethod
    def commit_release(
        tree: WorkingGitTree,
        git_runner: GitRunner,
        tag_name: str,
        *,
        message: str | None = None,
        stage_all: bool = True,
        scope: RepoScope = RepoScope.WRITABLE,
    ) -> frozenset[str]:
        """Make every commit a release will hold, locally; the ``repo_id`` of each branch still to push.

        Those are the branches holding commits their remote lacks, whether this
        run made them or an earlier one that stopped before pushing: a resumed
        release never tags a commit and leaves its branch behind.

        ``release freeze`` runs it on a tree that holds data, so that data is
        published and verified on the final commits while nothing has been
        tagged or pushed (DataRoundTrip RD8). It runs the same checks as
        :meth:`freeze_release_tree` first.
        """
        PushOperation._prepare_release(tree, git_runner, tag_name, stage_all=stage_all, scope=scope)
        commit_message = message or f"freeze release {tag_name}"

        def commit_one(repo: WorkingRepo) -> RepoOutcome:
            if not git_runner.has_staged_changes(repo.absolute_path):
                return RepoOutcome(name=repo.name, acted=False, detail="nothing to commit")
            git_runner.commit(repo.absolute_path, commit_message)
            repo.commit_sha = git_runner.rev_parse_head(repo.absolute_path)
            return RepoOutcome(name=repo.name, acted=True, detail=repo.commit_sha)

        repos = list(iter_tree_leaf_first(tree, scope))
        TreeSweep.run("freeze release", repos, commit_one, retry="cgitsync release freeze")
        tree.recompute_tree_state()
        return frozenset(repo.repo_id for repo in repos if PushOperation._holds_unpushed(repo, git_runner))

    @staticmethod
    def _holds_unpushed(repo: WorkingRepo, git_runner: GitRunner) -> bool:
        """Whether *repo*'s branch has commits its upstream, or with none every branch of its remote, lacks."""
        if git_runner.current_branch(repo.absolute_path) is None:
            return False
        ahead = Preflight.commits_ahead_of_upstream(git_runner, repo)
        if ahead is not None:
            return ahead > 0
        remote = repo.remote_name or "origin"
        lacked = git_runner._query(
            "rev-list", "--max-count=1", "HEAD", "--not", f"--remotes={remote}", cwd=repo.absolute_path)
        return lacked.returncode != 0 or bool(lacked.stdout.strip())

    @staticmethod
    def _prepare_release(
        tree: WorkingGitTree, git_runner: GitRunner, tag_name: str, *, stage_all: bool, scope: RepoScope,
    ) -> None:
        """What a release checks and stages before its first commit."""
        Preflight.assert_ready(tree)
        Preflight.run_preflight_checks(
            tree,
            git_runner,
            tag_name=tag_name,
            require_clean=False,
            operation_name="freeze_release",
            scope=scope,
        )
        StrayRepositoryGuard.assert_no_stray_repository(tree, git_runner, operation_name="freeze_release", scope=scope, staging=stage_all)
        if stage_all:
            for repo in iter_tree_leaf_first(tree, scope):
                git_runner.stage_all(repo.absolute_path)
        EncryptionGuard.assert_encrypted(tree, git_runner, operation_name="freeze_release", scope=scope)
        AddressGuard.assert_no_address(tree, git_runner, operation_name="freeze_release", scope=scope)


__all__ = [
    "PushOperation",
]
