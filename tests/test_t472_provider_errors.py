"""TASKS-472 E.5: every provider error writes one Error Log row.

The row carries the provider, the model, the status and the ref the user is
shown; never the key and never the prompt text. The MiniMax provider is the
real class; httpx.Client is replaced by a stub that answers with a real
httpx.Response (or raises httpx.ReadTimeout), so nothing leaves the process.
"""

import types
from unittest.mock import MagicMock, patch

import httpx
import pytest

KEY = "sk-cp-KEY-MUST-NOT-LEAK-1111"
PROMPT = "PROMPT-TEXT-MUST-NOT-LEAK"


def _stub_client(behaviour, sent):
    class Client:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, headers=None, json=None):
            sent.append(json)
            req = httpx.Request("POST", "http://provider.invalid/v1/chat/completions")
            if behaviour == "timeout":
                raise httpx.ReadTimeout("timed out", request=req)
            if behaviour == "badjson":
                return httpx.Response(
                    200, content=b"<html>not json</html>", request=req
                )
            if behaviour == "nochoices":
                return httpx.Response(200, json={"id": "x"}, request=req)
            if behaviour == "ok":
                return httpx.Response(
                    200,
                    json={"choices": [{"message": {"content": "stub answer"}}]},
                    request=req,
                )
            return httpx.Response(
                behaviour, json={"error": f"echo {KEY} {PROMPT}"}, request=req
            )

    return Client


@pytest.fixture(autouse=True)
def _no_retry_wait(monkeypatch):
    """TASKS-490 A5: timeouts are retried; the backoff is not slept here."""
    from raven_ai_agent.api import retry

    monkeypatch.setattr(retry.time, "sleep", lambda s: None)


@pytest.fixture()
def fm():
    import frappe

    frappe.logger = MagicMock(return_value=MagicMock())
    frappe.conf = {}
    frappe.log_error = MagicMock(name="log_error")
    frappe.cache = MagicMock()
    return frappe


def _settings(**kw):
    s = {
        "default_provider": "minimax",
        "fallback_provider": "",
        "minimax_api_key": KEY,
        "minimax_cp_key": None,
        "minimax_model": None,
        "max_tokens": 2000,
    }
    s.update(kw)
    return s


def _rows(fm):
    return [c.kwargs for c in fm.log_error.call_args_list]


def _assert_clean(row):
    for leak in (KEY, PROMPT):
        assert leak not in row["message"] and leak not in row["title"]


CASES = [
    (404, "HTTP 404"),
    (500, "HTTP 500"),
    (429, "HTTP 429"),
    ("timeout", "timeout"),
    ("badjson", "parse error"),
    ("nochoices", "parse error"),
]


class TestCallLlm:
    @pytest.mark.parametrize("behaviour,status", CASES, ids=[str(c[0]) for c in CASES])
    def test_one_row_per_error(self, fm, monkeypatch, behaviour, status):
        from raven_ai_agent.api import llm_call
        from raven_ai_agent.providers import minimax

        sent = []
        monkeypatch.setattr(minimax.httpx, "Client", _stub_client(behaviour, sent))
        with pytest.raises(llm_call.ProviderCallFailed) as ei:
            llm_call.call_llm(_settings(), [{"role": "user", "content": PROMPT}])
        rows = _rows(fm)
        assert len(rows) == 1
        row = rows[0]
        assert row["title"] == "AI provider error (minimax)"
        assert "provider: minimax\n" in row["message"]
        assert "model: MiniMax-M3\n" in row["message"]
        assert f"status: {status}\n" in row["message"]
        assert f"ref: {ei.value.ref}\n" in row["message"]
        _assert_clean(row)
        # TASKS-490 A5: a timeout is retried (1 + provider_retries, default
        # 3), still one row; an HTTP answer or a parse error is asked once.
        assert len(sent) == (4 if behaviour == "timeout" else 1)
        assert sent[0]["model"] == "MiniMax-M3"

    def test_success_writes_no_row(self, fm, monkeypatch):
        from raven_ai_agent.api import llm_call
        from raven_ai_agent.providers import minimax

        monkeypatch.setattr(minimax.httpx, "Client", _stub_client("ok", []))
        assert llm_call.call_llm(_settings(), [{"role": "user", "content": "hi"}]) == (
            "stub answer",
            "minimax",
        )
        assert not fm.log_error.called

    def test_configured_model_is_the_one_logged(self, fm, monkeypatch):
        from raven_ai_agent.api import llm_call
        from raven_ai_agent.providers import minimax

        monkeypatch.setattr(minimax.httpx, "Client", _stub_client(404, []))
        with pytest.raises(llm_call.ProviderCallFailed):
            llm_call.call_llm(
                _settings(minimax_model="MiniMax-M3.1-Flash"),
                [{"role": "user", "content": "x"}],
            )
        assert "model: MiniMax-M3.1-Flash\n" in _rows(fm)[0]["message"]

    def test_a_provider_that_cannot_be_built_is_one_row(self, fm):
        from raven_ai_agent.api import llm_call

        with pytest.raises(llm_call.ProviderCallFailed) as ei:
            llm_call.call_llm(
                _settings(minimax_api_key=None), [{"role": "user", "content": "x"}]
            )
        rows = _rows(fm)
        assert len(rows) == 1 and "status: not configured\n" in rows[0]["message"]
        assert "not configured" in llm_call.provider_failed_reply(ei.value)

    def test_default_fails_fallback_answers(self, fm, monkeypatch):
        from raven_ai_agent.api import llm_call
        from raven_ai_agent.providers import minimax, openai_provider

        monkeypatch.setattr(minimax.httpx, "Client", _stub_client(500, []))
        answer = types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=types.SimpleNamespace(content="fb"))]
        )
        client = MagicMock()
        client.chat.completions.create.return_value = answer
        monkeypatch.setattr(openai_provider, "OpenAI", lambda **kw: client)
        out = llm_call.call_llm(
            _settings(
                fallback_provider="openai", openai_api_key="sk-fb", model="gpt-4o"
            ),
            [{"role": "user", "content": "x"}],
        )
        assert out == ("fb", "openai")
        assert client.chat.completions.create.call_args.kwargs["model"] == "gpt-4o"
        rows = _rows(fm)
        assert len(rows) == 1 and "status: HTTP 500\n" in rows[0]["message"]

    def test_both_fail_two_rows_one_ref(self, fm, monkeypatch):
        from raven_ai_agent.api import llm_call
        from raven_ai_agent.providers import minimax, openai_provider

        monkeypatch.setattr(minimax.httpx, "Client", _stub_client(404, []))

        class Timeout(Exception):
            pass

        Timeout.__name__ = "APITimeoutError"
        client = MagicMock()
        client.chat.completions.create.side_effect = Timeout("t")
        monkeypatch.setattr(openai_provider, "OpenAI", lambda **kw: client)
        with pytest.raises(llm_call.ProviderCallFailed) as ei:
            llm_call.call_llm(
                _settings(fallback_provider="openai", openai_api_key="sk-fb"),
                [{"role": "user", "content": "x"}],
            )
        rows = _rows(fm)
        assert [r["title"] for r in rows] == [
            "AI provider error (minimax)",
            "AI provider error (openai)",
        ]
        assert all(f"ref: {ei.value.ref}\n" in r["message"] for r in rows)
        assert "status: timeout\n" in rows[1]["message"]


class TestMentionPath:
    """RaymondLucyAgent.process_query: the user sees the ref of the row."""

    def _agent(self, settings):
        from raven_ai_agent.api.agent import RaymondLucyAgent

        with patch.object(RaymondLucyAgent, "_get_settings", lambda self: settings):
            a = RaymondLucyAgent("user-one")
        a.determine_autonomy = lambda q: 1
        a.execute_workflow_command = lambda *a, **k: None
        a.get_morning_briefing = lambda: ""
        a.get_erpnext_context = lambda q: ""
        a.search_memories = lambda q: []
        return a

    @pytest.mark.parametrize("behaviour,status", CASES, ids=[str(c[0]) for c in CASES])
    def test_reply_names_the_ref_and_hides_the_error(
        self, fm, monkeypatch, behaviour, status
    ):
        from raven_ai_agent.providers import minimax

        monkeypatch.setattr(minimax.httpx, "Client", _stub_client(behaviour, []))
        out = self._agent(_settings()).process_query(f"tell me about {PROMPT}")
        rows = _rows(fm)
        assert len(rows) == 1 and f"status: {status}\n" in rows[0]["message"]
        _assert_clean(rows[0])
        assert out["success"] is False and out["error_ref"] in out["response"]
        assert f"ref: {out['error_ref']}\n" in rows[0]["message"]
        assert (
            "could not process" in out["response"]
            and "no pudo procesar" in out["response"]
        )
        assert KEY not in out["response"] and "HTTP" not in out["response"]

    def test_answer_when_the_provider_answers(self, fm, monkeypatch):
        from raven_ai_agent.providers import minimax

        monkeypatch.setattr(minimax.httpx, "Client", _stub_client("ok", []))
        out = self._agent(_settings()).process_query("what is new")
        assert out["success"] is True and out["response"] == "stub answer"
        assert not fm.log_error.called


class TestLoggedProvider:
    def test_a_direct_call_on_the_agents_provider_is_logged(self, fm, monkeypatch):
        """The patterns layer and the semantic stage call provider.chat()
        themselves; the wrapped provider logs those failures too."""
        from raven_ai_agent.api.llm_call import LoggedProvider
        from raven_ai_agent.providers import minimax

        monkeypatch.setattr(minimax.httpx, "Client", _stub_client(500, []))
        p = LoggedProvider(minimax.MiniMaxProvider(_settings()), "minimax")
        with pytest.raises(httpx.HTTPStatusError):
            p.chat(messages=[{"role": "user", "content": PROMPT}])
        rows = _rows(fm)
        assert len(rows) == 1 and "status: HTTP 500\n" in rows[0]["message"]
        _assert_clean(rows[0])

    @pytest.mark.parametrize(
        "exc,status",
        [
            (
                type("APIStatusError", (Exception,), {"status_code": 401})("x"),
                "HTTP 401",
            ),
            (TimeoutError("x"), "timeout"),
            (KeyError("choices"), "parse error"),
            (RuntimeError("x"), "error"),
        ],
    )
    def test_classify(self, exc, status):
        from raven_ai_agent.api.llm_call import classify

        assert classify(exc) == status
