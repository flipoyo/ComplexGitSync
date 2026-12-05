"""pin_verifier — a pinned project is checked against its release root before the install ends READY (MerkleCore 3.4).

Ring: 3
Contract: ``PinVerifier.verify`` takes every pin root of a freshly cloned tree (a pinned entry whose parent is not pinned,
    or is pinned to another tag), reads the root repository's annotated tag body, and checks that the commits the project
    now holds hash to its ``release_root``: the root a ``.gts`` recorded (``pinned_root``) when there is one, else the one
    the tag body carries. A mismatch is refused by name; a tag with no root installs with a warning (MR4); a verified
    root is set on ``WorkingRepo.pinned_root``. It reads Git and writes nothing to the disk.
Imports: git_repo, merkle, operating_space, tree
"""

from __future__ import annotations

import warnings
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from ..errors import GitSyncError
from ..git_repo.git_branch import targets_tag
from ..git_repo.git_repo import WorkingRepo
from ..merkle import MerkleError
from ..operating_space.operating_space import OperatingSpace
from ..tree.registry import RegistryTranslator
from ..tree.release_link import ReleaseLink
from .release_commands import ReleaseCommands

if TYPE_CHECKING:
    from ..tree.git_tree import WorkingGitTree
    from .client import ComplexGitSyncClient

Rows = Sequence[Mapping[str, Any]]


class PinVerifier:
    """The release root of every pinned project of a tree, checked against the commits it holds."""

    def __init__(self, client: ComplexGitSyncClient) -> None:
        self.client = client

    @staticmethod
    def rows(registry: WorkingGitTree) -> list[dict[str, Any]]:
        """The ``[[repo_state]]`` rows of the non-private repositories that hold a commit."""
        return [RegistryTranslator.repo_state_dict(registry, entry) for entry in PinVerifier._listed(registry)]

    @staticmethod
    def _listed(registry: WorkingGitTree) -> list[WorkingRepo]:
        """The entries a release lists: those holding a commit that are not effectively private."""
        return [entry for entry in registry.values() if entry.commit_sha and not entry.effective_private]

    def live_rows(self, registry: WorkingGitTree) -> list[dict[str, Any]]:
        """The same rows with a pinned entry at the commit its tag peels to, which is what a clone of the tag lands on."""
        rows = self.rows(registry)
        for row, entry in zip(rows, self._listed(registry), strict=True):
            if targets_tag(entry):
                row["commit_sha"] = self.client.git_runner.ref_sha(entry.absolute_path, f"refs/tags/{entry.pinned_tag}") or row["commit_sha"]
        return rows

    @staticmethod
    def pin_roots(registry: WorkingGitTree) -> list[WorkingRepo]:
        """The pin roots, the deepest first, so an inner project is verified before the one that holds it."""
        roots = []
        for entry in registry.values():
            parent = registry.repos.get(entry.parent_id) if entry.parent_id is not None else None
            if targets_tag(entry) and (parent is None or parent.pinned_tag != entry.pinned_tag):
                roots.append(entry)
        return sorted(roots, key=lambda entry: -len(entry.absolute_path.parts))

    def verify(self, registry: WorkingGitTree, recorded: Rows | None = None) -> None:
        """Check every pin root; refuse by name at the first that does not hold. *recorded* are the rows a ``.gts`` held before the clone."""
        for entry in self.pin_roots(registry):  # the rows are rebuilt each time: an inner project verified now collapses in the outer one
            self._check(registry, entry, self.live_rows(registry), recorded)

    def _body(self, entry: WorkingRepo) -> tuple[dict[str, Any], dict[str, Any]]:
        """The release table and State tables of the annotated tag *entry* is pinned to, ``({}, {})`` for any other tag."""
        runner, tag = self.client.git_runner, str(entry.pinned_tag)
        records = runner.tag_records(entry.absolute_path, tag)
        if not records:  # the clone left the tag object unread: ask the remote for it, and nothing else
            try:
                runner.fetch_tags(entry.absolute_path, tag, remote=entry.remote_name or "origin")
                records = runner.tag_records(entry.absolute_path, tag)
            except GitSyncError:
                records = []
        for _, kind, _, _, message in records:
            if kind == "tag":
                return ReleaseCommands.parse_release(message)
        return {}, {}

    def _check(self, registry: WorkingGitTree, entry: WorkingRepo, live: Rows, recorded: Rows | None) -> None:
        tag, name, kept = str(entry.pinned_tag), entry.name, entry.pinned_root
        table, state = self._body(entry)
        if not ReleaseLink.has_root(table):
            if kept:
                raise GitSyncError(f"{name} is pinned to the tag '{tag}', which carried a release root when this .gts recorded it and carries none now. Nothing was changed.")
            warnings.warn(
                f"{name} is pinned to the tag '{tag}', which carries no release root, so its commits are unverified: the tag was made before release roots existed, "
                "or by hand. Release it again with 'cgitsync release freeze' to give it one.",
                UserWarning,
                stacklevel=2,
            )
            return
        project = str(table.get("project", ""))
        if not project or not tag.startswith(f"{project}-") or table.get("tag", tag) != tag:
            raise GitSyncError(f"{name} is pinned to the tag '{tag}', whose body is a release of '{project}', not of this tag's own project. Nothing was installed for it.")
        place = RegistryTranslator.repo_state_dict(registry, entry)["absolute_path"]
        try:
            claimed = None
            if kept and recorded:  # decisive: what the .gts held before the clone, never the tag body
                claimed = ReleaseLink.components(recorded, place)
            elif not kept:
                claimed = ReleaseLink.components([row for row in state.get("repo_state", []) if not row.get("private")])
            problems = ReleaseLink.problems(OperatingSpace.id_of(project), ReleaseLink.table(kept) if kept else table, ReleaseLink.components(live, place), claimed)
        except MerkleError as error:
            problems = [str(error)]
        joined = "; ".join(problems)
        if kept and problems:
            raise GitSyncError(
                f"{name} is pinned to the tag '{tag}', whose commits no longer hash to the release root {kept[:12]} this .gts recorded ({joined}). "
                "The tag was moved or rewritten on its remote. Nothing was changed."
            )
        if problems:
            raise GitSyncError(
                f"{name} is pinned to the tag '{tag}', but its release root does not hold ({joined}). "
                "The tag may have been moved or rewritten on its remote. Nothing was installed for it."
            )
        entry.pinned_root = kept or str(table[ReleaseLink.ROOT_KEY])


__all__ = ["PinVerifier"]
