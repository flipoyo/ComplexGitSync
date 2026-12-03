"""cli.commit_command — `cgitsync commit`: stage-and-commit across the tree, with the owner's pair-gate bypass.

Ring: 4. Contract: call `ComplexGitSyncClient.commit` (with `owner_override` when the owner typed
    `--owner-override "<reason>"`) and print what it committed. Argument collection and printing only.
Imports: _shared, orchestre
"""

from __future__ import annotations

from pathlib import Path

from ..orchestre import ComplexGitSyncClient
from ._shared import (
    _format_tree_state_line,
    _load_ready_registry_source,
    _print_dry_run_plan,
    _print_repo_tree_result,
    _print_write_outcomes,
    _resolve_write_scope,
)

__all__ = ["execute_commit"]


def execute_commit(
    client: ComplexGitSyncClient,
    source_path: Path,
    *,
    message: str,
    stage_all: bool,
    dry_run: bool = False,
    private: bool = False,
    all_writable: bool = False,
    owner_override: str | None = None,
) -> int:
    _load_ready_registry_source(client, source_path)
    scope = _resolve_write_scope(
        client, private=private, command="commit", all_writable=all_writable
    )
    print(f"git_command=git commit -m {message!r}")
    if dry_run:
        _print_dry_run_plan(
            client,
            command_name="commit",
            actions=(
                "git add --all" if stage_all else "skip git add --all (--no-stage)",
                f"git commit -m {message!r}",
            ),
            scope=scope,
        )
    else:
        override = {} if owner_override is None else {"owner_override": owner_override}
        client.commit(message, stage_all=stage_all, private=private, all_writable=all_writable, **override)
        _print_write_outcomes(
            client,
            verb="committed",
            nothing_note=(
                "no repository in scope had staged changes. Check "
                "'cgitsync status' for where your changes actually live, and "
                "add --private if they are in a private/local repository."
            ),
        )
    tree_state = client.get_tree_state()
    print(
        f"{_format_tree_state_line(tree_state)} "
        f"message={message!r}"
    )
    if not dry_run:
        _print_repo_tree_result(client)
    return 0
