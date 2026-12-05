"""entry_tag — a ``tag`` typed on any entry of a ``.cgs`` is valid (TagPin T5 lifts PinToolVersion P1).

Ring: 2
Contract: given the ``repos`` of one ``.cgs`` and its project name, name every entry that types a ``tag`` it may not. None
    is left: the refusal of a ``tag`` on an entry other than the root is lifted. The root keeps its detached install, and a
    non-root entry's tag is a fixed, detached pin that ``checkout`` and ``fetch`` never move.
    Reads a ``.cgs`` only; the class and its signature stay for ``CgsDocument.validate``.
Imports: none (pure)
"""

from __future__ import annotations

from typing import Any

__all__ = ["EntryTag"]


class EntryTag:
    """Which entries of a ``.cgs`` carry a ``tag`` they may not: none."""

    @staticmethod
    def problems(repos: list[Any], project_name: str | None) -> list[str]:
        """Always empty: a ``tag`` is valid on every entry."""
        return []
