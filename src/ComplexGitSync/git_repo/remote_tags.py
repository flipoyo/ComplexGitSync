"""Which local tags the remote also holds (TagPin, F4): the tags that make a commit published.

Ring: 1
Contract: read-only question about a repository's tags and its remote's; it decides nothing
    and writes nothing. A tag counts only when the remote holds the same name and object id.
Imports: none (the runner is passed in by the caller)
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


class RemoteTags:
    """Reads the tags a repository shares with its remote; Ring 1, it never imports the runner."""

    @staticmethod
    def refs(runner: Any, repo_path: Path | str, remote: str = "origin") -> list[str]:
        """The ``refs/tags/<name>`` of each local tag the *remote* holds under the same name and object id.

        A local tag the remote lacks, or holds elsewhere, is not published and is left out. A
        remote that cannot be asked gives ``[]``, so a guard built on it stays as strict as ever.
        """
        local = runner._query("for-each-ref", "--format=%(objectname) %(refname)", "refs/tags", cwd=repo_path)
        if local.returncode != 0 or not local.stdout.strip():
            return []
        asked = runner._query("ls-remote", "--tags", remote, cwd=repo_path)
        if asked.returncode != 0:
            return []
        held = {pair for pair in RemoteTags._pairs(asked.stdout) if not pair[1].endswith("^{}")}
        return [ref for sha, ref in RemoteTags._pairs(local.stdout) if (sha, ref) in held]

    @staticmethod
    def _pairs(text: str) -> list[tuple[str, str]]:
        return [(parts[0], parts[1]) for line in text.splitlines() if len(parts := line.split()) == 2]


__all__ = ["RemoteTags"]
