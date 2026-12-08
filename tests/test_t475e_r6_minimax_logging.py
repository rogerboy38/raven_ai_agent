"""TASKS-475e ruling 6 (VM3 m4): MiniMax logs sizes only.

``providers/minimax.py`` used to write the whole request payload (the
prompt) at debug level, and the whole response body at error level on a
non-200 answer (``response.text``; the stream path likewise), and put the
first 300 characters of the body into the error it raised. Now the log
lines carry the model, the message count, the character count, the HTTP
status and the body's byte count; the errors name the model and the
status. No prompt, message or response text reaches ``frappe.logger()``.

Every request goes to an in-process ``httpx.MockTransport``: no socket is
opened, no provider is reached.
"""

import json

import httpx
import pytest

PROMPT = "PROMPT-TEXT-MUST-NOT-BE-LOGGED-4242"
SYSTEM = "SYSTEM-TEXT-MUST-NOT-BE-LOGGED-4343"
ANSWER = "ANSWER-TEXT-MUST-NOT-BE-LOGGED-4444"
ECHO = f"error body that echoes the request: {PROMPT}"
KEY = "sk-cp-minimax-test-6161"


class _Log:
    """A frappe.logger() that records every call, at every level."""

    def __init__(self):
        self.lines = []

    def __getattr__(self, level):
        def write(*args, **kw):
            self.lines.append((level, " ".join(str(a) for a in args), repr(kw)))

        return write

    def text(self):
        return "\n".join(" ".join(x) for x in self.lines)


@pytest.fixture()
def mm(monkeypatch):
    import frappe

    from raven_ai_agent.providers import minimax

    log = _Log()
    state = {"status": 200, "body": None, "seen": []}

    def handler(request):
        state["seen"].append(request)
        if state["status"] != 200:
            return httpx.Response(state["status"], content=ECHO.encode())
        if state["body"] is not None:
            return httpx.Response(200, json=state["body"])
        if json.loads(request.content).get("stream"):
            chunk = {"choices": [{"delta": {"content": ANSWER}}]}
            sse = f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n"
            return httpx.Response(200, content=sse.encode())
        return httpx.Response(200, json={"choices": [{"message": {"content": ANSWER}}]})

    real_client = httpx.Client

    def client(*a, **kw):
        kw.pop("transport", None)
        return real_client(*a, transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(minimax.httpx, "Client", client)
    monkeypatch.setattr(frappe, "logger", lambda *a, **k: log, raising=False)
    provider = minimax.MiniMaxProvider(
        {"minimax_api_key": KEY, "minimax_model": "MiniMax-M3"}
    )
    return provider, log, state


MESSAGES = [
    {"role": "system", "content": SYSTEM},
    {"role": "user", "content": PROMPT},
]


def _no_text(text):
    for secret in (PROMPT, SYSTEM, ANSWER, KEY, "echoes the request"):
        assert secret not in text, secret


def test_a_call_logs_sizes_not_the_prompt(mm):
    provider, log, state = mm
    assert provider.chat(MESSAGES) == ANSWER
    assert len(state["seen"]) == 1  # the stub was reached, nothing else
    _no_text(log.text())
    [(level, line, _)] = log.lines
    assert level == "debug"
    assert "MiniMax-M3" in line and "2 messages" in line
    assert f"{len(SYSTEM) + len(PROMPT)} characters" in line


@pytest.mark.parametrize("status", [400, 401, 429, 500, 503])
def test_an_error_logs_status_and_size_not_the_body(mm, status):
    provider, log, state = mm
    state["status"] = status
    with pytest.raises(Exception) as err:
        provider.chat(MESSAGES)
    _no_text(log.text())
    _no_text(str(err.value))
    errors = [line for level, line, _ in log.lines if level == "error"]
    assert errors == [f"[MiniMax] Error {status} ({len(ECHO.encode())} bytes)"]


def test_a_404_names_the_model_not_the_body(mm):
    from raven_ai_agent.providers.base import ProviderHTTPError

    provider, log, state = mm
    state["status"] = 404
    with pytest.raises(ProviderHTTPError) as err:
        provider.chat(MESSAGES)
    assert str(err.value) == "MiniMax model 'MiniMax-M3' is not available (HTTP 404)"
    _no_text(log.text())


@pytest.mark.parametrize("status", [404, 500])
def test_the_stream_error_logs_status_and_size_only(mm, status):
    from raven_ai_agent.providers.base import ProviderHTTPError

    provider, log, state = mm
    state["status"] = status
    with pytest.raises(ProviderHTTPError) as err:
        list(provider.chat_stream(MESSAGES))
    _no_text(log.text())
    _no_text(str(err.value))
    errors = [line for level, line, _ in log.lines if level == "error"]
    assert errors == [f"[MiniMax] Stream error {status} ({len(ECHO.encode())} bytes)"]


def test_the_stream_logs_nothing_of_the_text(mm):
    provider, log, _ = mm
    assert "".join(provider.chat_stream(MESSAGES)) == ANSWER
    _no_text(log.text())


def test_an_error_object_in_a_200_answer_is_not_repeated(mm):
    provider, log, state = mm
    state["body"] = {"error": {"message": ECHO}}
    with pytest.raises(Exception) as err:
        provider.chat(MESSAGES)
    _no_text(str(err.value))
    _no_text(log.text())
