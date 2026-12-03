"""Tests for tree/memory/pending_self_history.py."""

from __future__ import annotations

from pathlib import Path

from ComplexGitSync.tree.memory.pending_self_history import PendingSelfHistory


def _pending(cgitsync: Path, names: list[str]) -> None:
    directory = cgitsync / ".self-history"
    directory.mkdir(parents=True)
    for name in names:
        (directory / name).write_text("x = 1\n", encoding="utf-8")


def test_count_and_note_when_not_declared(tmp_path: Path) -> None:
    _pending(tmp_path, ["a.toml", "b.toml"])
    pending = PendingSelfHistory(tmp_path)
    assert pending.count() == 2
    assert not pending.declared()
    assert pending.note() == (
        "note: 2 self-history record(s) exist only in this Operating Space; "
        "no .self-history repository is adopted, so they are not pushed. "
        "Adopt it with 'cgitsync self-history adopt'."
    )


def test_fold_without_mount_moves_nothing(tmp_path: Path) -> None:
    _pending(tmp_path, ["a.toml"])
    assert PendingSelfHistory(tmp_path).fold() == 0
    assert (tmp_path / ".self-history" / "a.toml").exists()
    assert not (tmp_path / ".memory").exists()


def test_fold_declared_moves_and_silences_note(tmp_path: Path) -> None:
    _pending(tmp_path, ["a.toml", "b.toml"])
    mount = tmp_path / ".memory" / ".self-history"
    (mount / ".git").mkdir(parents=True)
    pending = PendingSelfHistory(tmp_path)
    assert pending.declared()
    assert pending.note() is None
    assert pending.fold() == 2
    assert (mount / "a.toml").exists() and (mount / "b.toml").exists()
    assert not (tmp_path / ".self-history").exists()
    assert pending.count() == 0


def test_note_none_when_nothing_pending(tmp_path: Path) -> None:
    assert PendingSelfHistory(tmp_path).count() == 0
    assert PendingSelfHistory(tmp_path).note() is None
