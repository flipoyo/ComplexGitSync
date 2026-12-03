"""cli.merge_command — `cgitsync merge <branch> [--into <target>]`: the plan, the dry run and the merge.

Ring: 4. Contract: for `merge`, call `ComplexGitSyncClient.merge`, `.merge_into`, `.merge_plan`,
    `.merge_into_plan`, `.merge_left_behind_note`, `.merge_resolve` or `.merge_resolve_all`, and print the
    answer, naming the strategy (`--strategy-option`) per repository and the private/local repositories a plain
    `merge --into` leaves behind. Argument collection and printing only.
Imports: _shared, errors, exit_codes, orchestre, tree
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from ..errors import GitSyncError
from ..orchestre import ComplexGitSyncClient
from ..tree.operations import MERGE_RESOLVE_HINT
from ._shared import (
    _format_tree_state_line,
    _load_ready_registry_source,
    _print_repo_tree_result,
    _resolve_write_scope,
)
from .exit_codes import EXIT_OK

__all__ = ["execute_merge", "execute_merge_into", "print_merged"]


def _strategy_suffix(strategy_option: str | None) -> str:
    """` [-X theirs]` after each repository of a plan that has a strategy, else nothing."""
    return f" [-X {strategy_option}]" if strategy_option else ""


def execute_merge(
    client: ComplexGitSyncClient,
    source_path: Path,
    *,
    project_branch: str,
    into: str | None = None,
    private: bool = False,
    all_writable: bool = False,
    ff_only: bool = False,
    no_ff: bool = False,
    dry_run: bool = False,
    resolve: bool = False,
    all_conflicts: bool = False,
    strategy_option: str | None = None,
) -> int:
    _load_ready_registry_source(client, source_path)
    scope = _resolve_write_scope(
        client, private=private, command="merge", all_writable=all_writable
    )
    flag = " --ff-only" if ff_only else (" --no-ff" if no_ff else "")
    if strategy_option and resolve:
        raise GitSyncError(
            "--strategy-option and --resolve cannot be combined: --resolve is for the files one side "
            "does not fit, and --strategy-option settles every conflicting file for one side."
        )
    flag += f" -X {strategy_option}" if strategy_option else ""
    if into:
        if resolve:
            raise GitSyncError(
                "--into and --resolve cannot be combined: --resolve stops at the "
                "first conflict with a worktree to fix, and --into promises the "
                "opposite, that a conflict anywhere changes nothing."
            )
        print(f"git_command=git checkout {into} && git merge{flag} {project_branch}")
        return execute_merge_into(
            client,
            scope_value=scope.value,
            source_branch=project_branch,
            target_branch=into,
            private=private,
            all_writable=all_writable,
            ff_only=ff_only,
            no_ff=no_ff,
            dry_run=dry_run,
            strategy_option=strategy_option,
        )
    print(f"git_command=git merge{flag} {project_branch}")
    if dry_run:
        _print_merge_plan(
            client,
            scope_value=scope.value,
            project_branch=project_branch,
            private=private,
            all_writable=all_writable,
            strategy_option=strategy_option,
        )
        print(_format_tree_state_line(client.get_tree_state()))
        return 0
    if resolve:
        return _execute_merge_resolve(
            client,
            project_branch=project_branch,
            private=private,
            all_writable=all_writable,
            ff_only=ff_only,
            no_ff=no_ff,
            all_conflicts=all_conflicts,
        )
    merged = client.merge(
        project_branch,
        private=private,
        all_writable=all_writable,
        ff_only=ff_only,
        no_ff=no_ff,
        strategy_option=strategy_option,
    )
    print_merged(client, merged)
    if not merged:
        print(f"merged nothing: every repository in scope already has {project_branch!r}")
    print(_format_tree_state_line(client.get_tree_state()))
    _print_repo_tree_result(client)
    return 0


def print_merged(client: ComplexGitSyncClient, merged: Sequence[tuple[str, str]]) -> None:
    """One line per repository a merge moved. The memory is *kept*, never merged (UnrelatedHistoryMerge)."""
    memory = client.memory_repo_names()
    for name, source in merged:
        print(f"kept {name}: its own memory stays whole; {source} is kept as history" if name in memory else f"merged {name} <- {source}")


def _print_refusals(client: ComplexGitSyncClient, plan: Sequence, target_branch: str) -> None:
    """What a dry run says about each repository that would block the merge, and why."""
    blocked = [row for row in plan if row.status in ("conflicts", "no-target", "no-local-target", "memory-cannot-follow", "unrelated")]
    if blocked:
        print("refused=true")
        for row in blocked:
            listed = ", ".join(str(path) for path in row.conflicting_paths)
            if row.status in ("no-local-target", "memory-cannot-follow"):
                print(f"  {row.name}: " + (f"no local branch {row.target!r}; create it from the remote with: " if row.status == "no-local-target" else "the memory cannot follow: ") + row.hint)
                continue
            print(f"  {row.name}: {'share no commit' if row.status == 'unrelated' else listed or f'no branch {row.target!r}'}" + (f" ({row.hint})" if row.hint else ""))
        root = client.get_dependency_registry().repos.get("root")
        if root and any(r.name == root.name and r.status != "no-target" for r in plan) and any(r.status in ("no-target", "no-local-target") for r in blocked):
            print(f"note: 'cgitsync branch create {target_branch}' opens it in every repository; then run this again.")
        print("note: nothing would be checked out and nothing would be merged.")


def execute_merge_into(
    client: ComplexGitSyncClient,
    *,
    scope_value: str,
    source_branch: str,
    target_branch: str,
    private: bool,
    all_writable: bool,
    ff_only: bool,
    no_ff: bool,
    dry_run: bool,
    strategy_option: str | None = None,
) -> int:
    """``merge <source> --into <target>``: one checkout, one merge, one command."""
    labels = {
        "fast-forward": " (fast-forward — the branch just moves)",
        "merge": "",
        "already-merged": " (already has it — nothing to merge)",
        "no-source": " (no such branch here — skipped)",
        "no-target": " (no such branch here — would refuse)",
        "no-local-target": " (no local branch here, only the remote's — would refuse)", "memory-cannot-follow": " (the memory has no branch to follow the project on — would refuse)",
        "conflicts": " (conflicts — would block the merge)",
        "kept": " (memory — its own side is kept whole, the source stays as history)",
        "unrelated": " (no commit in common — would block the merge)",
    }
    plan = client.merge_into_plan(
        source_branch, target_branch, private=private, all_writable=all_writable, strategy_option=strategy_option
    )
    # Read before the merge moves anything: afterwards no repository would still act.
    left_behind = client.merge_left_behind_note(source_branch, target_branch, private=private, all_writable=all_writable)
    print(f"dry_run={'true' if dry_run else 'false'} command=merge-into scope={scope_value}")
    print(
        "plan_order="
        + (
            " -> ".join(
                f"{row.name}: {row.target} <- {row.source}{labels.get(row.status, '')}{_strategy_suffix(strategy_option)}"
                for row in plan
            )
            or "(no repository in scope)"
        )
    )

    if dry_run:
        _print_refusals(client, plan, target_branch)
        if left_behind:
            print(left_behind)
        print(_format_tree_state_line(client.get_tree_state()))
        return EXIT_OK

    outcomes = client.merge_into(
        source_branch,
        target_branch,
        private=private,
        all_writable=all_writable,
        ff_only=ff_only,
        no_ff=no_ff,
        strategy_option=strategy_option,
    )
    for row in outcomes:
        if row.status == "fast-forward":
            print(f"fast-forwarded {row.name}: {row.target} <- {row.source}")
        elif row.status == "merge":
            print(f"merged {row.name}: {row.target} <- {row.source}")
        elif row.status == "kept":
            print(f"kept {row.name}: the memory of {row.target} stays whole; {row.source} is kept as history")
    if not any(row.status in ("fast-forward", "merge", "kept") for row in outcomes):
        print(f"merged nothing: every repository in scope already has {source_branch!r}")
    if left_behind:
        print(left_behind)
    print(_format_tree_state_line(client.get_tree_state()))
    _print_repo_tree_result(client)
    return EXIT_OK


def _execute_merge_resolve(
    client: ComplexGitSyncClient,
    *,
    project_branch: str,
    private: bool,
    all_writable: bool,
    ff_only: bool,
    no_ff: bool,
    all_conflicts: bool = False,
) -> int:
    # The warning prints before the writes, not after: this is the one merge
    # mode that can leave the tree half-merged.
    if all_conflicts:
        print(
            "note: --resolve --all-conflicts goes on past each text conflict once "
            "the merge tool has resolved it, and stops by name on anything else. "
            "No file is resolved or staged for you. This may leave the tree partly merged."
        )
        outcome = client.merge_resolve_all(
            project_branch,
            private=private,
            all_writable=all_writable,
            ff_only=ff_only,
            no_ff=no_ff,
        )
    else:
        print(
            "note: --resolve merges one repository at a time and stops at the "
            "first conflict. Repositories merged before it stay merged, so the "
            "tree can be left partly merged. Plain 'cgitsync merge' merges "
            "nothing when any repository conflicts."
        )
        outcome = client.merge_resolve(
            project_branch,
            private=private,
            all_writable=all_writable,
            ff_only=ff_only,
            no_ff=no_ff,
        )
    print_merged(client, outcome.merged)

    if outcome.stopped_at is None:
        if not outcome.merged:
            print(
                f"merged nothing: every repository in scope already has "
                f"{project_branch!r}"
            )
        print(_format_tree_state_line(client.get_tree_state()))
        _print_repo_tree_result(client)
        return 0

    if outcome.stopped_status == "unrelated":
        print(f"stopped at {outcome.stopped_at}: its branches share no commit; Git will "
              "not merge unrelated histories, and nothing was attempted there.")
    else:
        listed = ", ".join(str(path) for path in outcome.stopped_paths)
        print(f"stopped at {outcome.stopped_at}: {listed or '(no file named)'}")
    for note in outcome.binary_notes:
        print(note)
    if outcome.not_reached:
        print(f"not reached: {', '.join(outcome.not_reached)}")

    if outcome.stopped_status == "unrelated":
        print(f"Check the branch name, or leave {outcome.stopped_at} out of the scope.")
    elif outcome.hand_command is not None:
        print(f"no merge tool available. Resolve by hand:\n  {outcome.hand_command}")
    elif all_conflicts or outcome.binary_paths:
        # --all-conflicts already opened the tool; a binary file cannot be merged in one.
        print(f"Resolve {outcome.stopped_at} by hand, then 'cgitsync add' and 'cgitsync commit'.")
    else:
        manual = client.open_merge_tool(outcome.stopped_at_id)
        if manual is None:
            print(f"merge tool closed. Review {outcome.stopped_at}, then commit.")
        else:
            print(f"no merge tool available. Resolve by hand:\n  {manual}")
    print(_format_tree_state_line(client.get_tree_state()))
    return 1


def _print_merge_plan(
    client: ComplexGitSyncClient,
    *,
    scope_value: str,
    project_branch: str,
    private: bool,
    all_writable: bool = False,
    strategy_option: str | None = None,
) -> None:
    """Show which branch each repository would actually merge.

    The whole point of the dry run: the argument names the project's branch,
    and each repository translates it. Seeing that translation before it runs
    is what stops somebody merging a configuration repository from the wrong
    place.
    """
    plan = client.merge_plan(project_branch, private=private, all_writable=all_writable, strategy_option=strategy_option)
    # RepoScope.WRITABLE is the internal name; --all is the word the user typed.
    scope_value = "all" if all_writable else scope_value
    labels = {
        "merge": "", "fast-forward": " (fast-forward — the branch just moves)",
        "already-on-it": " (already on it — nothing to merge into)",
        "no-branch": " (no such branch here — skipped)",
        "conflicts": " (conflicts — would block the merge)",
        "kept": " (memory — its own side is kept whole, the source stays as history)",
        "up-to-date": " (already part of it — nothing to do)",
        "unrelated": " (no commit in common — would block the merge)",
    }
    rows = [f"{name} <- {source}{labels[status]}{_strategy_suffix(strategy_option)}" for name, source, status, _ in plan]
    print(f"dry_run=true command=merge scope={scope_value}")
    print("plan_order=" + (" -> ".join(rows) if rows else "(no repository in scope)"))

    blocked = [(name, paths) for name, _, status, paths in plan if status == "conflicts"]
    if blocked:
        print("conflicts=true")
        for name, paths in blocked:
            listed = ", ".join(str(path) for path in paths) or "(no file named)"
            print(f"  {name}: {listed}")
        print(
            "note: merge would refuse and merge nothing. Resolve these files, or"
            + MERGE_RESOLVE_HINT
        )
    unrelated = [name for name, _, status, _ in plan if status == "unrelated"]
    if unrelated:
        print("unrelated=true")
        for name in unrelated:
            print(f"  {name}: share no commit with the branch it would merge into")
        print("note: merge would refuse and merge nothing. Git will not merge unrelated histories.")
    elif not blocked and plan and all(status not in ("merge", "kept") for _, _, status, _ in plan):
        print(
            f"note: nothing would be merged. Check out the branch you want to merge "
            f"*into* first — 'cgitsync checkout <target>' — then merge {project_branch}."
        )
