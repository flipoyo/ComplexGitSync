"""DataRoundTrip — ``push``, ``pull``, ``release``, ``status`` and ``add`` run the data steps in order.

Real Git on local bare remotes, with a fake backend that answers each question as the test asks and
records every call beside every Git push and tag. No DVC, no network: this is the orchestration, which
CI runs in the default environment. The same commands against real DVC are ``test_data_round_trip``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

import pytest
from support.data_tree import DataTree, git, isolate, ledger, states
from support.fake_data_backend import FakeDataBackend

from ComplexGitSync.errors import DataNotReadyError, GitSyncError
from ComplexGitSync.tree.data_result import DataPlan, DataResult, DataStatus
from ComplexGitSync.tree.operations.partial_failure import TreePartialFailure
from ComplexGitSync.tree.operations.push_outcome import PushNotComplete

OUTPUT, INPUT = "root:results", "root:forcing"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    isolate(monkeypatch, tmp_path)


@dataclass
class Asked(FakeDataBackend):
    """The fake, answering per question and repository: ``{("offline", "root:forcing"): DIRTY}``.

    A key's first part is a method name, or ``offline`` / ``online`` for the two inspections.
    """

    answers: dict[tuple[str, str], DataStatus] = field(default_factory=dict)
    plans: dict[str, DataPlan] = field(default_factory=dict)

    def _answer(self, method, repo, **arguments):
        done = super()._answer(method, repo, **arguments)
        question = method if method != "inspect" else ("offline" if arguments["offline"] else "online")
        state = self.answers.get((question, repo.repo_id), done.state)
        said = (f"{repo.repo_id}.dvc: not in the remote",) if state is DataStatus.MISSING_CACHE else ()
        return DataResult(state, retry_safe=True, diagnostics=said)

    def plan_add(self, repo, paths):
        super().plan_add(repo, paths)
        return self.plans.get(repo.repo_id, DataPlan(steps=("update",)))

    def asked(self, method, repo_id=None):
        return [args for name, label, args in self.calls if name == method and repo_id in (None, label)]


def _workspace(tmp_path, monkeypatch, *, with_input=False, **kwargs):
    """An installed tree and the fake behind it, its record starting after the install."""
    tree = DataTree.make(tmp_path, with_input=with_input, **kwargs)
    fake = Asked()
    client, root = tree.install(monkeypatch, backend=lambda: fake)
    fake.calls.clear()
    return tree, client, root, fake


def _watch_git(monkeypatch, client, fake):
    """Put each Git push, tag and commit in the fake's own record, so their order can be read."""
    kind = type(client.git_runner)
    for name in ("push", "create_tag", "create_annotated_tag", "commit"):
        real = getattr(kind, name)

        def recorded(runner, path, *args, _real=real, _name=name, **kwargs):
            fake.calls.append((f"git {_name}", path.name, {}))
            return _real(runner, path, *args, **kwargs)

        monkeypatch.setattr(kind, name, recorded)


def _change(root, repo="results", text="new\n"):
    (root / repo / "notes.txt").write_text(text, encoding="utf-8")


def _commit(client, message="change"):
    client.add()
    client.commit(message)


# --- push ------------------------------------------------------------------------------


def test_push_publishes_each_output_before_its_git_push_and_never_an_input(tmp_path, monkeypatch):
    tree, client, root, fake = _workspace(tmp_path, monkeypatch, with_input=True)
    _change(root)
    _commit(client)
    fake.calls.clear()
    _watch_git(monkeypatch, client, fake)

    client.push()

    order = [(method, label) for method, label, _ in fake.calls if method in ("publish", "git push")]
    assert order.index(("publish", OUTPUT)) < order.index(("git push", "results"))
    assert fake.asked("publish", INPUT) == []
    assert fake.asked("publish", OUTPUT) == [{"revisions": ("main",)}]
    assert tree.remote_head("results") == git(root / "results", "rev-parse", "HEAD")


def test_changed_data_in_an_output_warns_and_the_committed_version_is_pushed(tmp_path, monkeypatch):
    tree, client, root, fake = _workspace(tmp_path, monkeypatch)
    _change(root)
    _commit(client)
    fake.answers[("offline", OUTPUT)] = DataStatus.DIRTY

    with pytest.warns(UserWarning, match=r"results \(output\)"):
        client.push()

    assert tree.remote_head("results") == git(root / "results", "rev-parse", "HEAD")


@pytest.mark.parametrize("state", [DataStatus.DIRTY, DataStatus.UNSUPPORTED, DataStatus.FAILED, DataStatus.UNKNOWN])
def test_an_input_changed_or_unchecked_refuses_the_whole_push_before_anything_is_written(
    tmp_path, monkeypatch, state,
):
    tree, client, root, fake = _workspace(tmp_path, monkeypatch, with_input=True)
    _change(root)
    _commit(client)
    before = (tree.remote_head("results"), states(root), ledger(root))
    fake.calls.clear()
    fake.answers[("offline", INPUT)] = state
    _watch_git(monkeypatch, client, fake)

    with pytest.raises(GitSyncError, match=r"push refused.*\n  forcing \(input\)"):
        client.push()

    assert (tree.remote_head("results"), states(root), ledger(root)) == before
    assert not [call for call in fake.calls if call[0] in ("publish", "git push", "git commit")]


@pytest.mark.parametrize("state", [DataStatus.NOT_MATERIALIZED, DataStatus.MISSING_CACHE])
def test_data_never_fetched_is_not_a_change(tmp_path, monkeypatch, state):
    _, client, _, fake = _workspace(tmp_path, monkeypatch, with_input=True)
    fake.answers[("offline", INPUT)] = state

    client.push()


def test_a_pointer_found_nowhere_refuses_the_push_and_names_it(tmp_path, monkeypatch):
    tree, client, root, fake = _workspace(tmp_path, monkeypatch)
    _change(root)
    _change(root, ".", "root too\n")
    _commit(client)
    before = (tree.remote_head("root"), tree.remote_head("results"))
    fake.answers[("online", OUTPUT)] = DataStatus.MISSING_CACHE

    with pytest.raises(GitSyncError, match=r"no repository was pushed(?s:.)*results(?s:.)*not in the remote"):
        client.push()

    assert (tree.remote_head("root"), tree.remote_head("results")) == before
    assert fake.asked("publish") == []


def test_data_that_does_not_publish_holds_back_its_refs_as_a_partial_failure(tmp_path, monkeypatch):
    tree, client, root, fake = _workspace(tmp_path, monkeypatch)
    _change(root)
    _commit(client)
    before = tree.remote_head("results")
    fake.answers[("publish", OUTPUT)] = DataStatus.REMOTE_UNAVAILABLE

    with pytest.raises(PushNotComplete) as failure:
        client.push()

    [failed] = [o for o in failure.value.outcomes if o.result == "failed"]  # a push tries every repository, then names the ones it could not push
    assert failed.name == "results" and "its refs were not pushed" in failed.reason
    assert tree.remote_head("results") == before


@pytest.mark.parametrize("held", [
    DataStatus.REMOTE_UNAVAILABLE, DataStatus.FAILED, DataStatus.UNKNOWN, DataStatus.DIRTY, DataStatus.MISSING_CACHE])
def test_a_successful_publication_is_not_enough_unless_the_remote_is_verified(tmp_path, monkeypatch, held):
    """``dvc push`` exits 0 for data found nowhere, and the check before the push may not have run."""
    tree, client, root, fake = _workspace(tmp_path, monkeypatch)
    _change(root)
    _commit(client)
    before = tree.remote_head("results")
    fake.answers[("online", OUTPUT)] = DataStatus.REMOTE_UNAVAILABLE
    fake.answers[("verify_release", OUTPUT)] = held

    with pytest.raises(PushNotComplete, match="not verified on the remote, so its refs were not pushed"):
        client.push()

    assert tree.remote_head("results") == before
    assert fake.asked("publish", OUTPUT)


def test_with_data_on_the_root_it_is_published_before_the_roots_refs(tmp_path, monkeypatch):
    _, client, root, fake = _workspace(tmp_path, monkeypatch, on_root=True)
    _change(root, ".")
    _commit(client)
    fake.calls.clear()
    _watch_git(monkeypatch, client, fake)

    client.push()

    order = [method for method, label, _ in fake.calls
             if method in ("publish", "git push") and label in ("root", "twin")]
    assert order == ["publish", "git push"]


# --- release freeze --------------------------------------------------------------------


def _frozen_nothing(tree, root, before):
    assert (git(root / "results", "rev-parse", "HEAD"), tree.remote_head("results"),
            states(root), ledger(root)) == before
    assert all(tree.remote_tags(name) == [] for name in tree.remotes)
    assert git(root / "results", "tag", "--list") == ""


@pytest.mark.parametrize(("question", "state"), [
    ("offline", DataStatus.DIRTY),
    ("offline", DataStatus.UNSUPPORTED),
    ("online", DataStatus.REMOTE_UNAVAILABLE),
    ("online", DataStatus.MISSING_CACHE),
])
def test_a_freeze_that_may_not_start_writes_nothing_at_all(tmp_path, monkeypatch, question, state):
    tree, client, root, fake = _workspace(tmp_path, monkeypatch)
    _change(root)
    before = (git(root / "results", "rev-parse", "HEAD"), tree.remote_head("results"), states(root), ledger(root))
    fake.answers[(question, OUTPUT)] = state

    with pytest.raises(GitSyncError, match=r"release freeze refused.*(?s:.)*results"):
        client.freeze_release("first", force_tag="r1")

    _frozen_nothing(tree, root, before)


def test_a_freeze_verifies_the_final_commits_before_any_git_push_or_tag(tmp_path, monkeypatch):
    tree, client, root, fake = _workspace(tmp_path, monkeypatch, with_input=True)
    _change(root)
    _watch_git(monkeypatch, client, fake)

    client.freeze_release("first", force_tag="r1")

    methods = [method for method, _, _ in fake.calls]
    first_git = min(methods.index(name) for name in ("git push", "git create_tag", "git create_annotated_tag"))
    assert max(i for i, method in enumerate(methods) if method == "verify_release") < first_git
    assert {label for method, label, _ in fake.calls if method == "verify_release"} == {OUTPUT, INPUT}
    assert fake.asked("publish", INPUT) == []
    # a freeze never records data itself
    assert fake.asked("prepare_staging") == [] and fake.asked("pre_git_commit") == []
    assert fake.asked("verify_release", OUTPUT)[0]["revision"] == git(root / "results", "rev-parse", "HEAD")
    assert tree.remote_tags("results") == ["twin-r1"] and tree.remote_tags("root") == ["twin-r1"]


def test_a_freeze_that_cannot_verify_keeps_its_commits_and_pushes_tags_and_releases_nothing(
    tmp_path, monkeypatch,
):
    tree, client, root, fake = _workspace(tmp_path, monkeypatch)
    _change(root)
    head, remote = git(root / "results", "rev-parse", "HEAD"), tree.remote_head("results")
    fake.answers[("verify_release", OUTPUT)] = DataStatus.DIRTY

    with pytest.raises(TreePartialFailure, match="No release was tagged, pushed to Git or recorded"):
        client.freeze_release("first", force_tag="r1")

    assert git(root / "results", "rev-parse", "HEAD") != head
    assert tree.remote_head("results") == remote
    assert all(tree.remote_tags(name) == [] for name in tree.remotes)
    assert [row for row in client.list_releases()] == []


def _private_output(tmp_path, monkeypatch):
    """An output outside ``push``'s own scope, which only the freeze commits and pushes."""
    tree, client, root, fake = _workspace(tmp_path, monkeypatch, private_output=True)
    results = client.get_dependency_registry().get(OUTPUT)
    assert results.effective_private and results.effective_writable
    branch = git(root / "results", "branch", "--show-current")
    return tree, client, root, fake, branch


def test_a_private_output_the_freeze_commits_is_published_and_its_branch_pushed(tmp_path, monkeypatch):
    tree, client, root, fake, branch = _private_output(tmp_path, monkeypatch)
    _change(root)
    _watch_git(monkeypatch, client, fake)

    client.freeze_release("first", force_tag="r1")

    order = [(method, label) for method, label, _ in fake.calls if method in ("verify_release", "git push")]
    assert order.index(("verify_release", OUTPUT)) < order.index(("git push", "results"))
    assert tree.remote_head("results", branch) == git(root / "results", "rev-parse", "HEAD")


@pytest.mark.parametrize("failing", ["publish", "verify_release"])
def test_a_resumed_freeze_pushes_the_branch_an_earlier_run_committed(tmp_path, monkeypatch, failing):
    tree, client, root, fake, branch = _private_output(tmp_path, monkeypatch)
    _change(root)
    fake.answers[(failing, OUTPUT)] = DataStatus.REMOTE_UNAVAILABLE
    with pytest.raises(TreePartialFailure):
        client.freeze_release("first", force_tag="r1")
    committed = git(root / "results", "rev-parse", "HEAD")
    assert tree.remote_branches("results").get(branch) != committed
    fake.answers.clear()

    client.freeze_release("first", force_tag="r1")

    assert git(root / "results", "rev-parse", "HEAD") == committed
    assert tree.remote_head("results", branch) == committed
    assert tree.remote_tags("results") == ["twin-r1"]


def test_a_pull_that_brings_the_first_data_declaration_still_checks_it_before_the_freeze_goes_on(
    tmp_path, monkeypatch,
):
    tree, client, root, fake = _workspace(tmp_path, monkeypatch)
    client.get_dependency_registry().get(OUTPUT).data = None  # the loaded tree predates the declaration
    real_pull = client.pull

    def pull_reading_the_cgs(source, **kwargs):
        return real_pull(tree.cgs, **kwargs)

    monkeypatch.setattr(client, "pull", pull_reading_the_cgs)
    fake.answers[("offline", OUTPUT)] = DataStatus.DIRTY

    with pytest.raises(GitSyncError, match="release freeze refused; the commits this freeze made are kept"):
        client.freeze_release("first", force_tag="r1")

    assert all(tree.remote_tags(name) == [] for name in tree.remotes)


# --- pull and restore --------------------------------------------------------------------


def test_pull_checks_before_git_and_fetches_the_final_revision_after_it(tmp_path, monkeypatch):
    tree, client, root, fake = _workspace(tmp_path, monkeypatch)
    other, other_root = tree.install(monkeypatch, "two", backend=Asked)
    _change(other_root)
    _commit(other)
    other.push()
    monkeypatch.chdir(root)
    monkeypatch.setenv("CGSHOME", str(root))
    seen = []
    real = fake.materialize
    monkeypatch.setattr(fake, "materialize", lambda repo, **kw: (
        seen.append(git(root / "results", "rev-parse", "HEAD")), real(repo, **kw))[1])
    fake.calls.clear()

    client.pull(tree.cgs)

    assert [m for m, label, _ in fake.calls if label == OUTPUT] == ["pre_git_change", "configure", "materialize"]
    assert seen == [tree.remote_head("results")]


def test_pull_warns_of_unsaved_data_and_still_runs(tmp_path, monkeypatch):
    tree, client, _, fake = _workspace(tmp_path, monkeypatch)
    fake.answers[("pre_git_change", OUTPUT)] = DataStatus.DIRTY

    with pytest.warns(UserWarning, match="results: its data is not saved"):
        client.pull(tree.cgs)


def test_a_pull_that_cannot_fetch_keeps_git_and_names_the_command(tmp_path, monkeypatch):
    tree, client, root, fake = _workspace(tmp_path, monkeypatch)
    other, other_root = tree.install(monkeypatch, "two", backend=Asked)
    _change(other_root)
    _commit(other)
    other.push()
    monkeypatch.chdir(root)
    monkeypatch.setenv("CGSHOME", str(root))
    fake.answers[("materialize", OUTPUT)] = DataStatus.MISSING_CACHE

    with pytest.raises(DataNotReadyError, match=r"NOT_READY(?s:.)*results(?s:.)*run 'cgitsync pull'"):
        client.pull(tree.cgs)

    assert git(root / "results", "rev-parse", "HEAD") == tree.remote_head("results")


@pytest.mark.parametrize("command", ["bootstrap", "initialise"])
def test_an_install_from_a_cgs_that_cannot_fetch_still_finishes_and_says_so(tmp_path, monkeypatch, command):
    tree = DataTree.make(tmp_path)
    fake = Asked(answers={("materialize", OUTPUT): DataStatus.REMOTE_UNAVAILABLE})
    if command == "bootstrap":
        client, _ = tree.install(monkeypatch, backend=lambda: fake)
    else:
        root = tmp_path / "nested" / "twin"
        root.parent.mkdir()
        git(root.parent, "clone", "-q", str(tree.remotes["root"]), "twin")
        client = tree.client(monkeypatch, lambda: fake)
        from ComplexGitSync.orchestre.installer import Installer
        from ComplexGitSync.tree.settings import UseCase
        monkeypatch.setattr(Installer, "_use_case_of", lambda self, cgshome: UseCase.NESTED)
        client.initialise_cgs(tree.cgs, output_path=root.parent)

    (report,) = client.data_reports
    assert report.state is DataStatus.REMOTE_UNAVAILABLE
    assert report.diagnostics[-1] == "data missing: run 'cgitsync pull' once the cause is fixed"


def _released(tmp_path, monkeypatch):
    tree, client, root, fake = _workspace(tmp_path, monkeypatch)
    _change(root, text="released\n")
    client.freeze_release("first", force_tag="r1")
    _change(root, text="later\n")
    _commit(client)
    client.push()
    return tree, client, root, fake


def test_a_release_load_that_cannot_fetch_is_not_ready_and_says_to_load_it_again(tmp_path, monkeypatch):
    _, client, root, fake = _released(tmp_path, monkeypatch)
    fake.answers[("materialize", OUTPUT)] = DataStatus.MISSING_CACHE

    with pytest.raises(DataNotReadyError, match=r"run 'cgitsync release load twin-r1'"):
        client.load_release("r1")

    assert (root / "results" / "notes.txt").read_text(encoding="utf-8") == "released\n"


def test_a_release_load_fetches_the_data_its_state_declares_whatever_the_loaded_tree_says(tmp_path, monkeypatch):
    _, client, _, fake = _released(tmp_path, monkeypatch)
    client.get_dependency_registry().get(OUTPUT).data = None  # a workspace that predates the declaration
    fake.answers[("materialize", OUTPUT)] = DataStatus.MISSING_CACHE
    fake.calls.clear()

    with pytest.raises(DataNotReadyError, match="results"):
        client.load_release("r1")

    assert fake.asked("materialize", OUTPUT)
    state = client.loaded_snapshot_path.read_text(encoding="utf-8")
    assert 'backend = "dvc"' in state  # the State written after the load keeps the declaration


def test_a_bootstrap_from_a_state_that_cannot_fetch_is_not_ready_and_the_state_loads_again(
    tmp_path, monkeypatch,
):
    tree, client, root, _ = _released(tmp_path, monkeypatch)
    state = client.loaded_snapshot_path
    fake = Asked(answers={("materialize", OUTPUT): DataStatus.MISSING_CACHE})
    other = tree.client(monkeypatch, lambda: fake)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CGSHOME")

    with pytest.raises(DataNotReadyError) as refused:
        other.bootstrap(state, "twin", cgs_path=tmp_path / "restored")

    name = str(refused.value).split("cgitsync release load ")[1].split("'")[0]
    restored = tmp_path / "restored" / "twin"
    assert restored.as_posix() in str(refused.value)
    fake.answers.clear()
    monkeypatch.chdir(restored)
    monkeypatch.setenv("CGSHOME", str(restored))
    other.load_release(name)


# --- status and view-tree --------------------------------------------------------------------


def test_status_shows_a_data_column_asked_offline_and_view_tree_marks_the_repository(tmp_path, monkeypatch):
    _, client, _, fake = _workspace(tmp_path, monkeypatch, with_input=True)
    fake.answers[("offline", OUTPUT)] = DataStatus.DIRTY
    fake.calls.clear()

    table = client.status()

    header = next(line for line in table.splitlines() if line.startswith("REPOSITORY"))
    assert header.endswith("DATA") and "legend: DATA" in table
    by_name = {line.split()[0]: line.split()[-1] for line in table.splitlines()
               if line.split() and line.split()[0] in ("results", "forcing", "twin")}
    assert by_name == {"results": "dirty", "forcing": "ready", "twin": "-"}
    assert [args["offline"] for args in fake.asked("inspect")] == [True, True]
    payload = json.loads(client.status_json())
    assert {r["name"]: r["data"] for r in payload["repositories"]} == {
        "results": "dirty", "forcing": "ready", "twin": None}
    assert [line.split()[-1] for line in client.view_tree().splitlines()].count("[DVC]") == 2


def test_a_git_only_status_has_no_data_column_or_field(tmp_path, monkeypatch):
    _, client, _, fake = _workspace(tmp_path, monkeypatch, data=False)

    assert "DATA" not in client.status() and "[DVC]" not in client.view_tree()
    assert all("data" not in repo for repo in json.loads(client.status_json())["repositories"])
    client.push()
    client.freeze_release("first", force_tag="r1")
    assert fake.calls == []


# --- add --------------------------------------------------------------------------------


@pytest.mark.parametrize("data", [False, True])
def test_a_git_path_named_twice_is_staged_and_reported_as_before(tmp_path, monkeypatch, data):
    _, client, root, _ = _workspace(tmp_path, monkeypatch, data=data)
    (root / "notes.txt").write_text("x\n", encoding="utf-8")

    client.add(paths=["notes.txt", "notes.txt"])

    assert [o.detail for o in client.last_write_outcomes] == ["staged notes.txt notes.txt"]


def test_add_updates_the_data_then_stages_the_pointer_and_never_the_bytes(tmp_path, monkeypatch):
    _, client, root, fake = _workspace(tmp_path, monkeypatch)
    results = root / "results"
    (results / "big.nc").write_text("bytes\n", encoding="utf-8")
    (results / "big.nc.dvc").write_text("pointer\n", encoding="utf-8")
    fake.plans[OUTPUT] = DataPlan(paths=("big.nc",), steps=("update",), owned=("big.nc",),
                                  metadata=("big.nc.dvc", ".gitignore"))

    client.add(paths=["results/big.nc"])

    assert git(results, "diff", "--cached", "--name-only") == "big.nc.dvc"
    assert fake.methods() == ["plan_add", "plan_add", "prepare_staging"]


def test_add_with_a_refused_path_stages_nothing(tmp_path, monkeypatch):
    _, client, root, fake = _workspace(tmp_path, monkeypatch)
    _change(root, ".")
    _change(root)
    fake.plans[OUTPUT] = DataPlan(refused=("notes.txt is a pipeline output",))

    with pytest.raises(GitSyncError, match="add refused; nothing was added or staged"):
        client.add(paths=["notes.txt", "results/notes.txt"])

    assert git(root, "diff", "--cached", "--name-only") == ""
    assert fake.asked("prepare_staging") == []


def test_add_never_touches_an_inputs_data(tmp_path, monkeypatch):
    _, client, root, fake = _workspace(tmp_path, monkeypatch, with_input=True)
    fake.plans[INPUT] = DataPlan(paths=("in.nc",), steps=("update",), owned=("in.nc",))

    with pytest.raises(GitSyncError, match="data of an input"):
        client.add(paths=["forcing/in.nc"])
    client.add()
    client.add(all_writable=True)

    assert fake.asked("prepare_staging", INPUT) == []
    assert len(fake.asked("prepare_staging", OUTPUT)) == 2


def test_add_that_cannot_update_the_data_says_so_and_stages_the_rest(tmp_path, monkeypatch):
    _, client, root, fake = _workspace(tmp_path, monkeypatch)
    _change(root)
    fake.answers[("prepare_staging", OUTPUT)] = DataStatus.UNSUPPORTED

    with pytest.warns(UserWarning, match="results: data not updated: unsupported"):
        client.add()

    assert git(root / "results", "diff", "--cached", "--name-only") == "notes.txt"
    assert "data not updated" in " ".join(o.detail for o in client.last_write_outcomes)
