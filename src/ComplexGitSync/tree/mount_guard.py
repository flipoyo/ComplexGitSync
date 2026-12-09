"""mount_guard — the `.gts` refuses a requested mount that would break the GitTree.

Ring: 1 (reads the registry and a Parent's nested ``.cgs``: no subprocess, no file written)
Contract: a `.cgs`, and each nested `.cgs`, is a request for mounts; the GitTree
    is what the tree is. This class answers the questions a denial asks of the
    registry: which repository a mount names, how far from the trunk it sits,
    whether a path already holds another repository (denial 1, which discovery
    applies), and which nested Parent a private repository belongs to, which is
    what keeps two such mounts on two branches, and which repositories are themselves
    such a Parent (or declared by one), so the tree puts them on ``<project>_<branch>``.
    Denials 2 and 3 need the branch
    a repository would be on, so ``mount_denial`` (ring 2) applies them.
Imports: cgs_format, git_branch, git_repo, git_tree

The three denials (owner, IntegrityMount §3). **Integrity is one repository on one
branch, once**, under one schema-1 key:

1. a different repository at a path the tree already uses;
2. a repository the tree already holds **on the same branch**, at another path;
3. two leaves on one ``relative_path`` (the schema-1 key), even on distinct branches.

The request farther from the trunk loses; at one distance, the one discovered later. A mount
already in the tree is never displaced: when a holder is cloned late (it was missing on an
earlier pass), its request meets a deeper mount that was kept before, and the later request
is the one denied.
A denial is never written to the `.gts`: the client prints it and writes it to the
run log (D3). The State keeps schema 1 and its shape.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..git_repo.git_branch import targets_tag
from ..git_repo.git_repo import RefKind, WorkingRepo
from .cgs_format import CgsDocument
from .git_tree import ROOT_REPO_ID, WorkingGitTree

_PROJECT_OF_SPEC: dict[tuple[Path, int], str | None] = {}


class MountGuard:
    """Which nested requests the GitTree refuses, and whose branch a nested private repository is on."""

    @staticmethod
    def identity(provider: Any, group: Any, owner: Any, name: Any) -> tuple[str, ...]:
        """The repository a mount names, case-insensitively: its host, group, owner and name, never its branch."""
        return tuple(str(part or "").lower() for part in (getattr(provider, "value", provider) or "github", group, owner, name))

    @staticmethod
    def identity_of(entry: WorkingRepo) -> tuple[str, ...]:
        return MountGuard.identity(entry.gitprovider, entry.group_name, entry.project_owner_name, entry.repo_name or entry.project_name)

    @staticmethod
    def identity_declared(repo: dict[str, Any]) -> tuple[str, ...]:
        """The repository a ``[[repos]]`` table of a ``.cgs`` asks for."""
        return MountGuard.identity(repo.get("gitprovider"), repo.get("group_name"), repo.get("project_owner_name"), repo.get("repo_name") or repo.get("project_name"))

    @staticmethod
    def depth(registry: WorkingGitTree, entry: WorkingRepo) -> int:
        """How many mounts lie between *entry* and the trunk: the root is 0."""
        steps = 0
        while entry.parent_id is not None and entry.parent_id in registry.repos:
            entry, steps = registry.repos[entry.parent_id], steps + 1
        return steps

    @staticmethod
    def owner(registry: WorkingGitTree, entry: WorkingRepo) -> str | None:
        """The nested Parent *entry* belongs to, or ``None`` for one the Project declared.

        Read from the tree, never from *entry*'s own ``source_cgs_path``, which promotion
        overwrites with the entry's own nested spec. An entry whose spec is the root's (or
        none) was declared by the Project. Otherwise it was declared by its parent P when P
        holds a nested spec in its own directory, or shares *entry*'s spec: the Parent is P
        when P is a project repository, and P's own Parent when P is private (the memory's
        ``.self-history`` follows its memory). The root names no Parent.
        """
        root = registry.repos.get(ROOT_REPO_ID)
        spec, parent = entry.source_cgs_path, registry.repos.get(entry.parent_id) if entry.parent_id else None
        if spec is None or root is None or spec == root.source_cgs_path or parent is None or parent is root:
            return None
        held = parent.source_cgs_path
        if held is not None and (held == spec or held.is_relative_to(parent.absolute_path)):
            return MountGuard.owner(registry, parent) if parent.effective_private else parent.name
        return None

    @staticmethod
    def is_parent(registry: WorkingGitTree, entry: WorkingRepo) -> bool:
        """Whether *entry* is a nested Parent: a project of its own, mounted in this tree (ParentBranch, Q2).

        Not the root, not private, and holding a nested ``.cgs`` that discovery read in its own directory and
        whose project is not the tree's: the same project split across repositories keeps the project's
        branch. ``nested_config = "disabled"`` is never read, so such a repository stays a plain leaf.
        """
        spec, root = entry.source_cgs_path, registry.repos.get(ROOT_REPO_ID)
        if root is None or entry is root or entry.effective_private or entry.target_ref_kind is RefKind.TAG:
            return False
        if spec is None or spec == root.source_cgs_path or not spec.is_relative_to(entry.absolute_path):
            return False
        name = MountGuard.spec_project(spec)
        return name is not None and name != registry.project_name

    @staticmethod
    def is_scale_parent(registry: WorkingGitTree, entry: WorkingRepo) -> bool:
        """Whether *entry* is a nested Parent this tree only reads, so its subtree is read at its scale (ParentScaleBranch).

        :meth:`is_parent` with the private exclusion lifted, for a repository this tree does not write
        (``effective_private`` and not ``effective_writable``) and that no tag pins (``targets_tag``).
        """
        spec, root = entry.source_cgs_path, registry.repos.get(ROOT_REPO_ID)
        if root is None or entry is root or targets_tag(entry) or not (entry.effective_private and not entry.effective_writable):
            return False
        if spec is None or spec == root.source_cgs_path or not spec.is_relative_to(entry.absolute_path):
            return False
        name = MountGuard.spec_project(spec)
        return name is not None and name != registry.project_name

    @staticmethod
    def spec_default_branch(spec: Path | None) -> str | None:
        """The ``default_branch`` a ``.cgs`` fills into every entry that types none; ``None`` for one that cannot be read."""
        if spec is None:
            return None
        try:
            return CgsDocument.from_toml(spec).default_branch
        except Exception:  # an unreadable spec fills nothing; discovery reports it
            return None

    @staticmethod
    def spec_project(spec: Path) -> str | None:
        """The project a ``.cgs`` names, read once per file state; ``None`` for one that cannot be read."""
        try:
            key = (spec, spec.stat().st_mtime_ns)
        except OSError:
            return None
        if key not in _PROJECT_OF_SPEC:
            try:
                _PROJECT_OF_SPEC[key] = CgsDocument.from_toml(spec).project_name
            except Exception:  # an unreadable spec makes no Parent; discovery reports it
                _PROJECT_OF_SPEC[key] = None
        return _PROJECT_OF_SPEC[key]

    @staticmethod
    def clash(registry: WorkingGitTree, path: Path, repo: dict[str, Any]) -> str | None:
        """Denial 1: why a request for *path* is refused, or ``None`` when the same repository is already there."""
        held = next((e for e in registry.values() if e.absolute_path == path), None)
        if held is None or MountGuard.identity_of(held) == MountGuard.identity_declared(repo):
            return None
        return f"{repo.get('repo_name') or repo.get('project_name')} asked for {path}, where {held.name} is already mounted"


__all__ = ["MountGuard"]
