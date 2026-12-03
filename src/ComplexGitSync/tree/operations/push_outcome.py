"""push_outcome — What one push did to one repository, and the refusal that says some did not push.

Ring: 2
Contract: ``PushOutcome`` is a ``RepoOutcome`` that also names the branch, the remote and a
    true result (``pushed`` only when the remote-tracking ref moved). ``PushNotComplete``
    is raised after every planned repository was tried, when any was skipped or failed.
Imports: errors, git_repo, outcome
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from ...errors import GitSyncError
from ...git_repo.git_repo import WorkingRepo
from .outcome import RepoOutcome

PushResult = Literal["pushed", "up-to-date", "skipped", "failed"]


@dataclass(frozen=True)
class PushOutcome(RepoOutcome):
    """What one ``push`` did to one repository.

    ``acted`` is true exactly when ``result == "pushed"``, and ``failed``
    exactly when ``result == "failed"``: both are derived from ``result`` so
    they can never disagree with it. ``detail`` keeps its earlier text.
    """

    acted: bool = False
    detail: str = ""
    repo_id: str = ""
    branch: str | None = None
    remote: str = "origin"
    result: PushResult = "pushed"
    reason: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "acted", self.result == "pushed")
        object.__setattr__(self, "failed", self.result == "failed")


class PushNotComplete(GitSyncError):
    """Every planned repository was tried, and some were skipped or failed.

    ``outcomes`` holds one outcome per planned repository, in order.
    """

    def __init__(self, outcomes: Sequence[PushOutcome], message: str) -> None:
        self.outcomes = tuple(outcomes)
        super().__init__(message)

    @classmethod
    def of(cls, outcomes: Sequence[PushOutcome], repos: Sequence[WorkingRepo]) -> PushNotComplete:
        """The refusal for *outcomes*, each repository of *repos* labelled ``name (relative_path)``."""
        labels = {r.repo_id: f"{r.name} ({r.relative_path.as_posix() if r.relative_path else '.'})" for r in repos}
        missed = [o for o in outcomes if o.result in ("skipped", "failed")]
        pushed = sum(1 for o in outcomes if o.result == "pushed")
        lines = [f"push finished with repositories not pushed ({len(missed)} of {len(outcomes)} planned):"]
        lines += [f"  - {labels.get(o.repo_id, o.name)}: {o.result}: {o.reason}" for o in missed]
        lines.append(f"pushed: {pushed}. Fix the cause and run 'cgitsync push' again: what was pushed is not repeated.")
        return cls(outcomes, "\n".join(lines))


__all__ = ["PushNotComplete", "PushOutcome", "PushResult"]
