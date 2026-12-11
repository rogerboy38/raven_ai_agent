"""TASKS-501 F15: `move <Opportunity> to <status>` checks the status at plan
time: an unknown status answers the bilingual usage, no plan is stored and
nothing is written; a known one (aliases included) plans with the status
it will write.

DB-free (t501_fakes.World); no provider, no socket.
"""

import pytest
from t501_fakes import AUTHOR, World


@pytest.fixture()
def w(monkeypatch):
    world = World(monkeypatch)
    from raven_ai_agent.api import ai_settings
    from raven_ai_agent.skills.crm_agent.tools import opportunities

    monkeypatch.setattr(ai_settings, "crm_off_sentence", lambda: None)
    monkeypatch.setattr(opportunities, "_valid_statuses", lambda: opportunities._STATIC_VALID_STATUSES)
    world.allow("Opportunity", "write", "OPP-0001")
    return world


def _chat(text):
    from raven_ai_agent.api import chat_guard
    from raven_ai_agent.skills.crm_agent.skill import CRMAgentSkill

    with chat_guard.chat_scope(AUTHOR, "chan-1", "v2:-"):
        return CRMAgentSkill().handle(text)


@pytest.mark.parametrize("text", ["move OPP-0001 to Banana", "!move OPP-0001 to Wonderful",
                                  "set deal OPP-0001 to next week"])
def test_an_unknown_status_answers_usage_and_stores_nothing(w, text):
    out = _chat(text)
    assert "Unknown status" in out["response"] and "Estado desconocido" in out["response"]
    assert not w.cache.data and not w.writes


@pytest.mark.parametrize("word,status", [("Lost", "Lost"), ("won", "Converted"), ("cotización", "Quotation")])
def test_a_known_status_plans_with_the_status_it_will_write(w, word, status):
    out = _chat(f"move OPP-0001 to {word}")
    assert f"Plan: move Opportunity OPP-0001 to {status}." in out["response"] and w.cache.data
