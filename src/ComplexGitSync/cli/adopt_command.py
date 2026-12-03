"""cli.adopt_command — `cgitsync branch adopt [--apply]`: take the branches checked out by hand into the snapshot.

Ring: 4. Contract: register the `adopt` subcommand of `branch`, call `ComplexGitSyncClient.branch_adopt` and
    print the plan node by node; with `--apply` the client writes the `.gts` and the ledger entry. A node that
    cannot be taken ends the run in error. Argument collection and printing only.
Imports: _shared, errors, orchestre
"""

from __future__ import annotations

import argparse
from pathlib import Path

from ..errors import GitSyncError
from ..orchestre import ComplexGitSyncClient
from ._shared import _load_ready_registry_source, _resolve_gts_path, _run_with_logging

__all__ = ["handle", "register"]


def register(actions: argparse._SubParsersAction) -> argparse.ArgumentParser:
    """``branch adopt [--apply]``."""
    text = (
        "Show, node by node, the repositories checked out on another branch than the snapshot records; "
        "--apply records the live branches in a new .gts and the ledger. Changes no branch: it runs no "
        "checkout, merge or push, and it works on the tree the other write commands refuse."
    )
    adopt = actions.add_parser("adopt", help="Take the branches checked out by hand into the snapshot (--apply writes it).", description=text)
    adopt.add_argument("--apply", action="store_true", help="Write the new .gts and its ledger entry. Without it the plan is shown and nothing changes.")
    return adopt


def handle(args: argparse.Namespace) -> int:
    """Run ``branch adopt`` against the snapshot ``--gts`` (or the latest one) names."""
    gts_path = _resolve_gts_path(args.gts, getattr(args, "search_dir", None))
    return _run_with_logging(command_name="branch-adopt", source=gts_path, runner=lambda client, source: _execute(client, source, apply=args.apply))


def _execute(client: ComplexGitSyncClient, source_path: Path, *, apply: bool = False) -> int:
    """Print the plan; with *apply* write it. A node that cannot be explained ends the run in error."""
    _load_ready_registry_source(client, source_path)
    print("git_command=(none: branch adopt moves the snapshot to the working tree, never the reverse)")
    plan = client.branch_adopt(apply=apply)
    if not plan.rows:
        print("branch adopt: every repository is on the branch the snapshot records; nothing to adopt.")
        return 0
    for row in plan.rows:
        drift = row.drift
        short = (drift.commit or "")[:7]
        live = drift.live if drift.live is not None else f"(detached at {short})"
        verdict = ("took" if apply else "would take") if row.taken else f"not taken: {row.reason}"
        print(f"{drift.repo.name} ({drift.repo.relative_path}): br={drift.recorded}, checked out {live} at {short} -> {verdict}")
    if not apply:
        print("branch adopt: nothing was changed; run it again with --apply to write the snapshot.")
    if plan.refused:
        names = ", ".join(row.drift.repo.name for row in plan.refused)
        raise GitSyncError(f"branch adopt: these repositories were not taken, check them out by hand or with 'cgitsync checkout': {names}")
    return 0
