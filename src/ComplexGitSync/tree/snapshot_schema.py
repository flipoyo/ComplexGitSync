"""snapshot_schema — which ``.gts`` schema this build reads, and what it refuses by name.

Ring: 0 (pure)
Contract: given a snapshot's ``document`` and a stored sync state, accept what this
    build knows and raise ``UnsupportedSnapshotFormatError`` naming what it does not.
Imports: errors, git_repo

The version lives in ``document``, outside the State's hash; a document without it is ``1.1``.
"""

from __future__ import annotations

from typing import Protocol

from ..errors import UnsupportedSnapshotFormatError
from ..git_repo.git_repo import SyncState


class _Reader(Protocol):
    def read(self, path: str, default: object = None) -> object: ...


class SnapshotSchema:
    """The ``.gts`` schema versions and sync states this build reads."""

    CURRENT = "1.3"
    UNVERSIONED = "1.1"

    @staticmethod
    def _key(version: str) -> tuple[int, ...]:
        try:
            return tuple(int(part) for part in version.split("."))
        except ValueError:
            return (0,)

    @staticmethod
    def check(document: _Reader) -> None:
        """Refuse, by name, a snapshot written under a schema newer than this build reads."""
        declared = document.read("document.schema_version")
        version = declared if isinstance(declared, str) and declared else SnapshotSchema.UNVERSIONED
        if SnapshotSchema._key(version) > SnapshotSchema._key(SnapshotSchema.CURRENT):
            raise UnsupportedSnapshotFormatError(
                f"this snapshot is schema {version}, written by a newer ComplexGitSync "
                f"(this build reads up to {SnapshotSchema.CURRENT}). Upgrade, or pass --gts with a snapshot this build wrote."
            )

    @staticmethod
    def sync_state(raw: object) -> SyncState:
        """The state a snapshot stores, or a refusal naming it when this build does not know it."""
        try:
            return SyncState(str(raw))
        except ValueError:
            raise UnsupportedSnapshotFormatError(
                f"this snapshot holds the sync state {str(raw)!r}, which this build does not know: "
                "it was written by a newer ComplexGitSync. Upgrade, or pass --gts with a snapshot this build wrote."
            ) from None


__all__ = ["SnapshotSchema"]
