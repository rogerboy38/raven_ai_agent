"""R3: end-to-end tests for the LIVE message path.

Covers the previously untested chain:
  Raven Message (after_insert) -> handle_raven_message -> flag check
  -> ack + enqueue -> process_command -> dispatcher -> reply + audit.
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
def frappe_mock():
    import frappe
    if not hasattr(frappe, "logger"):
        frappe.logger = MagicMock(return_value=MagicMock())
    if not hasattr(frappe, "conf"):
        frappe.conf = MagicMock()
    return frappe


def _settings(frappe, flag=1, ack=1, enabled=1):
    # `enabled` is AI Agent Settings.enabled, the TASKS-472 E.2 switch.
    def gsv(doctype, field):
        return {"agent_pipeline_v2_enabled": flag, "pipeline_ack_enabled": ack,
                "enabled": enabled}.get(field)
    frappe.db.get_single_value = MagicMock(side_effect=gsv)
    # TASKS-472 E.4: with the switch on the hook loads AI Agent Settings
    # strictly before routing, so the fake must be a readable settings doc.
    frappe.get_single = MagicMock(return_value=_SettingsDoc())


class _SettingsDoc:
    fields = {"default_provider": "OpenAI", "max_tokens": 2000, "confidence_threshold": 0.7}

    def get(self, fieldname, default=None):
        return self.fields.get(fieldname, default)

    def get_password(self, fieldname, raise_exception=True):
        raise AssertionError("no secret is stored in this fake")


def _raven_doc(text="<p>@ai help</p>"):
    doc = MagicMock()
    doc.name = "MSG-0001"
    doc.text = text
    doc.is_bot_message = 0
    doc.channel_id = "general"
    doc.owner = "hugh@x.com"
    return doc


class TestHookDiversion:
    def test_flag_on_acks_and_enqueues_without_legacy_path(self, frappe_mock):
        from raven_ai_agent.api import agent as agent_mod
        _settings(frappe_mock, flag=1)
        bot = MagicMock(); bot.send_message.return_value = "ACK-1"
        ack_doc = MagicMock(); ack_doc.name = "ACK-1"

        def get_doc(*args):
            return bot if args and args[0] == "Raven Bot" else ack_doc
        frappe_mock.get_doc = MagicMock(side_effect=get_doc)
        frappe_mock.enqueue = MagicMock()

        agent_mod.handle_raven_message_internal(_raven_doc(), "after_insert")

        frappe_mock.enqueue.assert_called_once()
        kwargs = frappe_mock.enqueue.call_args.kwargs
        assert "query" not in kwargs  # TASKS-493 A3: no text in the job
        assert kwargs["channel_id"] == "general"
        assert kwargs["user"] == "hugh@x.com"

    def test_flag_off_skips_v2_entirely(self, frappe_mock):
        from raven_ai_agent.api import agent as agent_mod
        _settings(frappe_mock, flag=0)
        frappe_mock.enqueue = MagicMock()
        frappe_mock.get_doc = MagicMock(return_value=MagicMock())
        with patch("raven_ai_agent.api.pipeline_v2.dispatch") as dispatch:
            try:
                agent_mod.handle_raven_message_internal(_raven_doc("<p>hello no trigger</p>"), "after_insert")
            except Exception:
                pass  # legacy path may fail in mock env; V2 must not be touched
            dispatch.assert_not_called()

    def test_bot_messages_ignored(self, frappe_mock):
        from raven_ai_agent.api import agent as agent_mod
        _settings(frappe_mock, flag=1)
        frappe_mock.enqueue = MagicMock()
        doc = _raven_doc(); doc.is_bot_message = 1
        agent_mod.handle_raven_message_internal(doc, "after_insert")
        frappe_mock.enqueue.assert_not_called()


class TestFullChain:
    def test_enqueue_to_reply_and_audit(self, frappe_mock):
        """Run the captured job inline: dispatcher result must land as a
        bot reply and an audit row carrying the dispatcher stage."""
        from raven_ai_agent.api import agent as agent_mod, pipeline_v2
        _settings(frappe_mock, flag=1)
        inserted = []
        bot = MagicMock(); bot.send_message.return_value = "ACK-1"

        def get_doc(*args):
            if args and args[0] == "Raven Bot":
                return bot
            d = MagicMock(); d.name = "M-X"
            if args and isinstance(args[0], dict):
                inserted.append(args[0])
            return d
        frappe_mock.get_doc = MagicMock(side_effect=get_doc)
        frappe_mock.delete_doc = MagicMock()
        frappe_mock.db.commit = MagicMock()
        frappe_mock.enqueue = MagicMock()

        html = "<p>@ai validate COA-26-0010</p>"
        agent_mod.handle_raven_message_internal(_raven_doc(html), "after_insert")
        job = frappe_mock.enqueue.call_args
        job_kwargs = {k: v for k, v in job.kwargs.items() if k not in ("queue", "timeout")}

        # TASKS-493 A3: the worker reads the message text again
        get_value = frappe_mock.db.get_value
        frappe_mock.db.get_value = MagicMock(
            side_effect=lambda *a, **k: html
            if a[:1] == ("Raven Message",) and a[2:3] == ("text",)
            else get_value(*a, **k)
        )
        with patch("raven_ai_agent.api.dispatcher.route", return_value={
            "success": True, "response": "COA ok", "skill_used": "coa_validator",
            "stage": "skill_exact", "context_used": {},
        }) as route:
            pipeline_v2.process_command(**job_kwargs)
        assert route.call_args.args[0] == "validate COA-26-0010"

        audits = [p for p in inserted if p.get("doctype") == "AI Routing Audit Log"]
        assert audits and audits[0]["resolved_intent"] == "skill_exact"
        assert audits[0]["selected_skill"] == "coa_validator"
        assert audits[0]["routing_status"] == "Routed"
        bot.send_message.assert_any_call(channel_id="general", text="COA ok", markdown=True)
