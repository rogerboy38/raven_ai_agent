"""TASKS-501 F6: the V1 TaskValidator honours the AI Skill Registry switch
(either spelling) where it calls a skill directly: `fix folio` (the
migration fixer) and the data-quality-scanner fallback. Off: one bilingual
sentence, the skill is not called.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network.
"""

from unittest.mock import MagicMock

import pytest

from t501_fakes import World


@pytest.fixture()
def v(monkeypatch):
    w = World(monkeypatch, roles=["System Manager", "AI Agent User"])
    from raven_ai_agent.agents import task_validator as tv
    from raven_ai_agent.skills.migration_fixer import skill as mf

    w.migration = []
    monkeypatch.setattr(mf.MigrationFixerSkill, "__init__", lambda self, agent=None: None)
    monkeypatch.setattr(mf.MigrationFixerSkill, "handle",
                        lambda self, q, c=None: w.migration.append(q) or {"response": "migration answered"})
    monkeypatch.setattr(tv.TaskValidator, "_write_command", lambda self, q: None)
    val = tv.TaskValidator.__new__(tv.TaskValidator)
    val.scanner = MagicMock()
    val.scanner.handle = MagicMock(return_value={"handled": True, "response": "scanned"})
    val.w = w
    return val


def _off(v, rows):
    v.w.frappe.get_all.side_effect = lambda doctype, **kw: list(rows) if doctype == "AI Skill Registry" else []


@pytest.mark.parametrize("row", ["migration_fixer", "migration-fixer", "Migration Fixer"])
def test_fix_folio_honours_the_switch(v, row):
    from raven_ai_agent.agents.task_validator import SKILL_OFF

    _off(v, [row])
    out = v.handle("fix folio 00752", {})
    assert out["error"] == SKILL_OFF.format(skill="migration-fixer") and v.w.migration == []


def test_fix_folio_on_reaches_the_skill(v):
    _off(v, [])
    assert "migration answered" in str(v.handle("fix folio 00752", {})) and v.w.migration


@pytest.mark.parametrize("row", ["data_quality_scanner", "data-quality-scanner"])
def test_the_scanner_fallback_honours_the_switch(v, row):
    from raven_ai_agent.agents.task_validator import SKILL_OFF

    _off(v, [row])
    out = v.handle("scan SAL-QTN-2024-00001", {})
    assert out["error"] == SKILL_OFF.format(skill="data-quality-scanner") and not v.scanner.handle.called


def test_the_scanner_fallback_on(v):
    _off(v, [])
    v.handle("scan SAL-QTN-2024-00001", {})
    assert v.scanner.handle.called
