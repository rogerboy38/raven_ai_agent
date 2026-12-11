"""TASKS-501 F14: the CRM "not found or not readable" answers are bilingual
(English / Spanish), the same for a missing and an unreadable record.

DB-free (tests/conftest.py); no network, no provider.
"""

import pytest


@pytest.mark.parametrize("exists", [True, False])
def test_the_deal_coach_answer_is_bilingual(monkeypatch, exists):
    import frappe
    from unittest.mock import MagicMock

    from raven_ai_agent.api import agent_role
    from raven_ai_agent.skills.crm_agent.agents.deal_coach import NOT_READABLE, DealCoachAgent

    monkeypatch.setattr(agent_role, "may", lambda *a: False)
    monkeypatch.setattr(frappe, "get_doc", MagicMock(side_effect=AssertionError("not loaded")), raising=False)
    monkeypatch.setattr(DealCoachAgent, "_load_autonomy", lambda self: 1)
    out = DealCoachAgent().next_best_action("OPP-1" if exists else "OPP-NOPE")
    assert out == NOT_READABLE.format(name="OPP-1" if exists else "OPP-NOPE")
    assert " / " in out and "sin permiso de lectura" in out


def test_the_lead_enricher_answer_is_bilingual(monkeypatch):
    import frappe
    from unittest.mock import MagicMock

    from raven_ai_agent.api import agent_role
    from raven_ai_agent.skills.crm_agent.agents.lead_enricher import NOT_READABLE, LeadEnricherAgent

    monkeypatch.setattr(agent_role, "may", lambda *a: False)
    monkeypatch.setattr(frappe, "get_doc", MagicMock(side_effect=AssertionError("not loaded")), raising=False)
    monkeypatch.setattr(LeadEnricherAgent, "_load_autonomy", lambda self: 1)
    out = LeadEnricherAgent().enrich("LEAD-1")
    assert out == {"summary": NOT_READABLE.format(name="LEAD-1"), "applied": False}
    assert " / " in out["summary"] and "sin permiso de lectura" in out["summary"]
