"""TASKS-473 F.5: four small user-facing fixes.

(2) Frappe's own "Failed to decrypt key ..." message does not reach the
    poster: the entry its ``frappe.throw`` queued in
    ``frappe.local.message_log`` is taken out again; only the bilingual reply
    shows.

DB-free (tests/conftest.py mocks frappe). MiniMax is the real provider class
with ``httpx.Client`` replaced by a stub. No test opens a socket.
"""

from unittest.mock import MagicMock

import httpx
import pytest

KEY = "sk-cp-SMALL-FIX-8888"
DECRYPT_TEXT = "Failed to decrypt key AI Agent Settings.minimax_api_key"


class SettingsDoc:
    def __init__(self, broken=(), **fields):
        self.fields = {
            "default_provider": "MiniMax",
            "fallback_provider": "",
            "max_tokens": 2000,
            **fields,
        }
        self.secrets = {"minimax_api_key": KEY}
        self.broken = set(broken)

    def get(self, fieldname, default=None):
        if fieldname in self.secrets:
            return "*" * 8
        return self.fields.get(fieldname, default)

    def get_password(self, fieldname, raise_exception=True):
        if fieldname in self.broken:
            # What Frappe's decrypt does: frappe.throw -> msgprint, then raise.
            import frappe

            frappe.local.message_log.append(
                {"message": DECRYPT_TEXT, "indicator": "red", "raise_exception": 1}
            )
            raise frappe.ValidationError(DECRYPT_TEXT)
        return self.secrets[fieldname]


@pytest.fixture()
def fm(monkeypatch):
    import frappe
    import requests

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
    monkeypatch.setattr(
        frappe, "get_single", MagicMock(return_value=SettingsDoc()), raising=False
    )
    monkeypatch.setattr(frappe, "get_doc", MagicMock(name="get_doc"), raising=False)
    monkeypatch.setattr(frappe, "enqueue", MagicMock(name="enqueue"), raising=False)
    monkeypatch.setattr(frappe, "flags", MagicMock(), raising=False)
    monkeypatch.setattr(frappe.db, "get_single_value", MagicMock(side_effect=gsv))
    monkeypatch.setattr(frappe.db, "commit", MagicMock())
    monkeypatch.setattr(frappe.db, "exists", MagicMock(return_value=True))
    monkeypatch.setattr(
        frappe.local, "message_log", [{"message": "earlier note"}], raising=False
    )

    def no_requests(*a, **kw):
        raise AssertionError("requests was called")

    for verb in ("get", "post", "put", "request"):
        monkeypatch.setattr(requests, verb, no_requests)
    frappe._t473_state = state
    return frappe


@pytest.fixture()
def minimax_stub(monkeypatch):
    from raven_ai_agent.providers import minimax

    sent = []
    state = {"status": 200}

    class Client:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, headers=None, json=None):
            sent.append({"url": url, "json": json})
            req = httpx.Request("POST", "http://provider.invalid/v1/chat/completions")
            if state["status"] != 200:
                return httpx.Response(state["status"], json={"error": "x"}, request=req)
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "stub answer"}}]},
                request=req,
            )

    monkeypatch.setattr(minimax.httpx, "Client", Client)
    return sent, state


def _send(text):
    from raven_ai_agent.api import agent as agent_mod

    doc = MagicMock()
    doc.name = "MSG-1"
    doc.text = f"<p>{text}</p>"
    doc.is_bot_message = 0
    doc.channel_id = "chan-1"
    doc.owner = "user-one"
    agent_mod.handle_raven_message(doc, "after_insert")


def _replies(fm):
    out = [
        c.kwargs.get("text")
        for c in fm.get_doc.return_value.send_message.call_args_list
    ]
    for c in fm.get_doc.call_args_list:
        if (
            c.args
            and isinstance(c.args[0], dict)
            and c.args[0].get("doctype") == "Raven Message"
        ):
            out.append(c.args[0]["text"])
    return out


def _rows(fm, title_part):
    return [
        c.kwargs
        for c in fm.log_error.call_args_list
        if title_part in str(c.kwargs.get("title", ""))
    ]


# ------------------------------------------------------------------- (2) --
class TestDecryptMessageDoesNotReachThePoster:
    @pytest.mark.parametrize(
        "text", ["@ai write one sentence", "@iot ask what a DHT22 is"]
    )
    def test_only_the_bilingual_reply_shows(self, fm, minimax_stub, text):
        sent, _ = minimax_stub
        fm.get_single.return_value = SettingsDoc(broken={"minimax_api_key"})
        _send(text)
        assert fm.local.message_log == [{"message": "earlier note"}]
        replies = _replies(fm)
        assert len(replies) == 1
        assert "could not be read" in replies[0] and "No se pudo leer" in replies[0]
        assert DECRYPT_TEXT not in replies[0]
        assert len(_rows(fm, "AI Agent Settings could not be read")) == 1
        assert sent == []

    def test_load_settings_trims_only_what_the_read_added(self, fm):
        from raven_ai_agent.api import ai_settings

        fm.get_single.return_value = SettingsDoc(broken={"minimax_api_key"})
        with pytest.raises(ai_settings.AISettingsUnavailable) as err:
            ai_settings.load_settings()
        assert err.value.where == "minimax_api_key"
        assert fm.local.message_log == [{"message": "earlier note"}]

    def test_a_good_read_leaves_the_log_alone(self, fm):
        from raven_ai_agent.api import ai_settings

        fm.local.message_log.append({"message": "later note"})
        settings = ai_settings.load_settings()
        assert settings["minimax_api_key"] == KEY
        assert len(fm.local.message_log) == 2

    def test_no_message_log_is_no_error(self, fm, monkeypatch):
        from raven_ai_agent.api import ai_settings

        monkeypatch.setattr(fm.local, "message_log", None, raising=False)
        fm.get_single.return_value = SettingsDoc(broken={"minimax_api_key"})
        with pytest.raises(ai_settings.AISettingsUnavailable):
            ai_settings.load_settings()
