"""A branch made after the clone must show, and measure, its upstream.

Real git throughout: the bug this file guards against was invisible to every
fake, because a fake agrees with itself. ``git clone --single-branch`` narrows
``remote.origin.fetch`` to the cloned branch and leaves it there, so
``push -u`` could write ``branch.X.merge`` without ever creating
``refs/remotes/origin/X`` — and ``@{upstream}``, which needs the
remote-tracking ref rather than the config, failed on every branch made after
the clone. ``status`` then printed ``-`` and ``unknown`` for a branch that had
just been pushed successfully, and ``checkout`` could not see a branch a
colleague had pushed.

See ``.agent/.local/.dev/DevTickets/archive/20260911_UpstreamBranchDisplay_DevPlanTicket.md``.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from ComplexGitSync.cli import main as cli_main
from ComplexGitSync.orchestre import ComplexGitSyncClient
from ComplexGitSync.tree.git_runner import GitRunner
from ComplexGitSync.tree.operations import restart_tree

WIDE_REFSPEC = "+refs/heads/*:refs/remotes/origin/*"


def _run_git(repo_path: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repo_path, check=True, text=True, capture_output=True
    )
    return result.stdout.strip()


def _identify(repo_path: Path) -> None:
    _run_git(repo_path, "config", "user.email", "integration@complexgitsync.test")
    _run_git(repo_path, "config", "user.name", "ComplexGitSync Integration")


def _seeded_remote(tmp_path: Path) -> Path:
    """A bare remote holding one commit on ``main``."""
    remote = tmp_path / "demo-remote.git"
    _run_git(tmp_path, "init", "--bare", remote.as_posix())
    seed = tmp_path / "seed"
    seed.mkdir()
    _run_git(seed, "init", "-b", "main")
    _identify(seed)
    (seed / "README.md").write_text("initial\n", encoding="utf-8")
    _run_git(seed, "add", "README.md")
    _run_git(seed, "commit", "-m", "initial")
    _run_git(seed, "remote", "add", "origin", remote.as_posix())
    _run_git(seed, "push", "-u", "origin", "main")
    _run_git(remote, "symbolic-ref", "HEAD", "refs/heads/main")
    return remote


def _latest_gts(repo_path: Path) -> Path:
    """The newest snapshot the CLI wrote under ``.cgitsync/``.

    Every command writes one, and the next command is meant to read it —
    that is what a real session does when ``--gts`` is omitted and discovery
    picks the latest. Chaining them explicitly keeps the test hermetic
    without pinning a snapshot that goes stale the moment a branch is made.
    """
    snapshots = sorted(
        (repo_path / ".cgitsync").rglob("*.gts"), key=lambda path: path.stat().st_mtime
    )
    return snapshots[-1]


def _write_ready_gts(snapshot_path: Path, *, root_path: Path, commit_sha: str) -> Path:
    snapshot_path.write_text(
        f"""
[document]
format_version = "1.0"
generated_at = "2026-01-01T00:00:00Z"
command_origin = "clone"

[project]
name = "demo"
root_absolute_path = "{root_path.as_posix()}"

[tree_state]
lifecycle_state = "READY"
is_ready = true
registry_complete = true

[[repo_state]]
name = "demo"
node_type = "root"
absolute_path = "{root_path.as_posix()}"
relative_path = "."
repo_lifecycle_state = "READY"
sync_state = "ALIGNED"
current_ref_kind = "branch"
current_ref_name = "main"
target_ref_kind = "branch"
target_ref_name = "main"
resolved_ref_kind = "branch"
resolved_ref_name = "main"
commit_sha = "{commit_sha}"
project_owner_name = "owner"
project_name = "demo"
""".strip()
        + "\n",
        encoding="utf-8",
    )
    return snapshot_path


@pytest.fixture()
def cloned_workspace(tmp_path: Path) -> dict[str, Path]:
    """A workspace cloned the way ``cgitsync`` clones, plus its .gts."""
    remote = _seeded_remote(tmp_path)
    clone = tmp_path / "demo"
    GitRunner().clone(remote.as_posix(), clone, branch="main")
    _identify(clone)
    snapshot = _write_ready_gts(
        tmp_path / "demo.gts",
        root_path=clone.resolve(),
        commit_sha=_run_git(clone, "rev-parse", "HEAD"),
    )
    return {"remote": remote, "repo": clone, "snapshot": snapshot}


# ---------------------------------------------------------------------------
# 1. The clone keeps a refspec that maps every branch
# ---------------------------------------------------------------------------


def test_clone_leaves_a_refspec_that_maps_every_branch(cloned_workspace):
    assert (
        _run_git(cloned_workspace["repo"], "config", "--get", "remote.origin.fetch")
        == WIDE_REFSPEC
    )


def test_clone_still_downloads_a_single_branch(cloned_workspace, tmp_path):
    """The narrow *download* is what keeps a clone cheap; only the stored
    refspec is widened. A branch pushed to the remote after this clone was
    taken must therefore be absent until something fetches it."""
    other = tmp_path / "other"
    _run_git(tmp_path, "clone", cloned_workspace["remote"].as_posix(), other.as_posix())
    _identify(other)
    _run_git(other, "checkout", "-b", "colleague")
    (other / "theirs.txt").write_text("theirs\n", encoding="utf-8")
    _run_git(other, "add", "theirs.txt")
    _run_git(other, "commit", "-m", "colleague work")
    _run_git(other, "push", "-u", "origin", "colleague")

    clone = cloned_workspace["repo"]
    assert (
        subprocess.run(
            ["git", "rev-parse", "--verify", "refs/remotes/origin/colleague"],
            cwd=clone,
            capture_output=True,
        ).returncode
        != 0
    )

    # ... and must appear on the first fetch, which the narrow refspec could
    # never have done. This is what `cgitsync checkout <colleague's branch>`
    # depends on.
    _run_git(clone, "fetch", "origin")
    assert GitRunner().branch_known(clone, "colleague")


# ---------------------------------------------------------------------------
# 2. The reported failure, end to end: branch -> push -> status
# ---------------------------------------------------------------------------


def test_status_shows_upstream_and_synced_after_branch_and_push(cloned_workspace, capsys):
    """The exact table row from the field report, which used to read ``-``/``unknown``."""
    repo = cloned_workspace["repo"]

    assert cli_main(["branch", "create", "apoub", "--gts", str(cloned_workspace["snapshot"])]) == 0
    assert cli_main(["checkout", "apoub", "--gts", str(_latest_gts(repo))]) == 0
    assert cli_main(["push", "--gts", str(_latest_gts(repo))]) == 0
    capsys.readouterr()

    assert cli_main(["status", "--gts", str(_latest_gts(repo))]) == 0
    out = capsys.readouterr().out
    row = [line for line in out.splitlines() if line.startswith("demo ")][0].split()

    assert row[3] == "apoub", out
    assert row[4] == "origin/apoub", out
    assert row[6] == "synced", out
    assert "unmeasured=0" in out.splitlines()[0], out


def test_status_names_a_never_pushed_branch_rather_than_calling_it_unknown(
    cloned_workspace, capsys
):
    """A branch that was never pushed has nothing to measure, and says so.

    The distinction is the point: ``unknown`` is reserved for an upstream
    that is named but does not resolve, which is a fault worth chasing.
    """
    snapshot = cloned_workspace["snapshot"]
    _run_git(cloned_workspace["repo"], "checkout", "-b", "never-pushed")

    assert cli_main(["status", "--gts", str(snapshot)]) == 0
    out = capsys.readouterr().out
    row = [line for line in out.splitlines() if line.startswith("demo")][0].split()

    assert row[4] == "-", out
    assert row[6] == "no-upstream", out
    assert "unmeasured=1" in out.splitlines()[0], out
    assert "ahead=0 behind=0 unmeasured=1" in out.splitlines()[0], out
    assert "legend: SYNC" in out, out


# ---------------------------------------------------------------------------
# 3. A workspace cloned before the fix repairs itself
# ---------------------------------------------------------------------------


def test_push_repairs_a_narrow_refspec_left_by_an_older_clone(tmp_path, capsys):
    """No re-clone needed: the command that needs the refspec widens it first."""
    remote = _seeded_remote(tmp_path)
    clone = tmp_path / "demo"
    # Exactly what a pre-fix `cgitsync clone` left behind.
    _run_git(
        tmp_path,
        "clone",
        "--branch",
        "main",
        "--single-branch",
        remote.as_posix(),
        clone.as_posix(),
    )
    _identify(clone)
    assert (
        _run_git(clone, "config", "--get", "remote.origin.fetch")
        == "+refs/heads/main:refs/remotes/origin/main"
    )

    snapshot = _write_ready_gts(
        tmp_path / "demo.gts",
        root_path=clone.resolve(),
        commit_sha=_run_git(clone, "rev-parse", "HEAD"),
    )
    assert cli_main(["branch", "create", "apoub", "--gts", str(snapshot)]) == 0
    assert cli_main(["checkout", "apoub", "--gts", str(_latest_gts(clone))]) == 0
    (clone / "mine.txt").write_text("mine\n", encoding="utf-8")
    # As an install does: the memory repository nested in .cgitsync is ignored, never recorded as a gitlink.
    (clone / ".gitignore").write_text("/.cgitsync/\n", encoding="utf-8")
    assert cli_main(["add", "--gts", str(_latest_gts(clone))]) == 0
    assert cli_main(["commit", "mine", "--gts", str(_latest_gts(clone))]) == 0
    assert cli_main(["push", "--gts", str(_latest_gts(clone))]) == 0
    capsys.readouterr()

    assert _run_git(clone, "config", "--get", "remote.origin.fetch") == WIDE_REFSPEC
    assert GitRunner().upstream_ref(clone) == "origin/apoub"
    assert GitRunner().branch_tracking_counts(clone) == (0, 0)


# ---------------------------------------------------------------------------
# 4. A branch somebody else pushed is that branch, not a new one
# ---------------------------------------------------------------------------


def _colleague_pushes(tmp_path: Path, remote: Path, branch: str) -> str:
    """Another clone of *remote* pushes *branch* with real work on it."""
    other = tmp_path / "other"
    _run_git(tmp_path, "clone", remote.as_posix(), other.as_posix())
    _identify(other)
    _run_git(other, "checkout", "-b", branch)
    (other / "theirs.txt").write_text("theirs\n", encoding="utf-8")
    _run_git(other, "add", "theirs.txt")
    _run_git(other, "commit", "-m", "colleague work")
    _run_git(other, "push", "-u", "origin", branch)
    return _run_git(other, "rev-parse", "HEAD")


def test_checkout_joins_a_colleagues_branch_instead_of_forking_its_name(
    cloned_workspace, tmp_path, capsys
):
    """The third and worst symptom: ``checkout`` reported success on the wrong commits.

    ``create_global_branch`` asked only whether the branch existed *locally*,
    so a branch a colleague had pushed was created fresh at our own HEAD —
    ``status`` then read ``READY``/``ALIGNED`` on a branch that shared nothing
    but its name with theirs.
    """
    their_sha = _colleague_pushes(tmp_path, cloned_workspace["remote"], "colleague")
    repo = cloned_workspace["repo"]
    # A pull is what brings their ref here; the wide refspec is what lets it.
    assert cli_main(["pull", str(cloned_workspace["snapshot"])]) == 0
    capsys.readouterr()

    assert cli_main(["checkout", "colleague", "--gts", str(_latest_gts(repo))]) == 0
    capsys.readouterr()

    assert _run_git(repo, "rev-parse", "HEAD") == their_sha
    assert (repo / "theirs.txt").read_text(encoding="utf-8") == "theirs\n"
    # ... and it tracks their branch, so status measures it from the first command.
    assert GitRunner().upstream_ref(repo) == "origin/colleague"


def test_checkout_joins_a_colleagues_branch_with_no_prior_pull(cloned_workspace, tmp_path, capsys):
    """CheckoutForkGuard: `checkout` must not depend on some other command
    having fetched first.

    Unlike the test above, no ``pull`` runs before ``checkout`` — this
    clone has never heard of the colleague's branch, locally or as a
    cached remote-tracking ref, which used to be exactly the shape that
    forked it fresh at HEAD
    (``.agent/.local/.dev/DevTickets/archive/20260918_CheckoutForkGuard_DevPlanTicket.md``).
    """
    their_sha = _colleague_pushes(tmp_path, cloned_workspace["remote"], "never-fetched")
    repo = cloned_workspace["repo"]

    assert cli_main(["checkout", "never-fetched", "--gts", str(cloned_workspace["snapshot"])]) == 0
    capsys.readouterr()

    assert _run_git(repo, "rev-parse", "HEAD") == their_sha
    assert (repo / "theirs.txt").read_text(encoding="utf-8") == "theirs\n"
    assert GitRunner().upstream_ref(repo) == "origin/never-fetched"


def test_checkout_still_creates_a_brand_new_branch_at_head(cloned_workspace, capsys):
    """A name the remote has never heard of is still created where we stand."""
    repo = cloned_workspace["repo"]
    head_before = _run_git(repo, "rev-parse", "HEAD")

    assert cli_main(["checkout", "mine-alone", "--gts", str(cloned_workspace["snapshot"])]) == 0
    capsys.readouterr()

    assert _run_git(repo, "rev-parse", "HEAD") == head_before
    assert _run_git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "mine-alone"
    assert GitRunner().upstream_configured(repo) is False


def test_push_succeeds_even_when_the_cgs_declares_a_branch_the_checkout_is_not_on(tmp_path):
    """DiscoverRoundTrip S1 — investigated, not reproduced.

    The owner's report: ``add``/``commit`` worked, ``push`` did not, against
    a remote that only had ``main``, for a tree whose ``.cgs`` recorded the
    real branch (``branch1``) only as `fallback_branch` — exactly what
    `discover --write` used to draft before F4 (a hand-authored `.cgs` still
    can, and this reproduces that shape directly). Resolving the tree's
    declared chain alone gives every repository a `target_ref_name` of
    ``main`` here, while the real checkout sits on ``branch1``: the
    mismatch S1's three candidate causes are all about.

    It does not reproduce. `restart_tree` — the one path that can bring a
    bare `load()` to `READY` (`push` requires it) — reads each repository's
    *actual* checked-out branch (`git_runner.current_branch`, `operations.py`
    ~L350) and propagates it as the resolved target before `push` ever
    runs, correcting the very mismatch S1 describes. Reaching `push` at all
    without going through that correction is not currently possible through
    the client's own API, which rules out candidate 3 (`git push` itself,
    naming a branch the local repository does not have) and candidate 1
    (branch misalignment, which would have blocked `commit` too, same as
    the ticket's own reasoning already argued). Candidate 2 (behind/diverged
    upstream) needs the owner's own failing `push` output or run log to
    pin down — this harness has no divergent upstream to reproduce against.
    """
    remote = _seeded_remote(tmp_path)
    repo = tmp_path / "work"
    _run_git(tmp_path, "clone", remote.as_posix(), "work")
    _identify(repo)
    _run_git(repo, "checkout", "-b", "branch1")
    (repo / "b.txt").write_text("second\n", encoding="utf-8")
    _run_git(repo, "add", "b.txt")
    _run_git(repo, "commit", "-m", "second")

    cgs_path = repo / "proj.cgs"
    cgs_path.write_text(
        'project = { name = "proj", default_branch = "main" }\n'
        "repos = [\n"
        '    { repository = "github:acme/proj", relative_path = ".", '
        'fallback_branch = "branch1" },\n'
        "]\n",
        encoding="utf-8",
    )

    client = ComplexGitSyncClient()
    client.load(cgs_path)
    assert client.registry.get("root").target_ref_name == "main", (
        "the declared chain alone must still resolve to main — the mismatch"
        " this test starts from"
    )

    restart_tree(client.registry, client.git_runner)

    assert client.registry.get("root").target_ref_name == "branch1"
    assert client.registry.is_ready()
    client.push()  # must not raise

    assert _run_git(remote, "rev-parse", "branch1") == _run_git(repo, "rev-parse", "HEAD")


# ---------------------------------------------------------------------------
# 5. A branch with no upstream next to a remote branch of its name (NoUpstream)
# ---------------------------------------------------------------------------


def _commit(repo_path: Path, name: str) -> None:
    (repo_path / name).write_text(f"{name}\n", encoding="utf-8")
    _run_git(repo_path, "add", name)
    _run_git(repo_path, "commit", "-m", name)


def _untracked_local_twin(cloned_workspace, tmp_path: Path, *, remote_commits: int, local_commits: int) -> Path:
    """The reported state: ``alpha`` on the remote, a local ``alpha`` that tracks nothing."""
    remote = cloned_workspace["remote"]
    repo = cloned_workspace["repo"]
    other = tmp_path / "other"
    _run_git(tmp_path, "clone", remote.as_posix(), other.as_posix())
    _identify(other)
    _run_git(other, "checkout", "-b", "alpha")
    _commit(other, "base.txt")
    _run_git(other, "push", "-u", "origin", "alpha")
    _run_git(repo, "fetch", "origin")
    _run_git(repo, "checkout", "--no-track", "-b", "alpha", "origin/alpha")
    for index in range(remote_commits):
        _commit(other, f"remote{index}.txt")
    if remote_commits:
        _run_git(other, "push", "origin", "alpha")
    for index in range(local_commits):
        _commit(repo, f"local{index}.txt")
    _run_git(repo, "fetch", "origin")
    assert not GitRunner().upstream_configured(repo)
    return repo


def _sync_row(capsys, snapshot: Path) -> list[str]:
    capsys.readouterr()
    assert cli_main(["status", "--gts", str(snapshot)]) == 0
    out = capsys.readouterr().out
    return [line for line in out.splitlines() if line.startswith("demo")][0].split()


@pytest.mark.parametrize(
    ("remote_commits", "local_commits", "sync"),
    [(0, 0, "synced"), (2, 0, "behind(-2)"), (0, 1, "ahead(+1)"), (2, 1, "diverged(+1/-2)")],
)
def test_status_measures_a_branch_with_no_upstream_against_the_remote_branch_of_its_name(
    cloned_workspace, tmp_path, capsys, remote_commits, local_commits, sync
):
    _untracked_local_twin(cloned_workspace, tmp_path, remote_commits=remote_commits, local_commits=local_commits)

    row = _sync_row(capsys, cloned_workspace["snapshot"])

    assert row[4:6] == ["origin/alpha", "(same"], row
    assert row[6] == "name)", row
    assert row[8] == sync, row


def test_status_json_says_the_upstream_is_not_configured(cloned_workspace, tmp_path, capsys):
    import json

    _untracked_local_twin(cloned_workspace, tmp_path, remote_commits=1, local_commits=1)
    capsys.readouterr()
    assert cli_main(["status", "--json", "--gts", str(cloned_workspace["snapshot"])]) == 0
    entry = json.loads(capsys.readouterr().out)["repositories"][0]

    assert entry["upstream_branch"] == "origin/alpha"
    assert entry["upstream_configured"] is False
    assert entry["sync"].startswith("diverged")


def _adopt_checked_out_branch(cloned_workspace) -> Path:
    """The checkout above was made by hand, so `push` refuses the tree (BRANCH_DRIFT): take the live branch back first."""
    assert cli_main(["branch", "adopt", "--apply", "--gts", str(cloned_workspace["snapshot"])]) == 0
    return _latest_gts(cloned_workspace["repo"])


def test_push_refuses_a_diverged_branch_with_no_upstream_before_pushing(cloned_workspace, tmp_path, capsys):
    repo = _untracked_local_twin(cloned_workspace, tmp_path, remote_commits=1, local_commits=1)
    remote = cloned_workspace["remote"]
    before = _run_git(remote, "rev-parse", "alpha")
    snapshot = _adopt_checked_out_branch(cloned_workspace)
    capsys.readouterr()

    assert cli_main(["push", "--gts", str(snapshot)]) != 0

    err = capsys.readouterr().err
    assert "diverged from origin/alpha" in err, err
    assert f"git -C {repo.resolve().as_posix()} merge origin/alpha" in err.replace("\\", "/"), err
    assert _run_git(remote, "rev-parse", "alpha") == before


def test_push_refuses_a_behind_branch_with_no_upstream_and_names_pull(cloned_workspace, tmp_path, capsys):
    _untracked_local_twin(cloned_workspace, tmp_path, remote_commits=1, local_commits=0)
    snapshot = _adopt_checked_out_branch(cloned_workspace)
    capsys.readouterr()

    assert cli_main(["push", "--gts", str(snapshot)]) != 0

    assert "behind origin/alpha by 1" in capsys.readouterr().err


def test_push_of_a_branch_the_remote_does_not_hold_still_sets_the_upstream(cloned_workspace, capsys):
    repo = cloned_workspace["repo"]
    assert cli_main(["branch", "create", "fresh", "--gts", str(cloned_workspace["snapshot"])]) == 0
    assert cli_main(["checkout", "fresh", "--gts", str(_latest_gts(repo))]) == 0
    assert not GitRunner().upstream_configured(repo)

    assert cli_main(["push", "--gts", str(_latest_gts(repo))]) == 0

    assert GitRunner().upstream_ref(repo) == "origin/fresh"


def test_pull_sets_the_upstream_of_a_branch_that_names_none(cloned_workspace, tmp_path):
    repo = cloned_workspace["repo"]
    other = tmp_path / "other"
    _run_git(tmp_path, "clone", cloned_workspace["remote"].as_posix(), other.as_posix())
    _identify(other)
    _commit(other, "ahead.txt")
    _run_git(other, "push", "origin", "main")
    _run_git(repo, "branch", "--unset-upstream", "main")
    assert not GitRunner().upstream_configured(repo)

    assert cli_main(["pull", str(cloned_workspace["snapshot"])]) == 0

    assert GitRunner().upstream_ref(repo) == "origin/main"
    assert GitRunner().branch_tracking_counts(repo) == (0, 0)


def test_checkout_makes_a_remote_branch_track_its_remote(cloned_workspace, tmp_path):
    repo = _untracked_local_twin(cloned_workspace, tmp_path, remote_commits=0, local_commits=0)
    _run_git(repo, "checkout", "main")
    head = _run_git(repo, "rev-parse", "alpha")

    assert cli_main(["checkout", "alpha", "--gts", str(cloned_workspace["snapshot"])]) == 0

    assert GitRunner().upstream_ref(repo) == "origin/alpha"
    assert _run_git(repo, "rev-parse", "alpha") == head
