"""The one place the default reason of a human commit past the pair gate is written.

Ring: 1
Contract: hold ``HUMAN_REASON``, the text ``--human`` logs when a person gives no reason of their own.
    No imports, no I/O.
Imports: none

``cgitsync commit --human`` is for a person; an agent never passes it. The reason, typed or default,
is printed, kept in the run log and in the ledger entry, and never written in the commit message.
"""

from __future__ import annotations

__all__ = ["HUMAN_REASON"]

HUMAN_REASON = "human override of the agentic"
