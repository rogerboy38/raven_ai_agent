"""TASKS-511 F8 (ruled): ``enrich lead`` is read-only in chat; a confirmed
``new lead`` queues its enrichment once.

- In chat, ``enrich lead <id>`` shows the fields it would write and writes
  nothing: no Lead update, no audit row, no plan stored, even when the
  autonomy level would allow a write.
- The Lead's after_insert hook (and its queued job) still enriches as before.
- A confirmed ``new lead`` used to queue the enrichment twice (the chat skill
  and the after_insert hook). The skill's own queue point is removed; the
  hook, under the same two switches, queues it once.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider
(the model call is stubbed).
"""

import json
from unittest.mock import MagicMock

import pytest

from t501_fakes import AUTHOR, World

LEAD = "CRM-LEAD-2026-00001"
CHANNEL = "chan-511"
MODEL = json.dumps({"company_name": "Firm Invented", "industry": "Food",
                    "country": "Nowhere", "designation": "Buyer", "website": None})
JOB = "raven_ai_agent.skills.crm_agent.agents.lead_enricher.enrich_async"


@pytest.fixture()
def w(monkeypatch):
    world = World(monkeypatch)
    from raven_ai_agent.api import ai_settings
    from raven_ai_agent.skills.crm_agent.agents import lead_enricher
    from raven_ai_agent.skills.crm_agent.tools import leads

    monkeypatch.setattr(ai_settings, "crm_off_sentence", lambda: None)
    monkeypatch.setattr(ai_settings, "crm_job_may_run", lambda: True)
    monkeypatch.setattr(ai_settings, "hook_may_run", lambda kind: True)
    monkeypatch.setattr(lead_enricher.LeadEnricherAgent, "llm", lambda self, **k: MODEL)
    monkeypatch.setattr(lead_enricher.LeadEnricherAgent, "_web_research", lambda self, seed: "")
    monkeypatch.setattr(lead_enricher.LeadEnricherAgent, "can_act", lambda self, action: True)
    world.update = MagicMock(return_value={"ok": True})
    monkeypatch.setattr(leads, "update_lead_internal", world.update)
    world.enqueue = MagicMock()
    import frappe

    monkeypatch.setattr(frappe, "enqueue", world.enqueue, raising=False)
    monkeypatch.setattr(frappe, "as_json", lambda v: json.dumps(v), raising=False)
    world.allow("Lead", "read", LEAD)
    world.add("Lead", LEAD, lead_name="Someone Invented", company_name=None,
              email_id=None, mobile_no=None, notes="")
    return world


def _chat(text):
    from raven_ai_agent.api import chat_guard
    from raven_ai_agent.skills.crm_agent.skill import CRMAgentSkill

    with chat_guard.chat_scope(AUTHOR, CHANNEL, "v2:-"):
        return CRMAgentSkill().handle(text)


def _pending(w):
    return [k for k in w.cache.data if k.startswith("raven_chat_pending:")]


@pytest.mark.parametrize("text", [f"enrich lead {LEAD}", f"!enrich lead {LEAD}"])
def test_chat_enrich_shows_the_fields_and_writes_nothing(w, text):
    from raven_ai_agent.skills.crm_agent.agents.lead_enricher import PROPOSAL_ONLY

    out = _chat(text)
    assert out["response"].startswith(PROPOSAL_ONLY.format(name=LEAD))
    assert "**company_name**: Firm Invented" in out["response"]
    assert "**industry**: Food" in out["response"]
    assert "designation" not in out["response"]  # not a field it would write
    assert not w.update.called
    assert w.writes == []  # no Lead save, no audit row
    assert _pending(w) == []


def test_chat_enrich_of_an_unreadable_lead_shows_nothing(w):
    w.rights.discard(("Lead", "read", LEAD))
    out = _chat(f"enrich lead {LEAD}")
    assert "not readable" in out["response"] and not w.update.called and w.writes == []


def test_the_hook_job_still_applies_the_enrichment(w):
    from raven_ai_agent.skills.crm_agent.agents import lead_enricher

    lead_enricher.enrich_async(lead=LEAD)
    w.update.assert_called_once_with(
        name=LEAD, company_name="Firm Invented", industry="Food", country="Nowhere")


def _enrich_jobs(w):
    return [c for c in w.enqueue.call_args_list if c.args and c.args[0] == JOB]


def test_a_confirmed_new_lead_queues_enrichment_once(w):
    from raven_ai_agent.skills.crm_agent.agents import lead_enricher

    w.allow("Lead", "create")
    out = _chat("!new lead Someone Invented at Firm Invented")
    assert "created" in out["response"]
    assert _enrich_jobs(w) == []  # the chat skill queues nothing itself
    [(action, doctype, name, _kw)] = [x for x in w.writes if x[1] == "Lead"]
    assert action == "insert"
    # Frappe then runs the Lead's after_insert hook: the one queue point
    lead_enricher.on_lead_after_insert(MagicMock(name=name), "after_insert")
    assert len(_enrich_jobs(w)) == 1


def test_chat_enrich_with_no_model_output_writes_no_audit_row(w, monkeypatch):
    """Mutant F8.3. Today the model call answers "" (TASKS-493 R1), so this
    is the path chat takes now."""
    from raven_ai_agent.skills.crm_agent.agents import lead_enricher

    monkeypatch.setattr(lead_enricher.LeadEnricherAgent, "llm", lambda self, **k: "")
    out = _chat(f"enrich lead {LEAD}")
    assert "no model output" in out["response"]
    assert w.writes == [] and not w.update.called and _pending(w) == []
