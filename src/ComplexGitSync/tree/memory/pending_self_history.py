"""pending_self_history — self-history records that wait in `.cgitsync/.self-history`.

Ring: 1 (filesystem only, no subprocess)
Contract: count the pending records of a workspace, say whether the
    `.self-history` repository is adopted, fold the pending records into its
    mount, and word the one note both `push` and `status` print when records
    wait and nothing is adopted. Nothing is created that the `.cgs` did not
    declare: without the mount, `fold` moves nothing.
Imports: self_history
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .self_history import SelfHistoryRecord


@dataclass(frozen=True)
class PendingSelfHistory:
    """The pending self-history records of one workspace (``.cgitsync``)."""

    cgitsync_dir: Path

    def _mount(self) -> Path:
        return SelfHistoryRecord.dirs(self.cgitsync_dir)[0]

    def count(self) -> int:
        """The records waiting in ``.cgitsync/.self-history``."""
        pending_dir = SelfHistoryRecord.dirs(self.cgitsync_dir)[1]
        if not pending_dir.is_dir():
            return 0
        return len(list(pending_dir.glob("*.toml")))

    def declared(self) -> bool:
        """The self-history repository is adopted: its mount holds a ``.git``."""
        return (self._mount() / ".git").exists()

    def fold(self) -> int:
        """Move each pending record into the mount; return the number moved.

        A plain move: a record is named by its content hash, so a name that
        repeats is identical content and ``Path.replace`` loses nothing.
        Returns ``0`` and touches nothing when the repository is not adopted.
        """
        if not self.declared():
            return 0
        pending_dir = SelfHistoryRecord.dirs(self.cgitsync_dir)[1]
        moved = 0
        if pending_dir.is_dir():
            for item in sorted(pending_dir.iterdir()):
                item.replace(self._mount() / item.name)
                moved += 1
            pending_dir.rmdir()
        return moved

    def note(self) -> str | None:
        """The one line for records that exist only here, or ``None``."""
        total = self.count()
        if total == 0 or self.declared():
            return None
        return (
            f"note: {total} self-history record(s) exist only in this Operating Space; "
            "no .self-history repository is adopted, so they are not pushed. "
            "Adopt it with 'cgitsync self-history adopt'."
        )


__all__ = ["PendingSelfHistory"]
