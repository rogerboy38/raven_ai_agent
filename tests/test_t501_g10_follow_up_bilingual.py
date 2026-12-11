"""TASKS-501 G10: the CRM follow-up writer's answers ("draft follow-up for
<LEAD>") are bilingual (English / Spanish): the target refusal, the same for
a missing and an unreadable record, and the missing-target hint.

DB-free (tests/conftest.py); no network, no provider.
"""

from unittest.mock import MagicMock

import pytest


@pytest.mark.parametrize("target", ["LEAD-1", "CRM-LEAD-NOPE"])
def test_the_target_refusal_is_bilingual(monkeypatch, target):
    import frappe

    from raven_ai_agent.api import agent_role
    from raven_ai_agent.skills.crm_agent.agents.follow_up_writer import NOT_READABLE, FollowUpWriterAgent

    monkeypatch.setattr(agent_role, "may", lambda *a: False)
    monkeypatch.setattr(frappe, "get_doc", MagicMock(side_effect=AssertionError("not loaded")), raising=False)
    monkeypatch.setattr(FollowUpWriterAgent, "_load_autonomy", lambda self: 1)
    out = FollowUpWriterAgent().draft(target=target)
    assert out == NOT_READABLE.format(target=target)
    assert "may read" in out and "No se encontró" in out and "que pueda leer" in out


def test_the_missing_target_hint_is_bilingual(monkeypatch):
    from raven_ai_agent.skills.crm_agent.agents.follow_up_writer import NEED_TARGET, FollowUpWriterAgent

    monkeypatch.setattr(FollowUpWriterAgent, "_load_autonomy", lambda self: 1)
    out = FollowUpWriterAgent().draft(target="")
    assert out == NEED_TARGET and "Necesito" in out
