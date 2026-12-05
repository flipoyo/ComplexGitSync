"""old_main_notice — after an install, a pull or a release load, name an old project branch that main lacks.

Ring: 3
Contract: after ``initialise``, ``bootstrap``, ``pull`` or ``release-load``, print to stderr the sentences ``status`` prints
    for a shared library whose old ``<project>`` branch holds a commit its ``main`` lacks, with the same ``git`` command.
    Nothing is renamed, merged, deleted or pushed; a tree with no such branch prints nothing.
Imports: old_main_line, orchestre
"""

from __future__ import annotations

import sys

from ..orchestre import ComplexGitSyncClient
from ..tree.old_main_line import OldMainLine

#: The commands whose closing report names the old line of main.
COMMANDS = ("initialise", "bootstrap", "pull", "release-load")


def announce(client: ComplexGitSyncClient, command_name: str) -> None:
    """Print the old-line sentences of the tree the command just ended on."""
    if command_name not in COMMANDS or getattr(client, "registry", None) is None:
        return
    for line in OldMainLine.lines(client.get_dependency_registry(), client.git_runner):
        print(line, file=sys.stderr)


__all__ = ["COMMANDS", "announce"]
