"""TASKS-493 R4: the migration-fixer skill's legacy chat commands
(``fix folio``, ``scan migration``, ``compare folio``, ``migration report``)
call the fixer, while every REST function in ``skills/migration_fixer/api.py``
is System Manager only. The skill now asks the same: anyone else gets the
System Manager sentence and the fixer is not called (``fix_quotation`` writes
with ``confirm``). Direct and through the framework's SkillRouter.

DB-free (tests/conftest.py fakes frappe); no network.
"""

from unittest.mock import MagicMock

import pytest

COMMANDS = {
    "fix folio 00752 confirm": "fix_quotation",
    "fix folio 00752": "fix_quotation",
    "scan migration 2024": "scan_range",
    "scan migration from 00800 to 00850": "scan_range",
    "migration report 2025": "generate_report",
}


@pytest.fixture()
def world(monkeypatch):
    import frappe

    from raven_ai_agent.skills.migration_fixer import api, fixer

    state = {"roles": ["AI Agent User"]}
    monkeypatch.setattr(frappe, "get_roles", lambda *a, **k: list(state["roles"]), raising=False)
    monkeypatch.setattr(frappe, "conf", MagicMock(), raising=False)  # the fixer's paths
    monkeypatch.setattr(frappe, "get_all", MagicMock(return_value=[]), raising=False)
    if not hasattr(frappe, "logger"):
        monkeypatch.setattr(frappe, "logger", MagicMock(return_value=MagicMock()), raising=False)
    calls = []

    def spy(name, answer):
        def f(*a, **k):
            calls.append(name)
            return answer

        return f

    monkeypatch.setattr(fixer.MigrationFixer, "fix_quotation", spy("fix_quotation", {"changes": []}))
    monkeypatch.setattr(fixer.MigrationFixer, "scan_range", spy("scan_range", {}))
    monkeypatch.setattr(fixer.MigrationFixer, "generate_report", spy("generate_report", "REPORT"))
    monkeypatch.setattr(api, "compare_folio_internal", spy("compare", {"error": "x"}))
    sql = MagicMock(name="sql")
    monkeypatch.setattr(frappe.db, "sql", sql, raising=False)
    return state, calls, sql


def _skill():
    from raven_ai_agent.skills.migration_fixer.skill import MigrationFixerSkill

    return MigrationFixerSkill()


@pytest.mark.parametrize("roles", [["AI Agent User"], [], ["Accounts Manager", "AI Agent User"]])
@pytest.mark.parametrize("query", sorted(COMMANDS) + ["compare folio 00752"])
def test_a_non_system_manager_is_refused(world, roles, query):
    from raven_ai_agent.api import agent_role

    state, calls, sql = world
    state["roles"] = roles
    out = _skill().handle(query)
    assert out["handled"] is True and out["response"] == agent_role.SYSTEM_MANAGER_REFUSAL
    assert calls == [] and sql.call_count == 0


def test_unreadable_roles_are_refused(world, monkeypatch):
    import frappe

    from raven_ai_agent.api import agent_role

    _, calls, _ = world
    monkeypatch.setattr(frappe, "get_roles", MagicMock(side_effect=RuntimeError("x")), raising=False)
    assert _skill().handle("fix folio 00752 confirm")["response"] == agent_role.SYSTEM_MANAGER_REFUSAL
    assert calls == []


@pytest.mark.parametrize("query,called", sorted(COMMANDS.items()) + [("compare folio 00752", "compare")])
def test_a_system_manager_reaches_the_fixer(world, query, called):
    state, calls, _ = world
    state["roles"] = ["System Manager"]
    _skill().handle(query)
    assert calls == [called]


def test_through_the_skill_router(world):
    from raven_ai_agent.api import agent_role
    from raven_ai_agent.skills.framework import SkillRouter, get_registry

    state, calls, _ = world
    router = SkillRouter(get_registry(), None)
    router._learner = MagicMock(get_confidence_boost=MagicMock(return_value=0.0))
    out = router.route("fix folio 00752 confirm")
    assert out["skill"] == "migration-fixer"
    assert out["response"] == agent_role.SYSTEM_MANAGER_REFUSAL and calls == []
    state["roles"] = ["System Manager"]
    router.route("fix folio 00752 confirm")
    assert calls == ["fix_quotation"]


# --- TASKS-493 R11: the exported chat handler of api.py -----------------------
@pytest.mark.parametrize("query,fn", [
    ("fix folio 00752 confirm", "fix_folio"),
    ("scan migration 2024", "scan_migration"),
    ("compare folio 00752", "compare_folio_internal"),
    ("migration report 2025", "MigrationFixer"),
])
def test_handle_migration_command_is_system_manager_only(world, monkeypatch, query, fn):
    import frappe

    from raven_ai_agent.skills.migration_fixer import api

    state, _, sql = world
    seen = []

    def spy(*a, **k):
        seen.append(fn)
        return MagicMock(generate_report=lambda **kw: "R") if fn == "MigrationFixer" else (
            {"error": "x"} if fn == "compare_folio_internal" else "done")

    monkeypatch.setattr(api, fn, spy)
    for roles in (["AI Agent User"], [], ["Accounts Manager"]):
        state["roles"] = roles
        with pytest.raises(frappe.PermissionError):
            api.handle_migration_command(query)
    assert seen == [] and sql.call_count == 0
    state["roles"] = ["System Manager"]
    api.handle_migration_command(query)
    assert seen == [fn]
