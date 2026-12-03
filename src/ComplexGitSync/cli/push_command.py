"""cli.push_command — `cgitsync push`: push every planned repository and say which remote moved.

Ring: 4. Contract: call `ComplexGitSyncClient.push`, print the repositories whose remote moved and the
    pending self-history note (`.pending_self_history_note`); a repository that was not pushed ends the run in
    the client's error, which the caller reports. Argument collection and printing only.
Imports: _shared, orchestre
"""

from __future__ import annotations

from pathlib import Path

from ..orchestre import ComplexGitSyncClient
from ._shared import (
    _format_tree_state_line,
    _load_ready_registry_source,
    _memory_declared_for_dry_run,
    _print_dry_run_plan,
    _print_memory_fold_outcome,
    _print_repo_tree_result,
    _print_write_outcomes,
    _resolve_write_scope,
)

__all__ = ["execute_push"]


def _print_pending_self_history(client: ComplexGitSyncClient) -> None:
    """The note about self-history records that exist only here; a stand-in client with no such method says nothing."""
    try:
        note = client.pending_self_history_note()
    except AttributeError:
        return
    if note is not None:
        print(note)


def execute_push(
    client: ComplexGitSyncClient,
    source_path: Path,
    *,
    dry_run: bool = False,
    force_access_protocol: str | None = None,
    private: bool = False,
    all_writable: bool = False,
) -> int:
    _load_ready_registry_source(client, source_path)
    scope = _resolve_write_scope(client, private=private, command="push", all_writable=all_writable)
    print("git_command=git push (-u origin <branch> when upstream is missing)")
    if dry_run:
        actions = ("git push", "git push -u origin <branch> when upstream is missing")
        if _memory_declared_for_dry_run(client):
            actions = ("cgitsync memory push", *actions)
        _print_dry_run_plan(
            client,
            command_name="push",
            actions=actions,
            scope=scope,
        )
    else:
        client.push(
            force_access_protocol=force_access_protocol,
            private=private,
            all_writable=all_writable,
        )
        _print_memory_fold_outcome(client)
        _print_write_outcomes(
            client,
            verb="pushed",
            nothing_note=(
                "every repository in scope was already level with its "
                "upstream. Commit first, or add --private to reach the "
                "private/local repositories."
            ),
        )
        _print_pending_self_history(client)
    tree_state = client.get_tree_state()
    print(_format_tree_state_line(tree_state))
    if not dry_run:
        _print_repo_tree_result(client)
    return 0
