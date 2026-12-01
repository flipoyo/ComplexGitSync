"""data_notice — after an install, say whether each data remote answers.

Ring: 3
Contract: after ``bootstrap`` or ``initialise``, print one line to stderr per
    repository that declares data, from ``client.data_reports``, and one line
    saying the Git tree is installed when some data is not ready. Nothing is
    printed for a tree with no data. It prints what the client found and asks
    nothing itself.
Imports: data_result, orchestre
"""

from __future__ import annotations

import sys

from ..orchestre import ComplexGitSyncClient
from ..tree.data_result import DataStatus

#: The commands whose end-of-install report carries the data verdicts.
INSTALLS = ("bootstrap", "initialise")


def announce(client: ComplexGitSyncClient, command_name: str) -> None:
    """Print the data verdicts of the install that just ended."""
    reports = getattr(client, "data_reports", None) or ()
    if command_name not in INSTALLS or not reports:
        return
    for report in reports:
        said = "; ".join(report.diagnostics)
        print(f"data: {report.repo} ({report.backend}): {report.state.name}{': ' + said if said else ''}", file=sys.stderr)
    # NOT_MATERIALIZED is what a fresh install looks like: the remote answers, and nothing was pulled yet.
    if any(report.state not in (DataStatus.READY, DataStatus.NOT_MATERIALIZED) for report in reports):
        print("data: the Git tree is installed; the data lines above say what is still missing.", file=sys.stderr)


__all__ = ["INSTALLS", "announce"]
