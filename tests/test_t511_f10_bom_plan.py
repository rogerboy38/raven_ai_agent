"""TASKS-511 F10: `bom plan` is the documented forced preview: with or
without the confirm prefix `!` it never creates and stores no plan, on the
certificates pipeline path (dry run) and on the fallback path (no draft).

DB-free (tests/conftest.py, tests/t501_fakes.py).
"""

from unittest.mock import MagicMock

import pytest

from t501_fakes import AUTHOR, World


def _chat(text):
    from raven_ai_agent.api import chat_guard
    from raven_ai_agent.skills.bom_agent.skill import BOMAgentSkill

    with chat_guard.chat_scope(AUTHOR, "CH-1", "r", bot=None):
        return BOMAgentSkill().handle(text)


@pytest.fixture()
def w(monkeypatch):
    world = World(monkeypatch)
    from raven_ai_agent.skills.bom_agent import skill

    monkeypatch.setattr(skill.family_mod, "resolve", lambda t: None)
    world.allow("TDS Product Specification", "read", "tds-1")
    world.allow("BOM Creator", "create")
    return world


@pytest.mark.parametrize("text", ["bom plan from tds tds-1", "!bom plan from tds tds-1"])
def test_the_pipeline_plan_is_a_dry_run(w, monkeypatch, text):
    import frappe

    pipeline = MagicMock(return_value={"success": True, "message": "would create"})
    monkeypatch.setattr(frappe, "get_attr", MagicMock(return_value=pipeline), raising=False)
    out = _chat(text)
    pipeline.assert_called_once_with(request_text="create bom from tds tds-1", dry_run=True)
    assert "Dry run" in out["response"]
    assert not [k for k in w.cache.data if k.startswith("raven_chat_pending:")]


@pytest.mark.parametrize("text", ["bom plan from tds tds-1", "!bom plan from tds tds-1"])
def test_the_fallback_plan_makes_no_draft_and_stores_nothing(w, monkeypatch, text):
    import frappe
    from raven_ai_agent.agents import bom_creator_agent as bc

    monkeypatch.setattr(frappe, "get_attr", MagicMock(side_effect=ImportError("no certificates app")),
                        raising=False)
    agent = MagicMock(name="checked agent")
    monkeypatch.setattr(bc, "_CheckedBOMCreatorAgent", MagicMock(return_value=agent))
    out = _chat(text)
    assert agent.mock_calls == [] and w.writes == []
    assert "Dry run" in out["response"] and "draft BOM Creator" in out["response"]
    assert not [k for k in w.cache.data if k.startswith("raven_chat_pending:")]
