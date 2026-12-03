"""The pair rule's gate: an archived planning ticket needs its orchestrator's record.

Ring: 1
Contract: decide whether every planning ticket archived on or after the
    cut-off has a self-history record written by an orchestrator, and name
    each one that has none, or whose record fails the role test. Reads the
    tree's ``DevTickets/archive`` and its self-history; runs no Git -- the
    caller says which files a commit adds.
Imports: errors, gate_finding, memory

**Why it exists.** The pair rule (``AgentConduct.md`` §4: a worker
implements, an independent orchestrator quotes the work and writes the
record) was broken because breaking it cost nothing; ``cgitsync commit``
now refuses, as it does for the commit-message rule (PairRuleGate).

**What it checks.** A ticket ``YYYYMMDD_<Name>_DevPlanTicket.md`` at the top
of the archive, stamped on or after :data:`CUTOFF`, needs one record, pending
or folded, naming ``<Name>`` that passes ``SelfHistoryRecord.gate_problem``.
Earlier tickets are exempt: back-filling would invent history.

**What it cannot prove.** That the orchestrator was a separate agent. The
gate turns "forgot" into "refused", not into "cannot lie".

**What it exempts.** A ticket the owner dropped was never built. Its history
ticket opens, within :data:`_DROPPED_WITHIN` lines, with a line starting
:data:`_DROPPED` (DroppedTicketGate).

**Whom it binds.** A tree whose root holds ``AgentConduct.md`` and that
keeps a ``DevTickets/archive`` in one of its ``.agent/.local`` mounts; any
other tree gets ``None``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from ..errors import GitSyncError
from .gate_finding import GateFinding
from .memory.self_history import SelfHistoryRecord

__all__ = ["CUTOFF", "GateFinding", "TicketGate"]

#: The first archive stamp the gate checks (owner, 2026-10-09, PairRuleGate D2).
CUTOFF = "20261009"

_CONDUCT_PATH = Path(".agent") / ".distant" / "dev-sync" / "AgentConduct.md"
_ARCHIVED = re.compile(r"^(?P<stamp>\d{8})_(?P<name>.+)_DevPlanTicket\.md$")
#: The banner a dropped ticket opens with, and how far down it is looked for.
_DROPPED = "> **Dropped — "
_DROPPED_WITHIN = 30
#: ``git status --porcelain`` index codes for a path the next commit adds.
_ADDED_CODES = frozenset("ARC")


@dataclass(frozen=True)
class TicketGate:
    """Which archived planning tickets lack an orchestrator's record."""

    archive_dir: Path
    cgitsync_dir: Path
    cutoff: str = CUTOFF

    @classmethod
    def for_tree(cls, root: Path) -> TicketGate | None:
        """The gate binding the tree rooted at *root*, or ``None``."""
        root = Path(root)
        if not (root / _CONDUCT_PATH).is_file():
            return None
        archives = [path for path in sorted((root / ".agent" / ".local").glob("*/DevTickets/archive")) if path.is_dir()]
        if not archives:
            return None
        return cls(archive_dir=archives[0].resolve(), cgitsync_dir=root / ".cgitsync")

    def gated(self, paths: Iterable[Path] | None = None) -> list[str]:
        """Names of the tickets archived on or after the cut-off, among *paths* or the whole archive."""
        if paths is None:
            candidates = sorted(self.archive_dir.glob("*_DevPlanTicket.md"))
        else:
            candidates = [Path(path) for path in paths if Path(path).resolve().parent == self.archive_dir]
        names: list[str] = []
        for path in candidates:
            match = _ARCHIVED.match(path.name)
            if match and match["stamp"] >= self.cutoff and not self._dropped(path):
                names.append(match["name"])
        return names

    @staticmethod
    def _dropped(path: Path) -> bool:
        """Whether the ticket at *path* opens with the owner's dropped-ticket banner."""
        try:
            lines = path.read_text(encoding="utf-8").splitlines()[:_DROPPED_WITHIN]
        except (OSError, UnicodeDecodeError):
            return False
        return any(line.startswith(_DROPPED) for line in lines)

    def findings(self, paths: Iterable[Path] | None = None) -> list[GateFinding]:
        """One finding per gated ticket with no counting record, in archive order."""
        names = self.gated(paths)
        records = self._records() if names else []
        found: list[GateFinding] = []
        for name in names:
            named = [(path, record) for path, record in records if record.ticket == name]
            if not any(record.gate_problem() is None for _, record in named):
                path, record = named[0] if named else (None, None)
                found.append(GateFinding(name, path and path.stem[:12], record and record.gate_problem()))
        return found

    def unrecorded(self, paths: Iterable[Path] | None = None) -> list[str]:
        """The gated tickets no orchestrator's record counts for, in archive order."""
        return [finding.ticket for finding in self.findings(paths)]

    def _records(self) -> list[tuple[Path, SelfHistoryRecord]]:
        """Every record with its path, by file name; fails closed, naming a record it cannot read."""
        records: list[tuple[Path, SelfHistoryRecord]] = []
        for directory in SelfHistoryRecord.dirs(self.cgitsync_dir):
            for path in sorted(directory.glob("*.toml")) if directory.is_dir() else ():
                try:
                    records.append((path, SelfHistoryRecord.read(path)))
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    raise GitSyncError(
                        f"self-history record {path} cannot be read ({exc}); the pair-rule "
                        "gate cannot tell whether it names the ticket. Repair or remove it, then retry."
                    ) from exc
        return sorted(records, key=lambda pair: pair[0].name)

    def require(self, paths: Iterable[Path] | None = None) -> None:
        """Raise :class:`GitSyncError` naming every gated ticket the gate does not count."""
        found = self.findings(paths)
        if not found:
            return
        advice = []
        if any(item.record is None for item in found):
            advice.append(
                "Launch the orchestrator, let it quote the work and write the record "
                "with 'cgitsync self-history add --ticket <Name>', then commit again."
            )
        if any(item.record is not None for item in found):
            advice.append(
                "Add a record whose orchestrator role is Orchestration and whose worker role "
                "is another, with 'cgitsync self-history add --ticket <Name>', then commit again."
            )
        raise GitSyncError(
            "commit refused (pair rule, AgentConduct.md §4), nothing was committed: "
            "a planning ticket was archived without its orchestrator's record:\n"
            + "\n".join(item.line() for item in found)
            + "\n"
            + " ".join(advice)
        )

    def owning_path(self, repo_paths: Iterable[Path]) -> Path | None:
        """The deepest of *repo_paths* that holds the archive, or ``None``."""
        owners = [Path(path) for path in repo_paths if self.archive_dir.is_relative_to(Path(path).resolve())]
        return max(owners, key=lambda path: len(path.resolve().parts), default=None)

    @staticmethod
    def added_paths(repo_path: Path, porcelain: Sequence[str], *, stage_all: bool) -> list[Path]:
        """What a commit in *repo_path* adds, read from its ``git status --porcelain`` lines.

        Staged adds, renames and copies count; untracked paths only with *stage_all*.
        """
        added: list[Path] = []
        for line in porcelain:
            code, path = line[:2], line[3:]
            if code[0] in _ADDED_CODES:
                added.append(repo_path / path.split(" -> ")[-1].strip('"'))
            elif code == "??" and stage_all:
                untracked = repo_path / path.strip('"')
                added.extend(sorted(p for p in untracked.rglob("*") if p.is_file()) if path.endswith("/") else [untracked])
        return added
