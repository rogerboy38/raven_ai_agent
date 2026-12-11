"""TASKS-501 A3+A4: the CRM chat writes (stage move, new lead, new
opportunity) go through the shared rights-and-confirmation layer
(``api/chat_guard.py``).

- In a chat scope, a write command answers with its plan and stores ONE
  pending entry (the canonical command); nothing is written.
- With the confirm prefix (``!``) and the author's right, it writes once.
- Without the right: the shared refusal sentence, nothing written.
- An internal CRM writer reached inside chat without the gate is refused.
- Outside a chat scope the internal writers ask nothing new (the REST twins
  and Frappe's own insert/save check the caller, as before).

DB-free (``t501_fakes.World``); no provider, no socket.
"""

import json
from unittest.mock import MagicMock

import pytest
from t501_fakes import AUTHOR, World

CHANNEL = "chan-501"


@pytest.fixture()
def w(monkeypatch):
    world = World(monkeypatch)
    from raven_ai_agent.api import ai_settings
    from raven_ai_agent.skills.crm_agent.tools import opportunities

    monkeypatch.setattr(ai_settings, "crm_off_sentence", lambda: None)
    monkeypatch.setattr(
        opportunities, "_valid_statuses", lambda: opportunities._STATIC_VALID_STATUSES
    )
    monkeypatch.setattr(opportunities, "_default_currency", lambda: "MXN")
    monkeypatch.setattr(opportunities, "_default_company", lambda: "Company Invented")
    return world


def _chat(text):
    from raven_ai_agent.api import chat_guard
    from raven_ai_agent.skills.crm_agent.skill import CRMAgentSkill

    with chat_guard.chat_scope(AUTHOR, CHANNEL, "v2:-"):
        return CRMAgentSkill().handle(text)


def _pending(w):
    raw = next(iter(w.cache.data.values()), None)
    return json.loads(raw) if raw else None


def _writes(w, action, doctype):
    return [x for x in w.writes if x[0] == action and x[1] == doctype]


# ------------------------------------------------------------ stage move --
def test_a_stage_move_shows_its_plan_and_waits(w):
    w.allow("Opportunity", "write", "OPP-0001")
    out = _chat("move OPP-0001 to Lost")
    assert "Plan: move Opportunity OPP-0001 to Lost." in out["response"]
    assert w.writes == []
    entry = _pending(w)
    assert (
        entry["command"] == "crm_stage_move"
        and entry["canonical"] == "move OPP-0001 to Lost"
    )
    assert entry["user"] == AUTHOR and entry["route"] == "v2:-"


def test_a_confirmed_stage_move_writes_once(w):
    w.allow("Opportunity", "write", "OPP-0001")
    w.add("Opportunity", "OPP-0001", status="Open")
    out = _chat("!move OPP-0001 to Lost")
    assert "Moved `OPP-0001` to **Lost**" in out["response"]
    assert len(_writes(w, "save", "Opportunity")) == 1


def test_a_stage_move_without_write_is_refused(w):
    w.add("Opportunity", "OPP-0001", status="Open")
    out = _chat("!move OPP-0001 to Lost")
    assert out["response"].startswith("🚫 ") and "Opportunity" in out["response"]
    assert w.writes == [] and _pending(w) is None


def test_a_missing_opportunity_gets_the_same_refusal(w):
    missing = _chat("!move OPP-9999 to Lost")["response"]
    w.add("Opportunity", "OPP-0001", status="Open")
    refused = _chat("!move OPP-0001 to Lost")["response"]
    assert missing == refused


# ------------------------------------------------------------ creation --
@pytest.mark.parametrize(
    "text,doctype,command",
    [
        ("new lead Someone Invented at Firm Invented", "Lead", "crm_create_lead"),
        (
            "new opportunity Deal for Customer Invented",
            "Opportunity",
            "crm_create_opportunity",
        ),
    ],
)
def test_a_create_shows_its_plan_then_writes_on_confirm(w, text, doctype, command):
    w.allow(doctype, "create")
    out = _chat(text)
    assert "Plan: create" in out["response"] and w.writes == []
    entry = _pending(w)
    assert entry["command"] == command and entry["canonical"] == text
    out = _chat("!" + entry["canonical"])
    assert "created" in out["response"]
    assert len(_writes(w, "insert", doctype)) == 1


@pytest.mark.parametrize(
    "text,doctype",
    [
        ("!new lead Someone Invented at Firm Invented", "Lead"),
        ("!new opportunity Deal for Customer Invented", "Opportunity"),
    ],
)
def test_a_create_without_the_right_is_refused(w, text, doctype):
    out = _chat(text)
    assert out["response"].startswith("🚫 ") and doctype in out["response"]
    assert w.writes == []


# ------------------------------------------------------------ the writers --
@pytest.mark.parametrize(
    "call",
    [
        lambda t: t["leads"].create_lead_internal(lead_name="Someone Invented"),
        lambda t: t["opportunities"].create_opportunity_internal(
            party_name="Customer Invented"
        ),
        lambda t: t["opportunities"].move_stage_internal("OPP-0001", "Lost"),
    ],
    ids=["lead", "opportunity", "move"],
)
def test_a_writer_reached_in_chat_without_the_gate_is_refused(w, call):
    from raven_ai_agent.api import chat_guard
    from raven_ai_agent.skills.crm_agent.tools import leads, opportunities

    w.allow("Lead", "create")
    w.allow("Opportunity", "create")
    w.allow("Opportunity", "write", "OPP-0001")
    with chat_guard.chat_scope(AUTHOR, CHANNEL, "v2:-"):
        with pytest.raises(chat_guard.ChatRefused):
            call({"leads": leads, "opportunities": opportunities})
    assert w.writes == []


def test_outside_chat_the_writers_ask_nothing_new(w, monkeypatch):
    from raven_ai_agent.api import chat_guard
    from raven_ai_agent.skills.crm_agent.tools import leads

    spy = MagicMock()
    monkeypatch.setattr(chat_guard, "guard", spy)
    assert leads.create_lead_internal(lead_name="Someone Invented")["ok"] is True
    assert not spy.called


@pytest.mark.parametrize(
    "text,doctype",
    [
        ("move OPP-0001 to Lost", "Opportunity"),
        ("new lead Someone Invented at Firm Invented", "Lead"),
        ("new opportunity Deal for Customer Invented", "Opportunity"),
    ],
)
def test_no_plan_is_shown_or_kept_without_the_right(w, text, doctype):
    """The right is asked before the plan: an author who may not write gets
    the refusal, not a plan, and no pending entry is kept."""
    w.add("Opportunity", "OPP-0001", status="Open")
    out = _chat(text)
    assert out["response"].startswith("🚫 ") and doctype in out["response"]
    assert _pending(w) is None and w.writes == []
