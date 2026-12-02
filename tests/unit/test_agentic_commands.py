"""``.agent/.local/.dev/scripts/agentic.py`` — the owner commands, listed and checked (SpecTree §5.6, §8).

The script lives in the ``.dev`` mount so that another project starts from the same basis; where that mount is absent
(a plain clone, a user's tree) these tests are skipped.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT_PATH = _ROOT / ".agent" / ".local" / ".dev" / "scripts" / "agentic.py"
if not _SCRIPT_PATH.is_file() or not (_ROOT / ".agent" / ".local" / ".localSpec" / "AgenticManifest.md").is_file():
    pytest.skip("agentic.py lives in the .dev mount, which is not mounted in this checkout", allow_module_level=True)
_SPEC = importlib.util.spec_from_file_location("agentic", _SCRIPT_PATH)
agentic = importlib.util.module_from_spec(_SPEC)
sys.modules["agentic"] = agentic
_SPEC.loader.exec_module(agentic)

_COMMANDS_TABLE = """## Owner commands

| command | does | defined in |
|---|---|---|
| `implement <ticket>` | a | AgentConduct §4.1 |
| `update agent` | b | SpecTree §7 |
| `transfer ticket` | c | AgentConduct §4.4 |
| `write DevPlanTicket <object>` | d | TICKETLIFECYCLE §9.1 |
| `plan <goal>` | e | TICKETLIFECYCLE §9.2 |
"""
_ORDERS = "".join(f"## When the owner says `{c}`\n\nx\n\n" for c in (
    "implement <ticket>", "update agent", "transfer ticket", "write DevPlanTicket <object>", "plan <goal>"))


def test_the_owner_commands_table_is_read_row_by_row():
    assert [c for c, _, _ in agentic.parse_owner_commands(_COMMANDS_TABLE)] == [
        "implement <ticket>", "update agent", "transfer ticket", "write DevPlanTicket <object>", "plan <goal>"]


def test_a_list_and_orders_that_agree_pass():
    assert agentic.run_check_owner_commands(_COMMANDS_TABLE, _ORDERS) == []


def test_a_command_listed_without_orders_fails_and_so_does_the_reverse():
    missing_orders = agentic.run_check_owner_commands(_COMMANDS_TABLE, _ORDERS.replace("`plan <goal>`", "`other`"))
    assert any("'plan <goal>' is listed" in f for f in missing_orders) and any("'other' has orders" in f for f in missing_orders)


def test_a_command_spectree_requires_and_the_table_lacks_fails():
    short = _COMMANDS_TABLE.replace("| `transfer ticket` | c | AgentConduct §4.4 |\n", "")

    failures = agentic.run_check_owner_commands(short, _ORDERS.replace("transfer ticket", "update agent"))

    assert any("'transfer ticket' is required by SpecTree §8" in f for f in failures)


def test_this_projects_owner_commands_and_orders_agree():
    manifest = (_ROOT / agentic.MANIFEST_PATH).read_text(encoding="utf-8")
    session = (_ROOT / agentic.SESSION_PATH).read_text(encoding="utf-8")

    assert agentic.run_check_owner_commands(manifest, session) == []
