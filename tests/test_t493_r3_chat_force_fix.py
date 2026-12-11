"""TASKS-493 R3: the chat branch ``@ai force fix bom ...`` (handlers/bom.py)
runs ``bom_fixer.force_fix_submitted_bom``, a raw SQL write. Its REST twin
``api_force_fix_bom`` is System Manager only (TASKS-475d ruling 1), so the
chat branch is gated the same way: anyone else gets the System Manager
sentence and nothing is written.

TASKS-501 A4 (point 11, coordinator item 6): the raw SQL writer is now not
done by chat at all, for any role: the branch answers the "not by chat"
sentence and writes nothing. The REST twin keeps its System Manager check.

DB-free (tests/conftest.py fakes frappe); no network.
"""

from unittest.mock import MagicMock

import pytest

QUERY = "force fix bom BOM-X493-001 label LBLX493"


@pytest.fixture()
def world(monkeypatch):
    import frappe

    from raven_ai_agent.api import bom_fixer

    state = {"roles": ["AI Agent User"]}
    monkeypatch.setattr(frappe, "get_roles", lambda *a, **k: list(state["roles"]), raising=False)
    fixed = MagicMock(return_value={"success": True, "message": "fixed"})
    monkeypatch.setattr(bom_fixer, "force_fix_submitted_bom", fixed)
    sql = MagicMock(name="sql")
    monkeypatch.setattr(frappe.db, "sql", sql, raising=False)
    monkeypatch.setattr(frappe.db, "commit", MagicMock(name="commit"), raising=False)
    return state, fixed, sql


def _run(confirm=False):
    from raven_ai_agent.api.handlers.bom import BOMMixin

    return BOMMixin()._handle_bom_commands(QUERY, QUERY.lower(), is_confirm=confirm)


@pytest.mark.parametrize("roles", [["AI Agent User"], [], ["Accounts Manager", "AI Agent User"]])
@pytest.mark.parametrize("confirm", [False, True])
def test_a_non_system_manager_is_refused_and_nothing_is_written(world, roles, confirm):
    from raven_ai_agent.api import agent_role

    state, fixed, sql = world
    state["roles"] = roles
    out = _run(confirm)
    from raven_ai_agent.api import chat_guard

    assert out == {"success": False, "error": chat_guard.NOT_BY_CHAT}
    assert agent_role.SYSTEM_MANAGER_REFUSAL != chat_guard.NOT_BY_CHAT
    assert fixed.call_count == 0 and sql.call_count == 0


def test_unreadable_roles_are_refused(world, monkeypatch):
    import frappe

    from raven_ai_agent.api import agent_role

    _, fixed, _ = world
    monkeypatch.setattr(frappe, "get_roles", MagicMock(side_effect=RuntimeError("x")), raising=False)
    from raven_ai_agent.api import chat_guard

    assert _run() == {"success": False, "error": chat_guard.NOT_BY_CHAT}
    assert agent_role.SYSTEM_MANAGER_REFUSAL
    assert fixed.call_count == 0


@pytest.mark.parametrize("confirm", [False, True])
def test_a_system_manager_does_not_reach_the_fixer_by_chat_either(world, confirm):
    from raven_ai_agent.api import chat_guard

    state, fixed, sql = world
    state["roles"] = ["System Manager"]
    assert _run(confirm) == {"success": False, "error": chat_guard.NOT_BY_CHAT}
    assert fixed.call_count == 0 and sql.call_count == 0
