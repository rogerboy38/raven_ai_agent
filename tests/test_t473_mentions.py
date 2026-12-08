"""TASKS-473 F.4: a bot answers only when it is addressed by its @mention.

Triggers after F.4 (``api/agent.py``):
- at the start of the message: ``@payment``; ``@ai`` was read there too
  until TASKS-475e ruling 8 made it read anywhere (V2 dispatch when Pipeline
  V2 is on, else the legacy @ai routing);
- anywhere in the message: ``@sales_order_bot``, ``@sales_order_follow_up``,
  ``@rnd_bot``, ``@executive``, ``@iot``, ``@manufacturing``, ``@mfg``,
  ``@workflow``, ``@orchestrator``, ``@pipeline``.
A mention is "@" + handle as a whole token (any case). Bare words ("iot",
"executive", "manufacturing", inside a word or not) route nothing, read no
settings and post nothing. The sensor-alert refusal stays.
``_agent_addressed`` (the gate in front of the routing) says yes exactly when
the routing reaches an agent.

DB-free (tests/conftest.py mocks frappe); every agent class is a stub.
"""

from contextlib import ExitStack
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture(autouse=True)
def _author_holds_the_agent_role(monkeypatch):
    """TASKS-475e ruling 1: the chat messages in this file come from an
    AI Agent User (doc.owner), so they pass the role check and are routed."""
    import frappe

    monkeypatch.setattr(
        frappe, "get_roles", lambda *a, **k: ["AI Agent User"], raising=False
    )


class _SettingsDoc:
    fields = {"default_provider": "MiniMax", "max_tokens": 2000}

    def get(self, fieldname, default=None):
        return self.fields.get(fieldname, default)

    def get_password(self, fieldname, raise_exception=True):
        raise AssertionError("no secret is stored in this fake")


@pytest.fixture()
def fm(monkeypatch):
    import frappe

    state = {"enabled": 1, "v2": 0}

    def gsv(doctype, field, *a, **kw):
        return {
            "enabled": state["enabled"],
            "agent_pipeline_v2_enabled": state["v2"],
            "pipeline_ack_enabled": 0,
        }.get(field)

    monkeypatch.setattr(
        frappe, "logger", MagicMock(return_value=MagicMock()), raising=False
    )
    monkeypatch.setattr(frappe, "log_error", MagicMock(name="log_error"), raising=False)
    monkeypatch.setattr(frappe, "get_doc", MagicMock(name="get_doc"), raising=False)
    monkeypatch.setattr(
        frappe, "get_single", MagicMock(return_value=_SettingsDoc()), raising=False
    )
    monkeypatch.setattr(frappe, "enqueue", MagicMock(name="enqueue"), raising=False)
    monkeypatch.setattr(frappe, "flags", MagicMock(), raising=False)
    monkeypatch.setattr(frappe.db, "get_single_value", MagicMock(side_effect=gsv))
    monkeypatch.setattr(frappe.db, "commit", MagicMock())
    monkeypatch.setattr(frappe.db, "exists", MagicMock(return_value=True))
    frappe._t473_state = state
    return frappe


def _msg(text):
    doc = MagicMock()
    doc.name = "MSG-1"
    doc.text = f"<p>{text}</p>"
    doc.is_bot_message = 0
    doc.channel_id = "chan-1"
    doc.owner = "user-one"
    return doc


AGENTS = {
    "followup": "raven_ai_agent.agents.SalesOrderFollowupAgent",
    "rnd": "raven_ai_agent.agents.RnDAgent",
    "executive": "raven_ai_agent.agents.executive_agent.ExecutiveAgent",
    "iot": "raven_ai_agent.agents.iot_agent.IoTAgent",
    "mfg": "raven_ai_agent.agents.manufacturing_agent.ManufacturingAgent",
    "payment": "raven_ai_agent.agents.payment_agent.PaymentAgent",
    "workflow": "raven_ai_agent.agents.workflow_orchestrator.WorkflowOrchestrator",
    "v1": "raven_ai_agent.api.agent.RaymondLucyAgent",
    "router": "raven_ai_agent.skills.router.SkillRouter",
    "v2_dispatch": "raven_ai_agent.api.pipeline_v2.dispatch",
    "provider": "raven_ai_agent.api.agent.get_provider",
}


def _route(fm, text):
    """Run the hook; return the names of the stubs that were reached."""
    from raven_ai_agent.api import agent as agent_mod

    with ExitStack() as stack:
        mocks = {
            name: stack.enter_context(patch(target)) for name, target in AGENTS.items()
        }
        for name in ("followup", "rnd", "executive", "mfg", "payment", "workflow"):
            mocks[name].return_value.process_command.return_value = "stub answer"
        mocks["iot"].return_value.process_command.return_value = {
            "success": True,
            "response": "stub answer",
        }
        mocks["router"].return_value.route.return_value = {
            "handled": True,
            "response": "stub answer",
            "skill": "stub",
        }
        agent_mod.handle_raven_message_internal(_msg(text), "after_insert")
    return {name for name, m in mocks.items() if m.called}


MENTIONS = [
    ("@ai what are my open orders", {"router"}),
    ("@AI what are my open orders", {"router"}),
    ("@ai, what are my open orders", {"router"}),
    ("@iot ask what a DHT22 measures", {"iot"}),
    ("@IoT status", {"iot"}),
    ("please ask @iot what a DHT22 measures", {"iot"}),
    ("@iot", {"iot"}),
    ("@sales_order_bot status", {"router"}),
    ("@sales_order_follow_up SO-00123", {"followup"}),
    ("@rnd_bot formula 0302", {"rnd"}),
    ("@executive", {"executive"}),
    ("summary for @executive please", {"executive"}),
    ("@manufacturing status", {"mfg"}),
    ("@mfg status", {"mfg"}),
    ("@payment ACC-PAY-0001", {"payment"}),
    ("@ai payment ACC-PAY-0001", {"payment"}),
    ("hello @ai", {"router"}),  # TASKS-475e ruling 8: @ai anywhere
    ("@workflow run", {"workflow"}),
    ("@orchestrator status", {"workflow"}),
    ("@pipeline status", {"workflow"}),
]

BARE_WORDS = [
    "iot",
    "the iot sensor is hot",
    "IoT",
    "patriot",
    "Elliot will be late",
    "executive meeting at three",
    "the executives agreed",
    "manufacturing plan for monday",
    "mfg status",
    "sales_order_bot status",
    "sales_order_follow_up SO-00123",
    "rnd_bot formula",
    "workflow run",
    "orchestrator status",
    "pipeline status",
    "payment due",
    "ai what are my open orders",
    # inside a word or an address
    "@aircraft parts",
    "@iotx status",
    "@iot_sensor status",
    "@executives",
    "@manufacturings",
    "@payments",
    "ask me@iot.invalid",
    "write to @iot.invalid",
    "x@executive",
    # a "." before the "@" is part of the word or address (second read, M15)
    "x.@iot status",
    "see x.@iot",
    "x.@executive",
    "x.@iot_sensor_bot status",
    "@ai-bot status",
    "mail x@ai.com",
    "name@ai",
    "hello @payment",
    "@workflows run",
    "@pipelines status",
    "@orchestrators",
    "@mfgs",
    "@rnd_bots",
    "@sales_order_bots",
]


class TestMentionsRoute:
    @pytest.mark.parametrize("text, reached", MENTIONS)
    def test_each_mention_reaches_its_agent(self, fm, text, reached):
        assert _route(fm, text) == reached

    def test_ai_goes_to_pipeline_v2_when_it_is_on(self, fm):
        fm._t473_state["v2"] = 1
        assert _route(fm, "@ai what are my open orders") == {"v2_dispatch"}

    @pytest.mark.parametrize("text, _reached", MENTIONS)
    def test_the_gate_says_yes_to_each_mention(self, text, _reached):
        from raven_ai_agent.api.agent import _agent_addressed

        assert _agent_addressed(text) is True


class TestBareWordsRouteNothing:
    @pytest.mark.parametrize("text", BARE_WORDS)
    def test_bare_word_reads_nothing_and_posts_nothing(self, fm, text):
        assert _route(fm, text) == set()
        assert not fm.get_single.called, "settings were read for a bare word"
        assert not fm.db.get_single_value.called, "the switch was read for a bare word"
        assert not fm.get_doc.called and not fm.enqueue.called
        assert not fm.log_error.called

    @pytest.mark.parametrize("text", BARE_WORDS)
    def test_the_gate_says_no(self, text):
        from raven_ai_agent.api.agent import _agent_addressed

        assert _agent_addressed(text) is False

    @pytest.mark.parametrize("text", BARE_WORDS)
    def test_the_routing_itself_takes_no_bare_word(self, fm, text):
        # With the gate forced open, the routing below it must still find no
        # agent: the mirror and the routing read the same mentions.
        with patch("raven_ai_agent.api.agent._agent_addressed", return_value=True):
            reached = _route(fm, text)
        assert reached == set(), f"{text!r} reached {reached}"
        posted = [
            c
            for c in fm.get_doc.call_args_list
            if c.args and isinstance(c.args[0], dict)
        ]
        assert posted == [] and not fm.get_doc.return_value.send_message.called

    @pytest.mark.parametrize("text", BARE_WORDS)
    def test_the_routing_takes_no_bare_word_with_pipeline_v2_on(self, fm, text):
        fm._t473_state["v2"] = 1
        with patch("raven_ai_agent.api.agent._agent_addressed", return_value=True):
            reached = _route(fm, text)
        assert reached == set(), f"{text!r} reached {reached}"

    def test_bare_word_with_unreadable_settings_gets_no_error_reply(self, fm):
        fm.get_single.side_effect = RuntimeError("db gone")
        assert _route(fm, "Elliot will be late") == set()
        assert not fm.log_error.called and not fm.get_doc.called


class TestSensorAlertRefusalStays:
    ALERT = "IoT ALERT from dev-7:\n  HIGH TEMP: 41.0C on dev-7"

    def test_the_alert_is_refused(self, fm):
        assert _route(fm, self.ALERT) == set()
        assert not fm.get_doc.called

    def test_the_alert_is_refused_even_with_a_mention_in_it(self, fm):
        text = "IoT ALERT from @iot dev-7:\n  HIGH TEMP: 41.0C on dev-7"
        assert _route(fm, text) == set()

    def test_the_gate_refuses_the_alert(self):
        from raven_ai_agent.api.agent import _agent_addressed

        assert _agent_addressed(self.ALERT) is False
        assert _agent_addressed("IoT ALERT from @iot dev-7:\n  HIGH TEMP") is False
