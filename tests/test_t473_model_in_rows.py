"""TASKS-473 F.6: every provider-error row names the model actually requested.

For each provider (openai, deepseek, claude, minimax, ollama), both when it
fails to answer (the row's model is the one in the request the stub
received) and when it cannot even be built (the row's model is the one it
would have asked for: ``llm_call.requested_model``, which must agree with the
provider's own ``default_model``). Before F.6 a "not configured" row said
``model: -`` for every provider but OpenAI.

DB-free; every SDK client is a stub. No test opens a socket.
"""

from unittest.mock import MagicMock

import httpx
import pytest

PROVIDERS = ["openai", "deepseek", "claude", "minimax", "ollama"]

BASE = {
    "max_tokens": 2000,
    "openai_api_key": "sk-openai-ROW-1111",
    "deepseek_api_key": "sk-ds-ROW-2222",
    "claude_api_key": "sk-cl-ROW-3333",
    "minimax_api_key": "sk-cp-ROW-4444",
    "ollama_base_url": "http://provider.invalid/v1",
}

# (settings fields, model the request must name) per provider
CASES = {
    "openai": [({"model": None}, "gpt-4o-mini"), ({"model": "gpt-4o"}, "gpt-4o")],
    "deepseek": [
        ({"deepseek_model": None}, "deepseek-chat"),
        ({"deepseek_model": "deepseek-reasoner"}, "deepseek-reasoner"),
    ],
    "claude": [
        ({"claude_model": None}, "claude-3-5-sonnet-20241022"),
        ({"claude_model": "claude-3-haiku-20240307"}, "claude-3-haiku-20240307"),
    ],
    "minimax": [
        ({"minimax_model": None}, "MiniMax-M3"),
        ({"minimax_model": "MiniMax-M3.1-Flash"}, "MiniMax-M3.1-Flash"),
        ({"minimax_model": "MiniMax-M2"}, "MiniMax-M3"),
    ],
    "ollama": [
        ({"ollama_model": None}, "qwen2.5:7b"),
        ({"ollama_model": "llama3:8b"}, "llama3:8b"),
    ],
}

FLAT = [
    (name, fields, model) for name, cases in CASES.items() for fields, model in cases
]


@pytest.fixture()
def fm(monkeypatch):
    import frappe

    monkeypatch.setattr(
        frappe, "logger", MagicMock(return_value=MagicMock()), raising=False
    )
    monkeypatch.setattr(frappe, "log_error", MagicMock(name="log_error"), raising=False)
    return frappe


@pytest.fixture()
def stubs(monkeypatch):
    """Every SDK the providers use, failing with HTTP 500; records the model."""
    from raven_ai_agent.providers import (
        claude,
        deepseek,
        minimax,
        ollama,
        openai_provider,
    )

    asked = []
    err = RuntimeError("server error")
    err.status_code = 500

    def sdk_client(**kw):
        client = MagicMock(name="sdk")

        def create(**kwargs):
            asked.append(kwargs.get("model"))
            raise err

        client.chat.completions.create.side_effect = create
        client.messages.create.side_effect = create
        return client

    for mod in (openai_provider, deepseek, ollama):
        monkeypatch.setattr(mod, "OpenAI", sdk_client)
    monkeypatch.setattr(claude, "ANTHROPIC_AVAILABLE", True)
    monkeypatch.setattr(claude, "Anthropic", sdk_client, raising=False)

    class Client:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, headers=None, json=None):
            asked.append(json.get("model"))
            req = httpx.Request("POST", "http://provider.invalid/v1/chat/completions")
            return httpx.Response(500, json={"error": "x"}, request=req)

    monkeypatch.setattr(minimax.httpx, "Client", Client)
    return asked


def _row_model(fm):
    assert len(fm.log_error.call_args_list) == 1, fm.log_error.call_args_list
    message = fm.log_error.call_args.kwargs["message"]
    return message.split("model: ")[1].split("\n")[0]


def _settings(name, fields):
    return {**BASE, "default_provider": name, "fallback_provider": "", **fields}


class TestRowNamesTheModelTheRequestNamed:
    @pytest.mark.parametrize("name, fields, model", FLAT)
    def test_failed_answer(self, fm, stubs, name, fields, model):
        from raven_ai_agent.api import llm_call

        with pytest.raises(llm_call.ProviderCallFailed):
            llm_call.call_llm(
                _settings(name, fields), [{"role": "user", "content": "hi"}]
            )
        assert stubs == [model]
        assert _row_model(fm) == model


class TestRowOfAProviderThatCannotBeBuilt:
    @pytest.mark.parametrize("name, fields, model", FLAT)
    def test_not_configured(self, fm, name, fields, model):
        from raven_ai_agent.api import llm_call

        def factory(n, s):
            raise ValueError("no key")

        with pytest.raises(llm_call.ProviderCallFailed):
            llm_call.call_llm(
                _settings(name, fields),
                [{"role": "user", "content": "hi"}],
                factory=factory,
            )
        assert _row_model(fm) == model
        assert "status: not configured" in fm.log_error.call_args.kwargs["message"]

    @pytest.mark.parametrize("name, fields, model", FLAT)
    def test_requested_model_is_what_the_provider_picks(
        self, fm, stubs, name, fields, model
    ):
        from raven_ai_agent.api import llm_call
        from raven_ai_agent.providers import get_provider

        settings = _settings(name, fields)
        assert llm_call.requested_model(settings, name) == model
        assert get_provider(name, settings).default_model == model

    def test_v2_not_configured_row_names_minimax_m3(self, fm, monkeypatch):
        from raven_ai_agent.api.agent_v2 import RaymondLucyAgentV2

        agent = RaymondLucyAgentV2.__new__(RaymondLucyAgentV2)
        agent.settings = {"default_provider": "minimax", "minimax_model": None}
        agent.error_ref = "ref-one"
        agent.provider = None
        agent._provider_build_failures = [("minimax", ValueError("no key"))]
        res = agent._provider_unavailable_response()
        assert _row_model(fm) == "MiniMax-M3"
        assert "`ref-one`" in res["response"]
