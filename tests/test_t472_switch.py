"""TASKS-472 E.2: AI Agent Settings.enabled switches every agent path off.

Off: a Raven message to @ai, @iot or a named bot returns before any routing or
provider call; nothing is posted and nothing is enqueued. On: routing runs as
before. DB-free (tests/conftest.py mocks frappe); every provider is stubbed and
no test opens a socket.
"""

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


@pytest.fixture()
def fm():
    import frappe

    frappe.logger = MagicMock(return_value=MagicMock())
    frappe.conf = {}
    frappe.get_doc = MagicMock(name="get_doc")
    frappe.enqueue = MagicMock(name="enqueue")
    frappe.delete_doc = MagicMock(name="delete_doc")
    frappe.log_error = MagicMock(name="log_error")
    frappe.db.commit = MagicMock()
    frappe.flags = MagicMock()
    frappe.flags.ignore_permissions = False
    # With the switch on, the hook loads AI Agent Settings strictly (E.4).
    frappe.get_single = MagicMock(return_value=_SettingsDoc())
    return frappe


class _SettingsDoc:
    fields = {"default_provider": "MiniMax", "max_tokens": 2000}

    def get(self, fieldname, default=None):
        return self.fields.get(fieldname, default)

    def get_password(self, fieldname, raise_exception=True):
        raise AssertionError("no secret is stored in this fake")


def _posted_texts(fm):
    """Texts sent through a Raven Bot or inserted as a Raven Message."""
    out = []
    for c in fm.get_doc.call_args_list:
        if (
            c.args
            and isinstance(c.args[0], dict)
            and c.args[0].get("doctype") == "Raven Message"
        ):
            out.append(c.args[0]["text"])
    bot = fm.get_doc.return_value
    for c in bot.send_message.call_args_list:
        out.append(c.kwargs.get("text"))
    return out


def _switch(frappe, enabled, v2=1):
    def gsv(doctype, field, *a, **kw):
        return {
            "enabled": enabled,
            "agent_pipeline_v2_enabled": v2,
            "pipeline_ack_enabled": 0,
        }.get(field)

    frappe.db.get_single_value = MagicMock(side_effect=gsv)


def _msg(text):
    doc = MagicMock()
    doc.name = "MSG-1"
    doc.text = f"<p>{text}</p>"
    doc.is_bot_message = 0
    doc.channel_id = "chan-1"
    doc.owner = "user-one"
    return doc


AGENT_MESSAGES = [
    "@ai what are my open orders",
    "@ai help",
    "@ai scan sales order SO-00123",
    "@ai validate COA-26-0010",
    "@iot ask what is a sensor",
    "@iot",
    "@sales_order_bot status",
    "@sales_order_follow_up SO-00123",
    "@rnd_bot formula 0302",
    "@executive",
    "@manufacturing status",
    "@mfg status",
    "@payment ACC-PAY-0001",
    "@workflow run",
    "@orchestrator status",
    "@pipeline status",
]


def _run_off(fm, text):
    from raven_ai_agent.api import agent as agent_mod

    with (
        patch("raven_ai_agent.api.pipeline_v2.dispatch") as dispatch,
        patch("raven_ai_agent.api.pipeline_v2.is_enabled") as v2_flag,
        patch("raven_ai_agent.agents.iot_agent.IoTAgent") as iot,
        patch("raven_ai_agent.api.agent.RaymondLucyAgent") as v1,
        patch("raven_ai_agent.api.agent.get_provider") as get_provider,
        patch("raven_ai_agent.skills.router.SkillRouter") as router,
    ):
        agent_mod.handle_raven_message_internal(_msg(text), "after_insert")
    return dict(
        dispatch=dispatch,
        v2_flag=v2_flag,
        iot=iot,
        v1=v1,
        get_provider=get_provider,
        router=router,
    )


class TestSwitchOff:
    @pytest.mark.parametrize("text", AGENT_MESSAGES)
    def test_off_routes_nothing_posts_nothing(self, fm, text):
        _switch(fm, enabled=0)
        seen = _run_off(fm, text)
        for name, mock in seen.items():
            assert (
                not mock.called
            ), f"{name} was reached with the switch off for {text!r}"
        assert (
            not fm.get_doc.called
        ), "a document was read or posted with the switch off"
        assert not fm.enqueue.called
        assert not fm.db.commit.called

    @pytest.mark.parametrize("value", [None, 0, "0", "", False])
    def test_every_off_value_is_off(self, fm, value):
        _switch(fm, enabled=value)
        seen = _run_off(fm, "@iot ask hello")
        assert not seen["iot"].called and not fm.get_doc.called

    @pytest.mark.parametrize("value", [2, "yes", "on", object()])
    def test_a_value_that_is_not_a_check_value_is_never_on(self, fm, value):
        _switch(fm, enabled=value)
        seen = _run_off(fm, "@ai what are my open orders")
        assert not any(m.called for m in seen.values())
        assert not fm.enqueue.called
        # E.4: it cannot be read as a switch, so one Error Log row and the
        # bilingual reply, and nothing else.
        assert fm.log_error.call_count == 1
        texts = _posted_texts(fm)
        assert (
            len(texts) == 1
            and "could not be read" in texts[0]
            and "No se pudo leer" in texts[0]
        )

    def test_a_switch_that_cannot_be_read_is_never_on(self, fm):
        fm.db.get_single_value = MagicMock(side_effect=RuntimeError("db down"))
        seen = _run_off(fm, "@ai what are my open orders")
        assert not any(m.called for m in seen.values())
        assert not fm.enqueue.called
        assert fm.log_error.call_count == 1
        assert len(_posted_texts(fm)) == 1

    def test_a_message_for_no_agent_reads_no_settings(self, fm):
        _switch(fm, enabled=1)
        from raven_ai_agent.api import agent as agent_mod

        agent_mod.handle_raven_message_internal(
            _msg("hello team, lunch at one"), "after_insert"
        )
        assert not fm.db.get_single_value.called
        assert not fm.get_doc.called


class TestSwitchOn:
    def test_on_at_routes_to_pipeline_v2(self, fm):
        _switch(fm, enabled=1, v2=1)
        from raven_ai_agent.api import agent as agent_mod

        agent_mod.handle_raven_message_internal(
            _msg("@ai what are my open orders"), "after_insert"
        )
        fm.enqueue.assert_called_once()
        kw = fm.enqueue.call_args.kwargs
        assert "query" not in kw  # TASKS-493 A3: the job carries the name
        assert kw["message_name"]

    def test_on_iot_reaches_the_iot_agent_and_replies(self, fm):
        _switch(fm, enabled=1, v2=0)
        bot = MagicMock()
        fm.get_doc = MagicMock(return_value=bot)
        from raven_ai_agent.api import agent as agent_mod

        with patch("raven_ai_agent.agents.iot_agent.IoTAgent") as iot:
            iot.return_value.process_command.return_value = {
                "success": True,
                "response": "stub answer",
            }
            agent_mod.handle_raven_message_internal(
                _msg("@iot ask hello"), "after_insert"
            )
        iot.return_value.process_command.assert_called_once_with("ask hello")
        bot.send_message.assert_called_once()
        assert bot.send_message.call_args.kwargs["text"] == "stub answer"


class TestAddressedCoversEveryRoute:
    @pytest.mark.parametrize(
        "text", AGENT_MESSAGES + ["@AI upper case", "please ask @iot", "@ai payment x"]
    )
    def test_every_routed_mention_is_addressed(self, text):
        from raven_ai_agent.api.agent import _agent_addressed

        assert _agent_addressed(text)

    @pytest.mark.parametrize(
        "text", ["hello", "lunch at one", "", "ai without the at sign"]
    )
    def test_plain_chat_is_not_addressed(self, text):
        from raven_ai_agent.api.agent import _agent_addressed

        assert not _agent_addressed(text)


class TestPipelineJobRereadsTheSwitch:
    def test_job_enqueued_before_switch_off_routes_nothing(self, fm):
        _switch(fm, enabled=0)
        from raven_ai_agent.api import pipeline_v2

        with patch("raven_ai_agent.api.dispatcher.route") as route:
            pipeline_v2.process_command(
                request_id="r1",
                message_name="MSG-1",
                channel_id="chan-1",
                query="what are my open orders",
                user="user-one",
                ack_name="ACK-1",
            )
        assert not route.called
        assert not fm.get_doc.called, "nothing may be posted or audited"
        fm.delete_doc.assert_called_once_with(
            "Raven Message", "ACK-1", ignore_permissions=True, force=True
        )

    def test_job_runs_when_on(self, fm):
        _switch(fm, enabled=1)
        from raven_ai_agent.api import pipeline_v2

        with patch(
            "raven_ai_agent.api.dispatcher.route",
            return_value={"success": True, "response": "ok"},
        ) as route:
            pipeline_v2.process_command(
                request_id="r1",
                message_name="MSG-1",
                channel_id="chan-1",
                query="q",
                user="user-one",
                ack_name=None,
            )
        route.assert_called_once()


class TestWhitelistedApis:
    @pytest.fixture(autouse=True)
    def _agent_role(self, monkeypatch):
        # TASKS-475c ruling 3: the caller of these whitelisted APIs holds the
        # agent role (the role rules are in test_t475c_r3_whitelist_lock.py).
        import frappe

        monkeypatch.setattr(
            frappe,
            "get_roles",
            MagicMock(return_value=["AI Agent User"]),
            raising=False,
        )

    def test_process_message_off_builds_no_agent(self, fm):
        _switch(fm, enabled=0)
        from raven_ai_agent.api import agent as agent_mod

        with patch("raven_ai_agent.api.agent.RaymondLucyAgent") as v1:
            out = agent_mod.process_message("show my orders")
        assert not v1.called
        assert out["error"] == "AI_AGENT_DISABLED"
        assert "apagado" in out["response"] and "switched off" in out["response"]

    @pytest.mark.parametrize("fn", ["process_message_v2", "route_to_skill"])
    def test_v2_apis_off_build_no_agent(self, fm, fn):
        _switch(fm, enabled=0)
        from raven_ai_agent.api import agent_v2

        with patch("raven_ai_agent.api.agent_v2.RaymondLucyAgentV2") as v2:
            out = getattr(agent_v2, fn)("show my orders")
        assert not v2.called
        assert out["error"] == "AI_AGENT_DISABLED"

    def test_process_message_on_builds_the_agent(self, fm):
        _switch(fm, enabled=1)
        from raven_ai_agent.api import agent as agent_mod

        with patch("raven_ai_agent.api.agent.RaymondLucyAgent") as v1:
            v1.return_value.process_query.return_value = {
                "success": True,
                "response": "stub",
            }
            out = agent_mod.process_message("show my orders")
        assert v1.called and out["response"] == "stub"
