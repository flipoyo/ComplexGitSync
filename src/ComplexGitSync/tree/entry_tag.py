"""entry_tag — a ``tag`` on an entry of a ``.cgs`` other than the root is refused by name (PinToolVersion P1).

Ring: 2
Contract: given the ``repos`` of one ``.cgs`` and its project name, name every entry that types ``tag`` and is not the
    document's root. The root keeps it: it installs detached and ``branch create`` then ``checkout`` start work from it.
    Reads a ``.cgs`` only: a ``.gts`` records and restores tags, and ``release freeze`` and ``release load`` are untouched.
Imports: none (pure)

**Why.** A tag on a dependency does not keep a pin. A non-private entry is cloned again on a branch, a fresh clone of a
tag looks like unpublished work, and a private one goes back to its ``default_branch`` on the next ``checkout`` or
``git fetch``, with ``status`` still saying ``errors=0``. A silent loss is not acceptable for a bit-for-bit rerun. The form
that works is a release branch that nobody moves: ``default_branch = "<release branch>"`` with ``private = true``.
"""

from __future__ import annotations

from typing import Any

__all__ = ["EntryTag"]


class EntryTag:
    """Which entries of a ``.cgs`` carry a ``tag`` they may not."""

    @staticmethod
    def problems(repos: list[Any], project_name: str | None) -> list[str]:
        """One sentence per entry that types ``tag`` and is not the document's root; empty when none does."""
        entries = [repo for repo in repos if isinstance(repo, dict)]
        dotted = [i for i, repo in enumerate(entries) if str(repo.get("relative_path") or "").strip() in {".", ""} and "relative_path" in repo]
        named = [i for i, repo in enumerate(entries) if project_name is not None and repo.get("project_name") == project_name]
        root = dotted[0] if dotted else (named[0] if named else (0 if len(entries) == 1 else None))
        return [
            f"repos[{i}] ({repo.get('gitprovider')}:{repo.get('project_owner_name')}/{repo.get('repo_name') or repo.get('project_name')}) "
            f"types 'tag', which is refused on an entry other than the root: the pin is lost without a warning (after a fetch or "
            f"a checkout, or because a clone of a tag looks unpublished). Pin a release branch nobody moves instead: "
            f"default_branch = \"<release branch>\" with private = true"
            for i, repo in enumerate(entries)
            if "tag" in repo and i != root
        ]
