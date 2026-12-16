"""TASKS-530: the bot that posts the ai handle's answers is a setting.

AI Agent Settings "Default Reply Bot (ai handle)" (``ai_reply_bot``, a Link to
Raven Bot). ``agent.ai_reply_bot`` is the one resolver: the set bot when it is
usable (it exists, has its Raven User, and that Raven User is enabled), else
None and today's names answer. Every reply to an ai-handle message (audit,
no-access, settings-unreadable, V2 dispatch, pre-processor replies, the main
answer whatever agent the subject picks, its progress line, the raw-insert
fallback) uses it; other handles keep their own bots.

Driven through the Raven Message hook on the TASKS-501 fakes (World), with
real ``_answering_bot`` / ``_post_pre_reply`` and fake Raven Bots that record
what they send. DB-free, no provider, no network.
"""

import json
from unittest.mock import MagicMock

import pytest

from t501_fakes import AUTHOR, World

CHOSEN = "maintenance_bot"
BOTS = ("sales_order_bot", "iot_sensor_bot", "payment_bot", "manufacturing_bot", CHOSEN)


class Site:
    """World plus Raven Bots (recorders), their Raven Users, the setting and
    the log lines."""

    def __init__(self, monkeypatch):
        import frappe

        from raven_ai_agent.api import agent

        self.w = World(monkeypatch)
        self.frappe = frappe
        self.setting = None
        self.raven_users = {b: {"enabled": 1} for b in BOTS}
        self.bot_user = {b: b for b in BOTS}  # Raven Bot -> its Raven User
        self.existing = set(BOTS)
        self.sent = []  # (bot, kwargs)
        self.inserted = []  # raw Raven Message inserts: their "bot"
        self.warnings = []
        self.errors = []
        self.reads = []
        self.bots = {}
        for b in BOTS:
            rec = MagicMock(name=b)
            rec.name = b
            rec.send_message.side_effect = (lambda b: lambda **kw: self.sent.append((b, kw)) or f"MSG-{b}")(b)
            self.bots[b] = rec
        world_get_doc = self.w._get_doc

        def get_doc(*args, **kw):
            if args[:1] == ("Raven Bot",):
                if args[1] in self.existing:
                    return self.bots[args[1]]
                self.w.local.message_log.append(json.dumps({"message": f"Raven Bot {args[1]} not found"}))
                raise frappe.DoesNotExistError(f"Raven Bot {args[1]} not found")
            if args and isinstance(args[0], dict) and args[0].get("doctype") == "Raven Message":
                self.inserted.append(args[0].get("bot", "<none>"))
            return world_get_doc(*args, **kw)

        def get_value(doctype, name=None, fieldname=None, *a, **k):
            self.reads.append((doctype, name, fieldname))
            if doctype == "Raven Bot" and fieldname == "raven_user":
                return self.bot_user.get(name) if name in self.existing else None
            if doctype == "Raven User" and fieldname == "enabled":
                return (self.raven_users.get(name) or {}).get("enabled")
            return None

        def get_single_value(doctype, field, *a, **k):
            if field == "ai_reply_bot":
                self.reads.append(("Singles", doctype, field))
                if isinstance(self.setting, Exception):
                    raise self.setting
                return self.setting
            return {"enabled": 1}.get(field)

        frappe.get_doc.side_effect = get_doc
        self.w.db.get_value.side_effect = get_value
        self.w.db.get_single_value.side_effect = get_single_value
        self.w.db.exists.side_effect = lambda dt, name=None, *a, **k: (
            name if dt == "Raven Bot" and name in self.existing else None)
        log = MagicMock()
        log.warning.side_effect = lambda m, *a, **k: self.warnings.append(m)
        log.error.side_effect = lambda m, *a, **k: self.errors.append(m)
        monkeypatch.setattr(agent, "app_logger", lambda: log)
        monkeypatch.setattr(agent, "_AI_REPLY_BOT_SKIPPED", set(), raising=False)
        monkeypatch.setattr(agent, "publish_message_created_event", lambda *a, **k: None)
        self.agent = agent

    def senders(self):
        return [b for b, _kw in self.sent]


@pytest.fixture()
def site(monkeypatch):
    return Site(monkeypatch)


class FakeAgent:
    def __init__(self, *a, **k):
        pass

    def process_command(self, q):
        return f"answer of {type(self).__name__}"

    def process_query(self, q, *a, **k):
        return {"success": True, "response": "a general answer"}


def _agents(monkeypatch, skill=None):
    """Every agent and the skill router replaced: the routing is real, the
    answers are fixed. ``skill``: the SkillRouter's answer (None: not handled)."""
    from raven_ai_agent.api import agent

    import importlib

    for mod, cls in (("raven_ai_agent.agents.manufacturing_agent", "ManufacturingAgent"),
                     ("raven_ai_agent.agents.payment_agent", "PaymentAgent"),
                     ("raven_ai_agent.agents.workflow_orchestrator", "WorkflowOrchestrator"),
                     ("raven_ai_agent.agents.executive_agent", "ExecutiveAgent")):
        monkeypatch.setattr(importlib.import_module(mod), cls, type(cls, (FakeAgent,), {}))

    class IoTAgent(FakeAgent):
        def process_command(self, q):
            return {"success": True, "response": "iot answer"}

    monkeypatch.setattr(importlib.import_module("raven_ai_agent.agents.iot_agent"), "IoTAgent", IoTAgent)

    class Router:
        last_called = None
        last_error = None

        def route(self, q):
            return skill

    monkeypatch.setattr(importlib.import_module("raven_ai_agent.skills.router"), "SkillRouter", Router)
    monkeypatch.setattr(agent, "RaymondLucyAgent", FakeAgent)


def _hook(site, monkeypatch, text, *, may_chat=True, settings_raise=False, v2=False, skill=None, progress=None):
    from raven_ai_agent.api import agent, agent_role, ai_settings, pipeline_v2, retry

    _agents(monkeypatch, skill)
    monkeypatch.setattr(ai_settings, "is_enabled", lambda *a, **k: True)
    monkeypatch.setattr(agent_role, "user_may_chat", lambda *a, **k: may_chat)
    if settings_raise:
        exc = ai_settings.AISettingsUnavailable("default_provider", "not set")
        monkeypatch.setattr(ai_settings, "load_settings", MagicMock(side_effect=exc))
        monkeypatch.setattr(ai_settings, "report_settings_failure", lambda e: "ref-530")
    else:
        monkeypatch.setattr(ai_settings, "load_settings", lambda *a, **k: {})
    monkeypatch.setattr(pipeline_v2, "is_enabled", lambda *a, **k: v2)
    dispatch = MagicMock(name="dispatch")
    monkeypatch.setattr(pipeline_v2, "dispatch", dispatch)
    if progress is not None:
        real = retry.ChatProgress

        def spy(channel_id, get_bot):
            progress.append(get_bot)
            return real(channel_id, get_bot)

        monkeypatch.setattr(retry, "ChatProgress", spy)
    doc = MagicMock()
    doc.is_bot_message = 0
    doc.text = f"<p>{text}</p>"
    doc.name, doc.channel_id, doc.owner = "MSG-530", "CH-530", AUTHOR
    agent.handle_raven_message_internal(doc, "after_insert")
    return dispatch


IOT_SKILL = {"handled": True, "response": "sensor answer", "skill": "iot_sensor_manager"}
AI_ROUTES = [
    # (id, text, hook kwargs, today's sender)
    ("main_default", "@ai what is preventive maintenance", {}, "iot_sensor_bot"),
    ("main_analytics_951", "@ai kpi dashboard of the week", {}, "sales_order_bot"),
    ("main_keyword_mfg", "@ai show work order list", {}, "manufacturing_bot"),
    ("main_iot_skill", "@ai temperature of room 9", {"skill": IOT_SKILL}, "iot_sensor_bot"),
    ("pre_coa", "@ai validate coa", {"skill": {"handled": True, "response": "coa ok"}}, "iot_sensor_bot"),
    ("audit", "@ai auditar rama 0 SO-99991", {}, "iot_sensor_bot"),
    ("no_access", "@ai hello", {"may_chat": False}, "iot_sensor_bot"),
    ("settings_unreadable", "@ai hello", {"settings_raise": True}, "iot_sensor_bot"),
]


def _run(site, monkeypatch, text, kw):
    from raven_ai_agent.api.handlers import branch0_audit

    monkeypatch.setattr(branch0_audit, "safe_answer", lambda q: "Rama 0 del pedido SO-99991: estado R0.0.")
    return _hook(site, monkeypatch, text, **kw)


# ------------------------------------------------------------ the field ----

def test_the_field_is_one_link_to_raven_bot_after_the_trigger_word():
    import os

    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "raven_ai_agent", "raven_ai_agent",
                        "doctype", "ai_agent_settings", "ai_agent_settings.json")
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    [field] = [f for f in doc["fields"] if f["fieldname"] == "ai_reply_bot"]
    assert field["fieldtype"] == "Link" and field["options"] == "Raven Bot"
    assert "default" not in field and not field.get("reqd")  # empty after migrate
    assert field["label"] == "Default Reply Bot (ai handle)"
    en, es = field["description"].split(" / ")
    assert "Empty: as before" in en and "Vacío: como antes" in es
    order = doc["field_order"]
    assert order[order.index("raven_trigger") + 1] == "ai_reply_bot"


# ------------------------------------------------------------ empty: today ----

@pytest.mark.parametrize("rid,text,kw,today", AI_ROUTES, ids=[r[0] for r in AI_ROUTES])
def test_empty_setting_is_todays_identity_on_every_route(site, monkeypatch, rid, text, kw, today):
    _run(site, monkeypatch, text, kw)
    assert site.senders() == [today], (rid, site.warnings, site.inserted)
    assert site.warnings == [] or all("reply bot" not in w for w in site.warnings)


@pytest.mark.parametrize("rid,text,kw,today", AI_ROUTES, ids=[r[0] for r in AI_ROUTES])
def test_empty_setting_is_byte_equal_to_the_setting_never_read(site, monkeypatch, rid, text, kw, today):
    """The same message with the resolver taken out (today's code path): the same sends, byte for byte."""
    _run(site, monkeypatch, text, kw)
    with_field = list(site.sent)
    other = Site(monkeypatch)
    monkeypatch.setattr(other.agent, "ai_reply_bot", lambda: None, raising=False)
    _run(other, monkeypatch, text, kw)
    assert with_field == other.sent and site.inserted == other.inserted


def test_empty_v2_dispatch_carries_todays_bot(site, monkeypatch):
    dispatch = _hook(site, monkeypatch, "@ai what is preventive maintenance", v2=True)
    assert dispatch.call_args.kwargs["bot_name"] == "iot_sensor_bot"


# ------------------------------------------------------------ set: the chosen bot ----

@pytest.mark.parametrize("rid,text,kw,today", AI_ROUTES, ids=[r[0] for r in AI_ROUTES])
def test_set_setting_answers_as_the_chosen_bot_on_every_ai_route(site, monkeypatch, rid, text, kw, today):
    site.setting = CHOSEN
    _run(site, monkeypatch, text, kw)
    assert site.senders() == [CHOSEN], rid
    assert site.warnings == [] or all("reply bot" not in w for w in site.warnings)


def test_set_setting_reaches_the_v2_job(site, monkeypatch):
    site.setting = CHOSEN
    dispatch = _hook(site, monkeypatch, "@ai what is preventive maintenance", v2=True)
    assert dispatch.call_args.kwargs["bot_name"] == CHOSEN


def test_set_setting_the_v2_job_sends_through_it(site, monkeypatch):
    """The job's ack and answer go through ``_insert_bot_message(…, bot_name)``."""
    from raven_ai_agent.api import pipeline_v2

    pipeline_v2._insert_bot_message("CH-530", "hello", CHOSEN)
    assert site.senders() == [CHOSEN]


def test_set_setting_the_progress_line_comes_from_the_chosen_bot(site, monkeypatch):
    site.setting = CHOSEN
    progress = []
    _hook(site, monkeypatch, "@ai what is preventive maintenance", progress=progress)
    assert [g().name for g in progress] == [CHOSEN]


def test_empty_setting_the_progress_line_is_todays(site, monkeypatch):
    progress = []
    _hook(site, monkeypatch, "@ai what is preventive maintenance", progress=progress)
    assert [g().name for g in progress] == ["iot_sensor_bot"]


def test_set_setting_the_raw_insert_fallback_names_the_chosen_bot(site, monkeypatch):
    """The bot's own send cannot run (get_doc of the bot fails after the check): the raw row names it."""
    site.setting = CHOSEN
    real = site.frappe.get_doc.side_effect

    def get_doc(*args, **kw):
        if args[:2] == ("Raven Bot", CHOSEN):
            raise site.frappe.DoesNotExistError("gone between the check and the post")
        return real(*args, **kw)

    site.frappe.get_doc.side_effect = get_doc
    site.existing.discard("iot_sensor_bot")
    site.existing.discard("sales_order_bot")
    _hook(site, monkeypatch, "@ai what is preventive maintenance")
    assert site.inserted == [CHOSEN]


def test_empty_setting_the_raw_insert_fallback_is_todays(site, monkeypatch):
    site.existing.clear()
    _hook(site, monkeypatch, "@ai what is preventive maintenance")
    assert site.inserted == ["iot_sensor_bot"]


# ------------------------------------------------------------ set but unusable ----

@pytest.mark.parametrize("how", ["missing", "no_raven_user", "disabled"])
def test_unusable_setting_falls_back_to_today_with_one_log_line(site, monkeypatch, how):
    site.setting = CHOSEN
    if how == "missing":
        site.existing.discard(CHOSEN)
    elif how == "no_raven_user":
        site.bot_user[CHOSEN] = None
    else:
        site.raven_users[CHOSEN]["enabled"] = 0
    for _ in range(3):  # three messages, one process
        _run(site, monkeypatch, "@ai what is preventive maintenance", {})
    assert site.senders() == ["iot_sensor_bot"] * 3
    assert not [w for w in site.warnings if "reply bot" in w]  # ERROR level: written outside the dev server
    lines = [e for e in site.errors if "reply bot" in e]
    assert lines == [f"[AI Agent] AI Agent Settings' reply bot {CHOSEN} is missing or its Raven User is disabled: "
                     f"the ai handle answers as before"]
    assert site.w.local.message_log == []  # no red "not found" for the poster


def test_an_unreadable_setting_is_today_and_never_fails_the_answer(site, monkeypatch):
    site.setting = RuntimeError("db gone")
    _run(site, monkeypatch, "@ai what is preventive maintenance", {})
    assert site.senders() == ["iot_sensor_bot"]


@pytest.mark.parametrize("value", ["", "   ", 1, None])
def test_a_value_that_is_not_a_name_is_empty(site, monkeypatch, value):
    site.setting = value
    _run(site, monkeypatch, "@ai what is preventive maintenance", {})
    assert site.senders() == ["iot_sensor_bot"] and not [e for e in site.errors + site.warnings if "reply bot" in e]


def test_a_new_value_that_is_unusable_logs_once_again(site, monkeypatch):
    site.setting = "gone_bot_one"
    _run(site, monkeypatch, "@ai hi", {})
    site.setting = "gone_bot_two"
    _run(site, monkeypatch, "@ai hi", {})
    _run(site, monkeypatch, "@ai hi", {})
    assert len([e for e in site.errors if "reply bot" in e]) == 2


# ------------------------------------------------------------ other handles ----

OTHER_ROUTES = [
    ("sales_order_bot", "@sales_order_bot status of the week", {}, "sales_order_bot"),
    ("iot", "@iot status", {}, "iot_sensor_bot"),
    ("manufacturing", "@manufacturing list", {}, "manufacturing_bot"),
    ("ai_payment", "@ai payment ACC-PAY-99991", {}, "payment_bot"),
    ("payment", "@payment ACC-PAY-99991", {}, "payment_bot"),
    ("workflow", "@workflow status", {}, "iot_sensor_bot"),  # no workflow_orchestrator Raven Bot: today's fallback
    ("iot_no_access", "@iot status", {"may_chat": False}, "iot_sensor_bot"),
]


@pytest.mark.parametrize("rid,text,kw,today", OTHER_ROUTES, ids=[r[0] for r in OTHER_ROUTES])
def test_other_handles_keep_their_own_bots_when_the_setting_is_set(site, monkeypatch, rid, text, kw, today):
    site.setting = CHOSEN
    _run(site, monkeypatch, text, kw)
    assert site.senders() == [today], rid
    assert ("Singles", "AI Agent Settings", "ai_reply_bot") not in site.reads  # not even read


def test_other_handle_v2_route_is_not_the_ai_handle(site, monkeypatch):
    """V2 serves the ai handle only; another handle with the setting set never dispatches with it."""
    site.setting = CHOSEN
    dispatch = _hook(site, monkeypatch, "@iot status", v2=True)
    assert not dispatch.called and site.senders() == ["iot_sensor_bot"]


def test_addressed_bot_name_maps_only_the_ai_handle(site):
    site.setting = CHOSEN
    from raven_ai_agent.api import agent

    assert agent.addressed_bot_name("@ai hi") == CHOSEN
    assert agent.addressed_bot_name("@iot hi") == "iot_sensor_bot"
    assert agent.addressed_bot_name("@ai payment ACC-PAY-99991") == "payment_bot"
    assert agent.addressed_bot_name("@ai please @pipeline run") == "workflow_orchestrator"
    assert agent.addressed_bot_name("hello team") is None
    site.setting = None
    assert agent.addressed_bot_name("@ai hi") == "iot_sensor_bot"


# ------------------------------------------------------------ the audit first ----

@pytest.mark.parametrize("setting", [None, CHOSEN])
def test_the_audit_is_still_answered_first_and_alone(site, monkeypatch, setting):
    site.setting = setting
    from raven_ai_agent.api import pipeline_v2

    dispatch = _run(site, monkeypatch, "@ai auditar rama 0 SO-99991", {"v2": True})
    assert not dispatch.called
    assert len(site.sent) == 1 and site.sent[0][1]["text"].startswith("Rama 0 ")
    assert site.senders() == [setting or "iot_sensor_bot"]
    assert pipeline_v2.dispatch is dispatch


def test_no_provider_call(site, monkeypatch):
    """The egress guard is on the path; nothing here builds a provider."""
    from raven_ai_agent.api import llm_call

    called = []
    monkeypatch.setattr(llm_call, "call_llm", lambda *a, **k: called.append(a) or ("x", "none"))
    site.setting = CHOSEN
    for _rid, text, kw, _t in AI_ROUTES:
        _run(site, monkeypatch, text, kw)
    assert called == []


def test_resolver_is_the_one_place_that_reads_the_setting():
    import inspect

    from raven_ai_agent.api import agent

    src = inspect.getsource(agent)
    assert src.count("ai_reply_bot_setting(") == 1
    assert src.count("ai_reply_bot() if label == \"ai\"") == 1  # addressed_bot_name, for the ai handle only
    assert src.count("ai_bot = ai_reply_bot()") == 1  # the hook, after the Enabled gate


# ------------------------------------------------------------ fix round ----

def test_the_agent_switched_off_reads_no_setting_and_logs_nothing(site, monkeypatch):
    """S1: the resolver runs after the Enabled gate."""
    from raven_ai_agent.api import ai_settings

    site.setting = "gone_bot_one"  # would log if read
    _hook(site, monkeypatch, "@ai what is preventive maintenance")
    site.sent.clear()
    site.reads.clear()
    monkeypatch.setattr(ai_settings, "is_enabled", lambda *a, **k: False)
    from raven_ai_agent.api import agent

    monkeypatch.setattr(agent, "_AI_REPLY_BOT_SKIPPED", set())
    site.errors.clear()
    doc = MagicMock()
    doc.is_bot_message = 0
    doc.text = "<p>@ai hello</p>"
    doc.name, doc.channel_id, doc.owner = "MSG-531", "CH-530", AUTHOR
    agent.handle_raven_message_internal(doc, "after_insert")
    assert ("Singles", "AI Agent Settings", "ai_reply_bot") not in site.reads
    assert site.errors == [] and site.sent == []


@pytest.mark.parametrize("setting", [None, CHOSEN])
def test_the_pre_processor_nothing_done_reply_comes_from_the_ai_reply_bot(site, monkeypatch, setting):
    """S2 (the reader's T11): "@ai confirm" takes a pre:coa plan whose skill is not called."""
    from raven_ai_agent.api import chat_guard

    site.setting = setting

    def take(user, channel, route, keep_other=False):
        return {"canonical": "validate coa COA-26-0001", "bot": None} if route == "pre:coa" else None

    monkeypatch.setattr(chat_guard, "take", take)
    _hook(site, monkeypatch, "@ai confirm")
    assert [(b, kw["text"]) for b, kw in site.sent] == [(setting or "iot_sensor_bot", chat_guard.NOTHING_DONE)]


def test_the_unusable_line_is_logged_at_error_level_on_the_app_logger(site, monkeypatch):
    """D1: Frappe's app loggers write ERROR and above outside the dev server; the line goes out with .error."""
    site.setting = "gone_bot_one"
    from raven_ai_agent.api import agent

    assert agent.ai_reply_bot() is None
    assert site.errors == ["[AI Agent] AI Agent Settings' reply bot gone_bot_one is missing or its Raven User is "
                           "disabled: the ai handle answers as before"]
    assert site.warnings == []
