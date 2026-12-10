"""TASKS-493 A7 (REPLY-490 B2, option a, ruled): replies come from the bot
that was addressed.

- ``agent.addressed_bot_name``: the Raven Bot a message addressed, from its
  mentions only, in the routing's order; ``@ai`` maps to the bot V1 answers
  a plain @ai with (iot_sensor_bot);
- ``pipeline_v2._insert_bot_message(channel, text, bot=None)`` sends through
  that bot; when it is missing (or none is given) today's order answers
  (sales_order_bot, then iot_sensor_bot), and the "not found" message
  Frappe queued is taken out again;
- the no-access reply and the settings-unreadable reply are posted by the
  addressed bot;
- all of V2's output (acknowledgement, progress line, answer) comes from the
  bot passed to the job as ``bot_name``; a job queued before the deploy has
  no ``bot_name`` and answers as before.

Fake ``frappe`` (tests/conftest.py) with a set of existing Raven Bots;
``dispatcher.route`` replaced. DB-free, no provider, no network.
"""

import json
import types
from unittest.mock import MagicMock, patch

import pytest


@pytest.mark.parametrize(
    "text,bot",
    [
        ("@ai what are my open orders", "iot_sensor_bot"),
        ("please @ai report", "iot_sensor_bot"),
        ("@sales_order_bot status SO-1", "sales_order_bot"),
        ("@sales_order_follow_up SO-1", "sales_order_follow_up"),
        ("@rnd_bot formula", "rnd_bot"),
        ("@executive overview", "executive"),
        ("@iot status", "iot_sensor_bot"),
        ("@iot_sensor_bot status", "iot_sensor_bot"),
        ("@manufacturing wo", "manufacturing_bot"),
        ("@mfg wo", "manufacturing_bot"),
        ("@ai payment ACC-PAY-1", "payment_bot"),
        ("@payment ACC-PAY-1", "payment_bot"),
        ("@workflow run SO-1", "workflow_orchestrator"),
        ("@ai please @pipeline run", "workflow_orchestrator"),
        ("hello team", None),
        ("write to me@iot.invalid", None),
    ],
)
def test_the_addressed_bot(text, bot):
    from raven_ai_agent.api import agent

    assert agent.addressed_bot_name(text) == bot


@pytest.fixture()
def fb(monkeypatch):
    """A frappe whose Raven Bots are ``fb.bots`` (name -> recorder)."""
    import frappe

    local = types.SimpleNamespace(message_log=[], site="site.invalid", response={})
    monkeypatch.setattr(frappe, "local", local, raising=False)
    bots = {}

    def make(name):
        b = MagicMock(name=name)
        b.name = name
        b.send_message.return_value = f"MSG-{name}"
        bots[name] = b
        return b

    existing = {"sales_order_bot", "iot_sensor_bot", "payment_bot", "manufacturing_bot"}
    for n in existing:
        make(n)

    def get_doc(*args, **kw):
        if args[:1] == ("Raven Bot",):
            if args[1] in existing:
                return bots[args[1]]
            local.message_log.append(json.dumps({"message": f"Raven Bot {args[1]} not found"}))
            raise frappe.DoesNotExistError(f"Raven Bot {args[1]} not found")
        d = MagicMock()
        d.name = args[1] if len(args) > 1 else "DOC-1"
        return d

    monkeypatch.setattr(frappe, "get_doc", MagicMock(side_effect=get_doc), raising=False)
    for name in ("enqueue", "delete_doc", "log_error"):
        monkeypatch.setattr(frappe, name, MagicMock(name=name), raising=False)
    monkeypatch.setattr(frappe.db, "commit", MagicMock(), raising=False)
    fb = types.SimpleNamespace(frappe=frappe, bots=bots, existing=existing, local=local)
    return fb


def _senders(fb):
    return sorted(n for n, b in fb.bots.items() if b.send_message.called)


@pytest.mark.parametrize(
    "bot,sender",
    [("payment_bot", "payment_bot"), ("iot_sensor_bot", "iot_sensor_bot"), (None, "sales_order_bot")],
)
def test_insert_bot_message_sends_through_the_addressed_bot(fb, bot, sender):
    from raven_ai_agent.api import pipeline_v2

    pipeline_v2._insert_bot_message("ch-1", "hello", bot)
    assert _senders(fb) == [sender]


def test_a_missing_bot_falls_back_to_todays_order_and_leaves_no_message(fb):
    from raven_ai_agent.api import pipeline_v2

    pipeline_v2._insert_bot_message("ch-1", "hello", "rnd_bot")
    assert _senders(fb) == ["sales_order_bot"]
    assert fb.local.message_log == []


def _hook(fb, monkeypatch, text, *, may_chat=True, settings_raise=False, v2=False):
    from raven_ai_agent.api import agent, agent_role, ai_settings

    doc = MagicMock()
    doc.is_bot_message = 0
    doc.text = f"<p>{text}</p>"
    doc.name, doc.channel_id, doc.owner = "MSG-1", "ch-1", "agent-user-493"
    monkeypatch.setattr(ai_settings, "is_enabled", lambda: True)
    monkeypatch.setattr(agent_role, "user_may_chat", lambda u: may_chat)
    if settings_raise:
        exc = ai_settings.AISettingsUnavailable("default_provider", "not set")
        monkeypatch.setattr(ai_settings, "load_settings", MagicMock(side_effect=exc))
        monkeypatch.setattr(ai_settings, "report_settings_failure", lambda e: "ref-a7")
    else:
        monkeypatch.setattr(ai_settings, "load_settings", lambda *a, **k: {})
    from raven_ai_agent.api import pipeline_v2

    monkeypatch.setattr(pipeline_v2, "is_enabled", lambda *a: v2)
    monkeypatch.setattr(pipeline_v2, "dispatch", MagicMock(name="dispatch"))
    agent.handle_raven_message_internal(doc, "after_insert")
    return pipeline_v2.dispatch


@pytest.mark.parametrize(
    "text,sender",
    [
        ("@payment ACC-PAY-1", "payment_bot"),
        ("@iot status", "iot_sensor_bot"),
        ("@ai hello", "iot_sensor_bot"),
        ("@mfg wo", "manufacturing_bot"),
        ("@executive overview", "sales_order_bot"),  # no such bot: today's order
    ],
)
def test_no_access_reply_comes_from_the_addressed_bot(fb, monkeypatch, text, sender):
    from raven_ai_agent.api import agent_role

    _hook(fb, monkeypatch, text, may_chat=False)
    assert _senders(fb) == [sender]
    [call] = fb.bots[sender].send_message.call_args_list
    assert call.kwargs["text"] == agent_role.CHAT_REFUSAL


@pytest.mark.parametrize("text,sender", [("@payment x", "payment_bot"), ("@iot status", "iot_sensor_bot")])
def test_settings_unreadable_reply_comes_from_the_addressed_bot(fb, monkeypatch, text, sender):
    _hook(fb, monkeypatch, text, settings_raise=True)
    assert _senders(fb) == [sender]
    assert "ref-a7" in fb.bots[sender].send_message.call_args.kwargs["text"]


def test_v2_job_gets_the_addressed_bot(fb, monkeypatch):
    dispatch = _hook(fb, monkeypatch, "@ai what are my open orders", v2=True)
    assert dispatch.call_args.kwargs["bot_name"] == "iot_sensor_bot"


def _settings(monkeypatch, frappe):
    def gsv(doctype, field):
        return {"agent_pipeline_v2_enabled": 1, "pipeline_ack_enabled": 1, "enabled": 1}.get(field)

    monkeypatch.setattr(frappe.db, "get_single_value", MagicMock(side_effect=gsv))


def test_v2_ack_comes_from_the_addressed_bot_and_the_job_carries_it(fb, monkeypatch):
    from raven_ai_agent.api import pipeline_v2

    _settings(monkeypatch, fb.frappe)
    pipeline_v2.dispatch(message_name="MSG-1", channel_id="ch-1", user="u", bot_name="iot_sensor_bot")
    assert _senders(fb) == ["iot_sensor_bot"]
    assert fb.frappe.enqueue.call_args.kwargs["bot_name"] == "iot_sensor_bot"


@pytest.mark.parametrize("bot_name,sender", [("iot_sensor_bot", "iot_sensor_bot"), (None, "sales_order_bot")])
def test_v2_answer_and_progress_come_from_the_job_bot(fb, monkeypatch, bot_name, sender):
    """``bot_name=None`` is the old job shape: today's order answers."""
    from raven_ai_agent.api import pipeline_v2, retry

    _settings(monkeypatch, fb.frappe)
    progress_bots = []
    real = retry.ChatProgress

    def spy(channel_id, get_bot):
        progress_bots.append(get_bot())
        return real(channel_id, get_bot)

    monkeypatch.setattr(retry, "ChatProgress", spy)
    route = MagicMock(return_value={"success": True, "response": "the answer", "stage": "agent_v2"})
    kwargs = dict(request_id="r", message_name="MSG-1", channel_id="ch-1", query="q", user="u")
    if bot_name:
        kwargs["bot_name"] = bot_name
    with patch("raven_ai_agent.api.dispatcher.route", route):
        pipeline_v2.process_command(**kwargs)
    assert _senders(fb) == [sender]
    assert fb.bots[sender].send_message.call_args.kwargs["text"] == "the answer"
    assert [b.name for b in progress_bots] == [sender]
