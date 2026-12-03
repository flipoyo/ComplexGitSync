"""cli.write_options — the two options a write command takes for the pair gate and for a merge.

Ring: 4. Contract: add `--human ["<reason>"]` (`commit`) and `--strategy-option ours|theirs` (`merge`)
    to a subparser. Argument collection only.
Imports: human_override
"""

from __future__ import annotations

import argparse

from ..tree.human_override import HUMAN_REASON

__all__ = ["add_human_override", "add_strategy_option"]


def add_human_override(subparser: argparse.ArgumentParser) -> None:
    """``--human [REASON]``: a person commits past the pair gate, and only it; the reason is logged, never committed."""
    subparser.add_argument(
        "--human",
        nargs="?",
        const=HUMAN_REASON,
        default=None,
        metavar="REASON",
        dest="human",
        help=(
            "A person commits past the pair gate, and only it; the reason is optional. The reason is "
            "printed, kept in the run log and in the ledger entry of the commit, and never written in the "
            "commit message. The message policy, the staging and the branch check still apply. "
            "An agent never passes it."
        ),
    )


def add_strategy_option(subparser: argparse.ArgumentParser) -> None:
    """``--strategy-option ours|theirs``: settle every conflicting file for one side (``git merge -X``)."""
    subparser.add_argument(
        "--strategy-option",
        choices=("ours", "theirs"),
        default=None,
        help=(
            "Settle a conflicting hunk for one side, in every repository of the run (git merge -X). "
            "One value per run; 'ours' keeps the branch merged into, 'theirs' the branch merged. A conflict "
            "it cannot settle (a file one side deleted, a binary) still blocks the merge. Cannot be combined "
            "with --resolve."
        ),
    )
