"""TASKS-501 F3: a confirmation must be the author's NEXT message in the
channel. Any other message of the same author there drops the pending
command (V1 Raven entry, V1 and V2 whitelisted entries, the V2 job), so a
later bare confirmation answers "nothing to confirm" and nothing is written.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

import pytest

from t501_fakes import AUTHOR, OTHER, V1Chat, World

WO = "MFG-WO-00777"


@pytest.fixture()
def w(monkeypatch):
    world = World(monkeypatch)
    world.allow("Work Order", "read", WO)
    world.allow("Work Order", "submit", WO)
    from raven_ai_agent.agents.manufacturing_agent import ManufacturingAgent

    world.submitted = []
    monkeypatch.setattr(ManufacturingAgent, "submit_work_order",
                        lambda self, wo: world.submitted.append(wo) or {"success": True, "message": "submitted"})
    return world


def _cg():
    from raven_ai_agent.api import chat_guard

    return chat_guard


def test_entry_drops_the_pending_on_any_other_message(w):
    with _cg().chat_scope(AUTHOR, "CH", "r"):
        assert _cg().gate(False, "x", {}, "submit wo X", "PLAN") is not None
    assert _cg().entry(AUTHOR, "CH", "r", "what time is it")[0] == "what time is it"
    assert _cg().entry(AUTHOR, "CH", "r", "confirm")[2] == _cg().NOTHING_TO_CONFIRM


def test_another_authors_message_does_not_drop_it(w):
    with _cg().chat_scope(AUTHOR, "CH", "r"):
        _cg().gate(False, "x", {}, "submit wo X", "PLAN")
    _cg().entry(OTHER, "CH", "r", "hello")
    assert _cg().entry(AUTHOR, "CH", "r", "confirm")[0] == "!submit wo X"


def test_v1_confirm_as_the_next_message_acts_once(w, monkeypatch):
    chat = V1Chat(w, monkeypatch)
    assert "confirm" in chat.say(f"@manufacturing submit wo {WO}") and w.submitted == []
    chat.say("@manufacturing confirm")
    assert w.submitted == [WO]


@pytest.mark.parametrize("between", ["@manufacturing status", "thanks, one moment", "@ai hello"])
def test_v1_any_message_in_between_drops_the_plan(w, monkeypatch, between):
    chat = V1Chat(w, monkeypatch)
    chat.say(f"@manufacturing submit wo {WO}")
    monkeypatch.setattr("raven_ai_agent.api.agent.RaymondLucyAgent", lambda *a, **k: _Quiet())
    chat.say(between)
    assert chat.say("@manufacturing confirm") == _cg().NOTHING_TO_CONFIRM and w.submitted == []


def test_v1_a_message_in_another_channel_does_not_drop_it(w, monkeypatch):
    chat = V1Chat(w, monkeypatch)
    chat.say(f"@manufacturing submit wo {WO}")
    chat.say("unrelated", channel="CH-2")
    chat.say("@manufacturing confirm")
    assert w.submitted == [WO]


def test_the_v1_api_entry_drops_on_another_message(w, monkeypatch):
    from raven_ai_agent.api import agent as agent_mod

    with _cg().chat_scope(AUTHOR, "api", "api"):
        _cg().gate(False, "x", {}, "submit wo X", "PLAN")
    monkeypatch.setattr(agent_mod, "RaymondLucyAgent", lambda *a, **k: _Quiet())
    monkeypatch.setattr("raven_ai_agent.api.ai_settings.api_switched_off", lambda: None)
    monkeypatch.setattr("raven_ai_agent.api.agent_role.require_agent_role", lambda: None)
    agent_mod.process_message("hello")
    assert agent_mod.process_message("confirm")["response"] == _cg().NOTHING_TO_CONFIRM


def test_the_v2_job_drops_on_another_message():
    from pathlib import Path

    src = (Path(__file__).resolve().parent.parent / "raven_ai_agent/api/pipeline_v2.py").read_text()
    seg = src[src.index("if chat_guard.is_bare_confirm(_without_mentions(query)):"):]
    seg = seg[:seg.index("dispatcher.route(")]
    assert "chat_guard.drop(user, channel_id)" in seg


class _Quiet:
    def process_query(self, *a, **k):
        return {"success": True, "response": "ok"}
