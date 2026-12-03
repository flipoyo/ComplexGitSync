"""The pair rule's finding: one gated ticket the gate does not count.

Ring: 1
Contract: carry what :class:`~ComplexGitSync.tree.ticket_gate.TicketGate`
    found for one ticket. Decides nothing and reads nothing.
Imports: none
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["GateFinding"]


@dataclass(frozen=True)
class GateFinding:
    """One gated ticket the gate does not count: why, and the record that names it.

    *record* is the first 12 hex characters of the first record (by file
    name) that names the ticket, and *problem* the test it fails; both are
    ``None`` when no record names the ticket.
    """

    ticket: str
    record: str | None
    problem: str | None

    def line(self) -> str:
        """The refusal's line for this ticket."""
        if self.record is None:
            return f"  - {self.ticket}"
        return f"  - {self.ticket} (record {self.record} names it, but {self.problem})"
