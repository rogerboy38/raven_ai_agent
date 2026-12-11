"""TASKS-501 H3: the @ai pre-processor scopes (pre:coa, pre:dqs) carry the
message name, so their plans can be superseded (G4): a plan whose message
is followed by a later message of the author is not kept, and a later
"@ai confirm" does nothing.

DB-free (tests/conftest.py, tests/t501_fakes.py); the two skills are stubs
that plan one write through chat_guard; no network, no provider.
"""

import pytest

from t501_fakes import AUTHOR, V1Chat, World

ACTED = []


def _plan_or_act(query):
    from raven_ai_agent.api import chat_guard

    confirmed, cmd = chat_guard.split_confirm(query)
    reply = chat_guard.gate(confirmed, "pre_write", {}, cmd, "PLAN pre write")
    if reply is not None:
        return {"handled": True, "response": reply}
    ACTED.append(cmd)
    return {"handled": True, "response": "acted"}


@pytest.fixture()
def pre(monkeypatch):
    world = World(monkeypatch)
    ACTED.clear()
    from raven_ai_agent.skills import router
    from raven_ai_agent.skills.data_quality_scanner import skill as dqs

    monkeypatch.setattr(router.SkillRouter, "__init__", lambda self, *a, **k: None)
    monkeypatch.setattr(router.SkillRouter, "route", lambda self, q, *a, **k: _plan_or_act(q))
    monkeypatch.setattr(dqs.DataQualityScannerSkill, "__init__", lambda self, *a, **k: None)
    monkeypatch.setattr(dqs.DataQualityScannerSkill, "handle", lambda self, q, ctx=None: _plan_or_act(q))
    from raven_ai_agent.skills import framework

    monkeypatch.setattr(framework, "disabled_skill_codes", lambda: set())
    world.chat = V1Chat(world, monkeypatch)
    return world


def _cg():
    from raven_ai_agent.api import chat_guard

    return chat_guard


def _note_on_write(monkeypatch, later):
    cache = _cg()._cache()
    real = cache.set_value

    def set_value(key, value, *a, **k):
        real(key, value, *a, **k)
        if key.startswith("raven_chat_pending:"):
            _cg().note_message(AUTHOR, "CH-1", later)

    monkeypatch.setattr(cache, "set_value", set_value)
    return real


@pytest.mark.parametrize("text", ["@ai validate coa COA-26-0001", "@ai scan SO-00752"])
def test_a_pre_route_plan_followed_by_a_later_message_is_not_kept(pre, monkeypatch, text):
    real = _note_on_write(monkeypatch, "MSG-LATER")
    pre.chat.say(text)
    assert not [k for k in pre.cache.data if k.startswith("raven_chat_pending:")]
    monkeypatch.setattr(_cg()._cache(), "set_value", real)
    pre.chat.say("@ai confirm")
    assert ACTED == []


@pytest.mark.parametrize("text", ["@ai validate coa COA-26-0001", "@ai scan SO-00752"])
def test_a_pre_route_plan_is_confirmed_by_the_next_message(pre, text):
    pre.chat.say(text)
    pre.chat.say("@ai confirm")
    assert len(ACTED) == 1
