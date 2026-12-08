"""TASKS-472 E.6: @iot asks the same provider client as @ai.

default_provider (MiniMax here), then fallback_provider, with @iot's own system
prompt; no native Ollama /api/* call, no IoT Ollama Settings read. The MiniMax
provider is the real class; httpx.Client is a stub that records the request
and answers 200, and `requests` is a tripwire. Nothing leaves the process.
"""

import inspect
from unittest.mock import MagicMock

import httpx
import pytest


@pytest.fixture(autouse=True)
def _author_holds_the_agent_role(monkeypatch):
    """TASKS-475e ruling 1: the chat messages in this file come from an
    AI Agent User (doc.owner), so they pass the role check and are routed."""
    import frappe

    monkeypatch.setattr(
        frappe, "get_roles", lambda *a, **k: ["AI Agent User"], raising=False
    )


KEY = "sk-cp-IOT-KEY-2222"


class SettingsDoc:
    def __init__(self, **fields):
        self.fields = {
            "default_provider": "MiniMax",
            "fallback_provider": "",
            "max_tokens": 2000,
            **fields,
        }
        self.secrets = {"minimax_api_key": KEY, "openai_api_key": "sk-openai-fb"}

    def get(self, fieldname, default=None):
        if fieldname in self.secrets:
            return "*" * 8
        return self.fields.get(fieldname, default)

    def get_password(self, fieldname, raise_exception=True):
        return self.secrets[fieldname]


@pytest.fixture()
def fm(monkeypatch):
    import frappe
    import requests

    frappe.logger = MagicMock(return_value=MagicMock())
    frappe.conf = {}
    frappe.log_error = MagicMock(name="log_error")
    frappe.enqueue = MagicMock()
    frappe.flags = MagicMock()
    frappe.db.commit = MagicMock()
    frappe.db.exists = MagicMock(return_value=False)
    frappe.db.get_single_value = MagicMock(
        side_effect=lambda dt, f, *a, **k: {
            "enabled": 1,
            "agent_pipeline_v2_enabled": 0,
        }.get(f)
    )
    frappe.get_single = MagicMock(return_value=SettingsDoc())
    bot = MagicMock(name="bot")
    frappe.get_doc = MagicMock(return_value=bot)

    def no_requests(*a, **kw):
        raise AssertionError("requests was called: " + str(a[:1]))

    for verb in ("get", "post", "put", "request"):
        monkeypatch.setattr(requests, verb, no_requests)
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
                json={"choices": [{"message": {"content": "iot stub answer"}}]},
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
    agent_mod.handle_raven_message_internal(doc, "after_insert")


def _reply(fm):
    calls = fm.get_doc.return_value.send_message.call_args_list
    assert len(calls) == 1, calls
    return calls[0].kwargs["text"]


class TestIotOnTheProviderLayer:
    def test_iot_ask_reaches_minimax_with_its_own_prompt(self, fm, minimax_stub):
        sent, _ = minimax_stub
        _send("@iot ask what does a DHT22 measure")
        assert _reply(fm) == "iot stub answer"
        assert len(sent) == 1
        body = sent[0]["json"]
        assert (
            sent[0]["url"].endswith("/chat/completions")
            and "/api/" not in sent[0]["url"]
        )
        assert body["model"] == "MiniMax-M3"
        assert body["messages"][0]["role"] == "system"
        from raven_ai_agent.agents.iot_agent import IOT_SYSTEM_PROMPT

        assert body["messages"][0]["content"] == IOT_SYSTEM_PROMPT
        # the @iot route lower-cases the text before the agent sees it (as before)
        assert body["messages"][-1] == {
            "role": "user",
            "content": "what does a dht22 measure",
        }
        assert not fm.log_error.called

    def test_plain_iot_text_is_a_question_too(self, fm, minimax_stub):
        sent, _ = minimax_stub
        _send("@iot hello there")
        assert _reply(fm) == "iot stub answer" and len(sent) == 1

    def test_only_ai_agent_settings_is_read(self, fm, minimax_stub):
        _send("@iot ask hi")
        assert {c.args[0] for c in fm.get_single.call_args_list} == {
            "AI Agent Settings"
        }

    def test_fallback_provider_is_used_when_the_default_fails(
        self, fm, minimax_stub, monkeypatch
    ):
        import types

        from raven_ai_agent.providers import openai_provider

        _, state = minimax_stub
        state["status"] = 500
        fm.get_single = MagicMock(return_value=SettingsDoc(fallback_provider="OpenAI"))
        answer = types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=types.SimpleNamespace(content="fb"))]
        )
        client = MagicMock()
        client.chat.completions.create.return_value = answer
        monkeypatch.setattr(openai_provider, "OpenAI", lambda **kw: client)
        _send("@iot ask hi")
        assert _reply(fm) == "fb"
        assert fm.log_error.call_count == 1  # the MiniMax 500 (E.5)

    def test_provider_error_gives_the_logged_ref(self, fm, minimax_stub):
        _, state = minimax_stub
        state["status"] = 404
        _send("@iot ask hi")
        text = _reply(fm)
        msg = fm.log_error.call_args.kwargs["message"]
        assert fm.log_error.call_count == 1 and "status: HTTP 404" in msg
        ref = msg.split("ref: ")[1].split("\n")[0]
        assert ref in text and "no pudo procesar" in text

    @pytest.mark.parametrize("cmd", ["status", "models", "pull tinyllama", "help"])
    def test_commands_that_need_no_provider_call_none(self, fm, minimax_stub, cmd):
        sent, _ = minimax_stub
        _send(f"@iot {cmd}")
        assert sent == []
        text = _reply(fm)
        assert "ollama" not in text.lower() or cmd.startswith("pull")

    def test_switched_off_iot_sends_nothing(self, fm, minimax_stub):
        sent, _ = minimax_stub
        fm.db.get_single_value = MagicMock(return_value=0)
        _send("@iot ask hi")
        assert sent == [] and not fm.get_doc.called


class TestNoNativeOllama:
    def test_no_native_api_paths_and_no_iot_ollama_settings(self):
        from raven_ai_agent.agents import iot_agent

        src = inspect.getsource(iot_agent)
        for path in (
            "/api/generate",
            "/api/tags",
            "/api/pull",
            "IoT Ollama Settings",
            "IoTOllamaSettings",
        ):
            code = "\n".join(
                ln for ln in src.splitlines() if not ln.lstrip().startswith("#")
            )
            assert path not in code.split('"""', 2)[-1], path
        assert not hasattr(iot_agent, "requests")
        assert not hasattr(iot_agent, "get_ollama_config")
