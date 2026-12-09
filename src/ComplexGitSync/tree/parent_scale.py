"""parent_scale — what a tree only reads under a nested Parent is named at that Parent's scale (ParentScaleBranch).

Ring: 2 (reads the tree and the Parent's nested ``.cgs``: no subprocess, no file written)
Contract: given a WorkingGitTree and an entry, name the nearest scale Parent above it (a nested
    Parent this tree reads and does not write, that no tag pins), and resolve the entry as the
    Parent's own nested install would: ``resolve_propagated_ref`` called once more with the
    Parent's project, its bare branch, its root and the privacy its own spec declares. Holds no
    branch rule of its own, and never touches the live entry.
Imports: git_branch, git_repo, git_tree, mount_guard

What is read at the Parent's scale, and never the tree's: the privacy of each entry (the
``propagate_privacy`` step run from the Parent as a non-private root, over its declared flags),
the owner (the nested Parent a private repository is filed under, ``None`` at the scale Parent),
and the D passed down (the nearest ancestor below the scale Parent that declares one). A twin is
never read here: a Parent's memory sits on the Parent's project branch.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from ..git_repo.git_branch import (
    DEFAULT_BRANCH,
    BranchResolution,
    BranchSource,
    behind_gate,
    resolve_propagated_ref,
    targets_tag,
)
from ..git_repo.git_repo import RefKind, WorkingRepo
from .git_tree import ROOT_REPO_ID, WorkingGitTree, propagated_flags
from .mount_guard import MountGuard


@dataclass(frozen=True, slots=True)
class ScaleParent:
    """A nested Parent the tree reads: its repo_id, the project its own ``.cgs`` names, and the bare branch it is read on."""

    repo_id: str
    project: str
    branch: str


class ParentScale:
    """Finds an entry's nearest scale Parent and resolves the entry at that Parent's scale."""

    @staticmethod
    def of(tree: WorkingGitTree, entry: WorkingRepo) -> ScaleParent | None:
        """The nearest scale Parent strictly above *entry*, or ``None``; a Parent is never in its own subtree."""
        if entry.repo_id == ROOT_REPO_ID or targets_tag(entry):
            return None
        seen: set[str] = set()
        parent_id = entry.parent_id
        while parent_id is not None and parent_id in tree.repos and parent_id not in seen:
            seen.add(parent_id)
            parent = tree.repos[parent_id]
            if MountGuard.is_scale_parent(tree, parent):
                project = MountGuard.spec_project(parent.source_cgs_path)
                return ScaleParent(parent.repo_id, project or "", ParentScale._branch(tree, parent))
            parent_id = parent.parent_id
        return None

    @staticmethod
    def resolve(tree: WorkingGitTree, entry: WorkingRepo, scale: ScaleParent) -> BranchResolution:
        """What *entry* targets at *scale*: ``resolve_propagated_ref`` as the Parent's own install calls it."""
        parent = tree.repos[scale.repo_id]
        chain = ParentScale._chain(tree, entry, scale.repo_id)
        flags: list[tuple[bool, bool]] = []
        up = (False, True)  # the Parent is a non-private root of its own install
        for member in chain:
            up = propagated_flags((member.private, member.writable), up)
            flags.append(up)
        view = replace(entry, propagated_private=up[0], propagated_writable=up[1])
        guest = behind_gate(view)
        inherited = None
        for i in (range(len(chain) - 2, -1, -1) if guest else ()):  # the nearest ancestor below the Parent that declares a D
            if behind_gate(replace(chain[i], propagated_private=flags[i][0], propagated_writable=flags[i][1])):
                inherited = ParentScale.resolve(tree, chain[i], scale).declared
                if inherited:
                    break
        resolution = resolve_propagated_ref(
            view,
            scale.branch,
            ref_kind=RefKind.BRANCH,
            project_name=scale.project,
            twin=False,
            owner=ParentScale._owner(parent, chain, flags),
            guest=guest,
            pinnable=guest,
            tree_default=MountGuard.spec_default_branch(parent.source_cgs_path),
            nested_default=MountGuard.spec_default_branch(entry.source_cgs_path),
            inherited=inherited,
        )
        return replace(resolution, source=BranchSource.PARENT_SCALE)

    @staticmethod
    def _branch(tree: WorkingGitTree, parent: WorkingRepo) -> str:
        """The bare branch *parent* is read on: its declared default, or the D its own outer scale gives it (never a derived name)."""
        outer = ParentScale.of(tree, parent)
        if outer is None:
            return str(parent.default_branch or DEFAULT_BRANCH)
        return ParentScale.resolve(tree, parent, outer).declared or outer.branch

    @staticmethod
    def _chain(tree: WorkingGitTree, entry: WorkingRepo, scale_id: str) -> list[WorkingRepo]:
        """The entries from just below the scale Parent down to *entry*, root-first."""
        chain, seen, member = [entry], {entry.repo_id}, entry
        while member.parent_id is not None and member.parent_id != scale_id and member.parent_id in tree.repos:
            member = tree.repos[member.parent_id]
            if member.repo_id in seen:
                break
            seen.add(member.repo_id)
            chain.insert(0, member)
        return chain

    @staticmethod
    def _owner(parent: WorkingRepo, chain: list[WorkingRepo], flags: list[tuple[bool, bool]]) -> str | None:
        """The nested Parent the last of *chain* is filed under, as ``MountGuard.owner`` reads it, with the scale Parent as root."""
        index = len(chain) - 1
        while index > 0:
            spec, above = chain[index].source_cgs_path, chain[index - 1]
            held = above.source_cgs_path
            if spec is None or spec == parent.source_cgs_path or held is None:
                return None
            if not (held == spec or held.is_relative_to(above.absolute_path)):
                return None
            if not flags[index - 1][0]:
                return above.name
            index -= 1
        return None


__all__ = ["ParentScale", "ScaleParent"]
