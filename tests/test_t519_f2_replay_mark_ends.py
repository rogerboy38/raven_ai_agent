"""TASKS-519 F2 (VM3 L1): the replay mark never outlives its message.

The @ai pre-processor takes a plan (pre:coa / pre:dqs) outside any chat
scope; on two exits no scope opens after it ("nothing done" when the skill
was switched off since; an exception before its ``with``), so the mark of
TASKS-517 F1 stayed on the worker thread and the next message there (another
user's) was wrongly refused. Now the Raven Message hook clears the mark in
one ``finally`` (``chat_guard.end_replay``), and ``replaying()`` returns the
mark only to a scope of its own author and channel.

Driven end to end through ``handle_raven_message_internal`` (the ``pre``
fixture of tests/test_t501_h3_pre_scopes.py). DB-free; no network, no provider.
"""

import pytest

from t501_fakes import AUTHOR
from test_t501_h3_pre_scopes import ACTED, _cg, pre  # noqa: F401  (fixture)
from test_t501_h4_pre_route_nothing_done import _spy

OTHER_USER = "other.user@example.invalid"


def _mark():
    return _cg()._replay.get()


def _b_resolves(world, monkeypatch):
    """User B's typed command (answered by the skill router in B's scope): a
    typed order name, resolved as typed."""
    from raven_ai_agent.skills import router

    seen = []

    def route(self, q, *a, **k):
        cg = _cg()
        seen.append((cg.replaying(), cg.planned("Sales Order", "SO-00226", lambda n: "SO-00226-RESOLVED")))
        return {"handled": True, "response": "B answered"}

    monkeypatch.setattr(router.SkillRouter, "route", route)
    return seen


def _switch_scanner_off(monkeypatch):
    from raven_ai_agent.skills import framework

    monkeypatch.setattr(framework, "disabled_skill_codes",
                        lambda: {framework.norm_skill_code("data-quality-scanner")})


def _raise_before_the_scope(monkeypatch):
    from raven_ai_agent.skills.data_quality_scanner import skill as dqs

    def boom(self, *a, **k):
        raise RuntimeError("skill failed to build")

    monkeypatch.setattr(dqs.DataQualityScannerSkill, "__init__", boom)


EXITS = {"nothing done": _switch_scanner_off, "exception before the with": _raise_before_the_scope}


@pytest.mark.parametrize("exit_", sorted(EXITS))
def test_a_pre_processor_plan_taken_with_no_scope_leaves_no_mark(pre, monkeypatch, exit_):  # noqa: F811
    _spy(pre, monkeypatch)
    pre.chat.say("@ai scan SO-00752")
    EXITS[exit_](monkeypatch)
    pre.chat.say("@ai confirm")
    assert ACTED == [] and _mark() is None


@pytest.mark.parametrize("exit_", sorted(EXITS))
def test_the_next_user_on_the_thread_sees_no_mark(pre, monkeypatch, exit_):  # noqa: F811
    _spy(pre, monkeypatch)
    pre.chat.say("@ai scan SO-00752")
    EXITS[exit_](monkeypatch)
    pre.chat.say("@ai confirm")
    seen = _b_resolves(pre, monkeypatch)
    pre.chat.say("@ai hello there", owner=OTHER_USER)
    assert seen == [(None, "SO-00226-RESOLVED")]


def test_a_mark_is_only_its_own_scopes(pre):  # noqa: F811
    """Without the hook's ``finally`` (a mark left on the thread), another
    author or channel still sees no replay; its own author and channel do."""
    cg = _cg()
    with cg.chat_scope(AUTHOR, "CH-1", "pre:dqs"):
        cg.store("pre_write", {}, "scan SO-00752")
    assert cg.take(AUTHOR, "CH-1", "pre:dqs") is not None  # outside any scope
    try:
        with cg.chat_scope(OTHER_USER, "CH-1", "bot"):
            assert cg.replaying() is None
            assert cg.planned("Sales Order", "SO-00226", lambda n: "SO-00226-RESOLVED") == "SO-00226-RESOLVED"
    finally:
        cg.end_replay()


def test_the_mark_answers_its_own_author_and_channel_only(pre):  # noqa: F811
    cg = _cg()
    entry = {"user": AUTHOR, "channel": "CH-1", "command": "x", "canonical": "x", "args": {}}
    cg._replay.set(entry)
    try:
        with cg.chat_scope(AUTHOR, "CH-2", "bot"):
            assert cg.replaying() is None
        cg._replay.set(entry)
        with cg.chat_scope(OTHER_USER, "CH-1", "bot"):
            assert cg.replaying() is None
        cg._replay.set(entry)
        with cg.chat_scope(AUTHOR, "CH-1", "bot"):
            assert cg.replaying() is entry
    finally:
        cg.end_replay()


def test_end_replay_clears_the_mark():
    cg = _cg()
    cg._replay.set({"user": AUTHOR, "channel": "CH-1"})
    cg.end_replay()
    assert _mark() is None


def test_a_normal_confirm_through_the_hook_still_acts_and_ends_clean(pre):  # noqa: F811
    pre.chat.say("@ai scan SO-00752")
    pre.chat.say("@ai confirm")
    assert len(ACTED) == 1 and _mark() is None


def test_a_message_inserted_during_a_replay_keeps_the_mark(pre):  # noqa: F811
    """A Raven Message inserted while a replayed command runs (a progress
    line, a bot reply) re-enters the hook inside the command's scope: that
    nested run leaves the outer replay mark alone."""
    cg = _cg()
    with cg.chat_scope(AUTHOR, "CH-1", "bot"):
        cg.store("pre_write", {}, "scan SO-00752")
    entry = cg.take(AUTHOR, "CH-1", "bot")
    try:
        with cg.chat_scope(AUTHOR, "CH-1", "bot"):
            bot_line = type("D", (), {"name": "MSG-BOT", "is_bot_message": 1, "text": "<p>working</p>",
                                      "channel_id": "CH-1", "owner": "bot@example.invalid"})()
            pre.chat.agent_mod.handle_raven_message_internal(bot_line, "after_insert")
            assert cg.replaying() is entry
    finally:
        cg.end_replay()
