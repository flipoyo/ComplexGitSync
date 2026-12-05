"""release_link — the link between a release tag's body and its release root (MerkleCore.md section 3).

Ring: 0 (pure — no Git, no file)
Contract: ``ReleaseLink`` turns ``[[repo_state]]``-shaped rows into the components of a release root, writes and reads the
    two keys a release tag body gains (``release_schema``, ``release_root``), and says in exact words why a body and the
    commits a tree holds do not agree. A nested project (a pin root carrying ``pinned_root``) is one component.
Imports: merkle
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ..merkle import MerkleError, MerkleRoot

__all__ = ["ReleaseLink"]

_TREE = "$CGSTREE"


class ReleaseLink:
    """The keys of a release tag's body, its components, and the problems between them."""

    SCHEMA_KEY = "release_schema"
    ROOT_KEY = "release_root"
    NO_ROOT = "carries no release root"

    @staticmethod
    def table(release_root: str) -> dict[str, Any]:
        """The two keys ``release freeze`` adds to ``[cgitsync_release]``."""
        return {ReleaseLink.SCHEMA_KEY: MerkleRoot.RELEASE_SCHEMA, ReleaseLink.ROOT_KEY: release_root}

    @staticmethod
    def has_root(table: Mapping[str, Any]) -> bool:
        """Whether *table* holds a ``release_root`` key."""
        return ReleaseLink.ROOT_KEY in table

    @staticmethod
    def short(table: Mapping[str, Any]) -> str:
        """The first 12 hex of the table's root, ``""`` with none: ``release list``'s cell."""
        return str(table[ReleaseLink.ROOT_KEY])[:12] if ReleaseLink.has_root(table) else ""

    @staticmethod
    def _place(row: Mapping[str, Any], root: str) -> str | None:
        """The row's path under *root* (``.`` for *root* itself), or ``None`` when it lies elsewhere."""
        path = row.get("absolute_path")
        if not isinstance(path, str) or not (path == _TREE or path.startswith(_TREE + "/")):
            raise MerkleError(f"{row.get('name')!r} is outside the tree and has no place in a release root")
        if path == root:
            return "."
        if root == _TREE:
            return path[len(_TREE) + 1 :]
        return path[len(root) + 1 :] if path.startswith(root + "/") else None

    @staticmethod
    def components(rows: Sequence[Mapping[str, Any]], root: str = _TREE) -> list[tuple[str, str]]:
        """The ``(path, value)`` components of *rows* at or under *root*; the outermost pin roots collapse their subtree."""
        placed = [(place, row) for row in rows if (place := ReleaseLink._place(row, root)) is not None]
        pins = sorted(place for place, row in placed if place != "." and row.get("pinned_root"))
        outer: list[str] = []
        for place in pins:
            if not any(place.startswith(kept + "/") or kept == "." for kept in outer):
                outer.append(place)
        result: list[tuple[str, str]] = []
        for place, row in placed:
            if any(place.startswith(kept + "/") for kept in outer):
                continue
            if place in outer:
                result.append((place, MerkleRoot.nested_value(str(row["pinned_root"]))))
                continue
            if not row.get("commit_sha"):
                raise MerkleError(f"{row.get('name')!r} has no commit, so it has no place in a release root")
            result.append((place, str(row["commit_sha"])))
        return result

    @staticmethod
    def _twelve(value: str) -> str:
        prefix = MerkleRoot.NESTED_PREFIX
        return prefix + value[len(prefix) :][:12] if value.startswith(prefix) else value[:12]

    @staticmethod
    def problems(
        os_id: str,
        table: Mapping[str, Any],
        components: Sequence[tuple[str, str]],
        claimed: Sequence[tuple[str, str]] | None = None,
    ) -> list[str]:
        """Why *table* does not hold for *components* (the live ones) and *claimed* (the body's own); ``[]`` when it does."""
        if not ReleaseLink.has_root(table):
            return [ReleaseLink.NO_ROOT]
        version = table.get(ReleaseLink.SCHEMA_KEY)
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            return [f"{ReleaseLink.SCHEMA_KEY} {version!r} is not a release schema"]
        if version > MerkleRoot.RELEASE_SCHEMA:
            return [f"{ReleaseLink.SCHEMA_KEY} {version} is newer than this build reads ({MerkleRoot.RELEASE_SCHEMA}): upgrade ComplexGitSync"]
        root = table[ReleaseLink.ROOT_KEY]
        if not isinstance(root, str) or len(root) != 64 or any(char not in "0123456789abcdef" for char in root):
            return [f"{ReleaseLink.ROOT_KEY} {root!r} is not a 64-digit hex digest"]
        if claimed is None:
            if MerkleRoot.release_root(os_id, components) != root:
                return [f"the commits held do not hash to the release root {root[:12]}"]
            return []
        if MerkleRoot.release_root(os_id, claimed) != root:
            return ["the release root does not hash the commits the release itself lists: the tag body was edited"]
        named, live = dict(claimed), dict(components)
        lines = []
        for path in sorted(named.keys() | live.keys()):
            if path not in live:
                lines.append(f"{path}: the release lists a repository the tree does not hold")
            elif path not in named:
                lines.append(f"{path}: the tree holds a repository the release does not list")
            elif named[path] != live[path]:
                lines.append(f"{path}: the release names {ReleaseLink._twelve(named[path])} and the repository holds {ReleaseLink._twelve(live[path])}")
        return lines
