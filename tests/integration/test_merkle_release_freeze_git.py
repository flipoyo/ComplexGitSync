"""`release freeze | load | list` and the release root, on real Git and local bare remotes (MerkleRelease, lane FREEZE, MerkleCore 3.3 to 3.4)."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

from test_release_command import _note, _workspace, sandbox  # noqa: F401  (sandbox is a fixture)
from test_tuto_cgsi1 import _run_git, cgsi1_sandbox  # noqa: F401

from ComplexGitSync.cli import main as cli_main
from ComplexGitSync.merkle import MerkleRoot
from ComplexGitSync.operating_space.operating_space import OperatingSpace

_TAG = "CGSil1-1"
_REPOS = (".", "CGSil2", "CGSih1")


def _body(repo: Path) -> dict:
    text = _run_git(repo, "cat-file", "-p", _TAG)
    return tomllib.loads(text[text.index("[cgitsync_release]") :])


def _retag(repo: Path, edit) -> None:
    """Rewrite the root's annotated release tag with *edit* applied to its message, locally and on its remote."""
    old = _run_git(repo, "cat-file", "-p", _TAG)
    subject, rest = old.split("\n\n", 1)[0], old[old.index("[cgitsync_release]") :]
    _run_git(repo, "tag", "-f", "-a", "--cleanup=verbatim", "-m", f"{subject}\n\n{edit(rest)}", _TAG, f"{_TAG}^{{commit}}")
    _run_git(repo, "push", "--force", "origin", _TAG)


def _released(sandbox, monkeypatch, tmp_path) -> Path:  # noqa: F811
    home = _workspace(sandbox, monkeypatch, tmp_path, "one")
    _note(home, "a first note\n")
    assert cli_main(["release", "freeze", "first"]) == 0
    return home


def _rows(out: str) -> list[dict]:
    return json.loads(out[out.index("[\n") :])


def _heads(home: Path) -> dict[str, str]:
    return {name: _run_git(home / name, "rev-parse", "HEAD") for name in ("CGSil2", "CGSih1")}


def test_the_root_tag_keeps_its_name_and_its_body_holds_the_root_of_the_tagged_commits(sandbox, monkeypatch, tmp_path):  # noqa: F811
    home = _released(sandbox, monkeypatch, tmp_path)

    assert _run_git(sandbox["CGSil1_remote"], "cat-file", "-t", _TAG) == "tag"
    for remote in ("CGSil2_remote", "CGSih1_remote"):
        assert _run_git(sandbox[remote], "cat-file", "-t", _TAG) == "commit"  # a component's tag stays lightweight
    body = _body(home)
    assert body["cgitsync_release"]["release_schema"] == 1
    paths = {row["name"]: row["absolute_path"] for row in body["repo_state"]}
    components = [(".", _run_git(home, "rev-parse", f"{_TAG}^{{commit}}"))]
    for name in ("CGSil2", "CGSih1"):
        components.append((name, _run_git(home / name, "rev-parse", f"{_TAG}^{{commit}}")))
        assert paths[name].endswith(f"/{name}")
    expected = MerkleRoot.release_root(OperatingSpace.id_of("CGSil1"), components)
    assert body["cgitsync_release"]["release_root"] == expected


def test_a_release_loads_and_the_loaded_commits_hash_to_its_root(sandbox, monkeypatch, tmp_path, capsys):  # noqa: F811
    home = _released(sandbox, monkeypatch, tmp_path)
    before = _heads(home)
    _note(home, "later\n")

    assert cli_main(["release", "load", "1"]) == 0
    assert _heads(home) == before


def test_a_body_whose_root_was_edited_is_refused_and_nothing_moves(sandbox, monkeypatch, tmp_path, capsys):  # noqa: F811
    home = _released(sandbox, monkeypatch, tmp_path)
    root = _body(home)["cgitsync_release"]["release_root"]
    _note(home, "later\n")
    _retag(home, lambda text: text.replace(root, "0" * 64))
    heads = _heads(home)
    capsys.readouterr()

    assert cli_main(["release", "load", "1"]) != 0
    assert re.search(r"CGSil1-1 was not loaded: its release root does not hold \(.*\)\. Nothing was moved\.", capsys.readouterr().err)
    assert _heads(home) == heads


def test_a_body_whose_recorded_commit_was_changed_is_refused_and_nothing_moves(sandbox, monkeypatch, tmp_path, capsys):  # noqa: F811
    home = _released(sandbox, monkeypatch, tmp_path)
    recorded = {row["name"]: row["commit_sha"] for row in _body(home)["repo_state"]}["CGSil2"]
    _note(home, "later\n")
    _retag(home, lambda text: text.replace(recorded, "f" * len(recorded)))
    heads = _heads(home)
    capsys.readouterr()

    assert cli_main(["release", "load", "1"]) != 0
    assert re.search(r"was not loaded: its release root does not hold .*Nothing was moved\.", capsys.readouterr().err)
    assert _heads(home) == heads


def _strip_root(text: str) -> str:
    return "".join(line + "\n" for line in text.splitlines() if not line.startswith(("release_root", "release_schema")))


def test_an_older_tag_with_no_root_loads_and_lists_an_empty_cell(sandbox, monkeypatch, tmp_path, capsys):  # noqa: F811
    home = _released(sandbox, monkeypatch, tmp_path)
    before = _heads(home)
    _retag(home, _strip_root)
    _note(home, "later\n")
    capsys.readouterr()

    assert cli_main(["release", "list", "--json"]) == 0
    assert _rows(capsys.readouterr().out)[0]["release_root"] == ""
    assert cli_main(["release", "load", "1"]) == 0
    assert _heads(home) == before


def test_list_shows_the_first_12_hex_of_the_root(sandbox, monkeypatch, tmp_path, capsys):  # noqa: F811
    home = _released(sandbox, monkeypatch, tmp_path)
    root = _body(home)["cgitsync_release"]["release_root"]
    capsys.readouterr()

    assert cli_main(["release", "list", "--json"]) == 0
    assert _rows(capsys.readouterr().out)[0]["release_root"] == root[:12]
    assert cli_main(["release", "list"]) == 0
    out = capsys.readouterr().out
    assert any(line.startswith("TAG") and "ROOT" in line for line in out.splitlines())
    assert root[:12] in out


def test_loading_an_older_release_into_a_tree_that_gained_a_repository_ends_without_error(sandbox, monkeypatch, tmp_path, capsys):  # noqa: F811
    import tomli_w

    from ComplexGitSync.tree.gts_document import GtsDocument

    home = _released(sandbox, monkeypatch, tmp_path)

    def older(text: str) -> str:
        """The release as it would have been before CGSih1 joined the project: one row fewer, and a root that holds for the rest."""
        body = tomllib.loads(text)
        body["repo_state"] = [row for row in body["repo_state"] if row["name"] != "CGSih1"]
        components = [(row["absolute_path"].removeprefix("$CGSTREE").lstrip("/") or ".", row["commit_sha"]) for row in body["repo_state"]]
        body["cgitsync_release"].update(release_root=MerkleRoot.release_root(OperatingSpace.id_of("CGSil1"), components))
        document = GtsDocument.unmeasured({key: value for key, value in body.items() if key != "cgitsync_release"})
        document.ensure_snapshot_hash()
        return tomli_w.dumps({"cgitsync_release": body["cgitsync_release"], **document.to_dict()})

    _retag(home, older)
    two = _workspace(sandbox, monkeypatch, tmp_path, "two")  # never saw the release: its State comes from the tag
    capsys.readouterr()

    assert cli_main(["release", "load", "1"]) == 0
    assert "CGSih1" in capsys.readouterr().out.split("Not in the release, left as they were:")[1]
    assert (two / "CGSil2" / "notes.txt").read_text(encoding="utf-8") == "a first note\n"
