"""merge_target — what to tell a user whose ``merge --into`` target is not a local branch.

Ring: 2
Contract: decide and word the refusals of ``merge --into`` about its target: a target typed with its remote's prefix, a
    target the remote has and this clone does not, and a memory that has no branch to follow the project on; reads refs,
    writes nothing, creates no branch.
Imports: errors, git_tree_branch, git_repo

**Why its own module.** ``merge_into_status`` decides, and this says what to do about it; the decision and its words
had grown past the size ``merge.py`` is held to (MergeIntoLocalTarget).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from ...errors import GitSyncError
from ..git_tree_branch import GitTreeBranches

if TYPE_CHECKING:
    from ...git_repo.git_repo import WorkingRepo
    from ...orchestre import GitRunner
    from ..git_tree import WorkingGitTree

__all__ = ["MergeTarget"]


class MergeTarget:
    """The words of a ``merge --into`` refusal about its target."""

    @staticmethod
    def held(
        repo: WorkingRepo, git_runner: GitRunner, typed: str, target: str, derive: Callable[[str], str], remote: str
    ) -> tuple[str, str] | None:
        """``(status, hint)`` when *target* cannot be merged into here, else ``None``.

        ``no-target``: no such branch, local or remote; the hint says what to type when *typed* is a known branch
        behind its remote's prefix (``origin/main`` for ``main``), and is empty otherwise. A branch name may hold ``/``
        itself (``closed/memory-dev``), so nothing is cut from a name on a guess.
        ``no-local-target``: only the remote has it; the hint is the ``git`` command that creates it, offline.
        """
        path = repo.absolute_path
        if git_runner.local_branch_exists(path, target):
            return None
        if git_runner.remote_tracking_branch_exists(path, target, remote=remote):
            return "no-local-target", f"git -C {path} branch {target} {remote}/{target}"
        rest = typed[len(remote) + 1:] if typed.startswith(f"{remote}/") else ""
        known = bool(rest) and git_runner.branch_known(path, derive(rest), remote=remote)
        return "no-target", (f"--into takes a project branch: type {rest!r}, not {typed!r}" if known else "")

    @staticmethod
    def stranded_memory(
        repo: WorkingRepo, git_runner: GitRunner, tree: WorkingGitTree, source_branch: str, source: str, target: str
    ) -> str:
        """Why the tree's memory, which has no branch *source*, cannot follow the project onto *target*; ``""`` when it can.

        Only the memory (and the repository it nests) is asked: it is the one repository a merge must not leave
        behind, since the next ``push`` refuses a memory on another branch than the tree's. A memory already on the
        target, or waiting on its fallback base, is not stranded (TwinMemoryMerge, D3).
        """
        current = git_runner.current_branch(repo.absolute_path)
        if not GitTreeBranches(tree).in_memory(repo) or current in (target, repo.fallback_branch):
            return ""
        return f"its memory has no branch {source!r}; 'cgitsync memory branch --project-branch {source_branch}' creates it"

    @staticmethod
    def opens(target_branch: str, plans: list, tree: WorkingGitTree, git_runner: GitRunner) -> str:
        """The one command that opens *target_branch* in every repository, or ``""`` (MergeIntoOpenLine).

        The tree can open it when the root holds it, locally, as a remote-tracking ref, or on its remote
        (one read-only ``ls-remote``, on this refusal path only): a root with no such branch is a name
        nobody made, as likely a typing mistake as a new branch, and is not offered this way.
        """
        root = GitTreeBranches(tree).root
        plan = next((p for p in plans if root is not None and p.name == root.name), None)
        held = plan is not None and plan.status != "no-target"
        if plan is not None and not held:
            url = git_runner.remote_get_url(root.absolute_path, root.remote_name or "origin")
            try:
                held = bool(url) and git_runner.remote_branch_sha(url, plan.target) is not None
            except GitSyncError:
                held = False  # offline: no answer is not a yes
        return f"Run 'cgitsync branch create {target_branch}' to open it in every repository, then run this again. " if held else ""

    @staticmethod
    def refuse(target_branch: str, plans: list, tree: WorkingGitTree, git_runner: GitRunner) -> None:
        """Raise the one refusal for every plan whose target is missing or only the remote's; nothing otherwise."""
        opens = MergeTarget.opens(target_branch, plans, tree, git_runner)
        missing = [plan for plan in plans if plan.status == "no-target"]
        if missing:
            named = "; ".join(f"{plan.name}: no branch {plan.target!r}" + (f" ({plan.hint})" if plan.hint else "") for plan in missing)
            raise GitSyncError(
                f"merge --into {target_branch}: refused, and nothing was changed. {named}. "
                + (opens or "Create the branch where the work is, then run this again. ")
                + "This command never creates its own target, because a branch that is not there is as "
                "likely to be a typing mistake as a new branch."
            )
        stranded = [plan for plan in plans if plan.status == "memory-cannot-follow"]
        if stranded:
            named = "; ".join(f"{plan.name}: {plan.hint}" for plan in stranded)
            raise GitSyncError(
                f"merge --into {target_branch}: refused, and nothing was changed. The memory cannot follow the project: "
                f"{named}. Merging now would leave it on its old branch, and the next push would refuse the split."
            )
        remote_only = [plan for plan in plans if plan.status == "no-local-target"]
        if remote_only:
            commands = "\n".join(f"  {plan.hint}    ({plan.name})" for plan in remote_only)
            raise GitSyncError(
                f"merge --into {target_branch}: refused, and nothing was changed. {len(remote_only)} "
                f"repositor{'y has' if len(remote_only) == 1 else 'ies have'} no local branch for the target, only the "
                f"remote's. {opens}Or create each one from the remote, then run this again:\n{commands}\n"
                "This command never creates its own target."
            )
