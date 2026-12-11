"""TASKS-501 G4: the V2 race. The Raven Message hook first notes each message
as the author's latest in that channel (chat_guard.note_message). A queued V2
job then stores its plan only while its own message is still the author's
latest there. This is checked before and again after the write, so the
author's next message always wins:
- a later message whose hook ran before the job means no plan is stored,
  and the job answers SUPERSEDED;
- a later message whose hook runs after the write drops the plan (F3).
A late job never removes a newer message's plan.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

import pytest

from t501_fakes import AUTHOR, V1Chat, World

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


@pytest.fixture()
def job(w, monkeypatch):
    """Runs the V2 job for one Raven Message (as the worker would, later)."""
    from raven_ai_agent.agents.manufacturing_agent import ManufacturingAgent
    from raven_ai_agent.api import ai_settings, dispatcher, pipeline_v2

    monkeypatch.setattr(ai_settings, "is_enabled", lambda *a, **k: True)
    replies = []
    monkeypatch.setattr(pipeline_v2, "_insert_bot_message", lambda ch, text, bot=None: replies.append(text))
    monkeypatch.setattr(pipeline_v2, "write_audit_row", lambda *a, **k: None)
    monkeypatch.setattr(dispatcher, "route", lambda q, user: {
        "success": True, "response": str(ManufacturingAgent(AUTHOR).process_command(q))})

    def run(message, text):
        pipeline_v2.process_command(request_id="R", message_name=message, channel_id="CH-1", query=text,
                                    user=AUTHOR, bot_name="iot_sensor_bot")
        return replies[-1]

    return run


def _hook(message):
    _cg().note_message(AUTHOR, "CH-1", message)


def _pending():
    return [k for k in _cg()._cache().data if k.startswith("raven_chat_pending:")]


def test_the_latest_message_stores_its_plan_and_its_confirm_acts(w, job):
    _hook("M1")
    assert "confirm" in job("M1", f"submit wo {WO}")
    _hook("M2")
    job("M2", "confirm")
    assert w.submitted == [WO]


def test_a_job_that_runs_after_the_next_message_stores_no_plan(w, job):
    # "@ai submit wo X", then "ok" (its hook ran) before the first job ran
    _hook("M1")
    _hook("M2")
    out = job("M1", f"submit wo {WO}")
    assert _cg().SUPERSEDED in out and _cg().CONFIRM_HINT.split(".")[0] not in out
    assert not _pending()
    _hook("M3")
    assert job("M3", "confirm") == _cg().NOTHING_TO_CONFIRM and w.submitted == []


def test_a_next_message_noted_during_the_write_drops_the_plan(w, job, monkeypatch):
    _hook("M1")
    cache = _cg()._cache()
    real = cache.set_value

    def set_value(key, value, *a, **k):
        real(key, value, *a, **k)
        if key.startswith("raven_chat_pending:"):
            _hook("M2")  # the next message's hook noted it right after the write

    monkeypatch.setattr(cache, "set_value", set_value)
    assert _cg().SUPERSEDED in job("M1", f"submit wo {WO}")
    assert not _pending()


def test_a_late_job_does_not_remove_a_newer_plan(w):
    with _cg().chat_scope(AUTHOR, "CH-1", "r", message="M2"):
        _hook("M2")
        assert _cg().store("x", {}, "submit wo B")
    _hook("M2")
    _cg()._forget_if_ours(_cg()._key(AUTHOR, "CH-1"), "M1")
    assert _pending()


def test_the_v1_hook_notes_the_message_first(w, monkeypatch):
    chat = V1Chat(w, monkeypatch)
    chat.say(f"@manufacturing submit wo {WO}")
    assert _cg()._cache().get_value(f"raven_chat_last:{AUTHOR}:CH-1") == "MSG-1"
