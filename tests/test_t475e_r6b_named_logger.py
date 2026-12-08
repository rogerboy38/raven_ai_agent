"""TASKS-475e ruling 6, site-run follow-up: no request form in the MiniMax
and provider-failure log records.

``frappe.logger()`` with no module forces ``with_more_info=True``
(``frappe/utils/logger.py`` ``get_logger``: ``if not module: module =
"frappe"; with_more_info = True``), and its ``SiteContextFilter`` appends
"Site: ... Form Dict: {...}" (the user's message) to every record. So the
size-only MiniMax lines still carried the prompt into ``frappe.log``, and so
did ``api/agent_v2.py``'s "[AI Agent V2] provider failure ref=..." line.

Now ``providers/minimax.py`` (every call), ``api/agent_v2.py``'s provider
lines and ``api/llm_call.py``'s row-write fallback line log through
``api.app_log.app_logger()``: ``frappe.logger("raven_ai_agent",
with_more_info=False)`` with any ``SiteContextFilter`` taken off.

The fake ``frappe.logger`` below behaves as Frappe's: the unnamed logger
(and any logger asked ``with_more_info=True``) appends the request's form
dict, which holds the prompt marker, to every record. A MiniMax failure and
success, through Pipeline V2's agent, must leave no prompt or response
marker in any record. MiniMax answers from an in-process transport; no
socket is opened.
"""

import logging

import httpx
import pytest
import test_t473_small_fixes as small_fixes
from test_t473_small_fixes import _v2_ready

fm = small_fixes.fm  # the fixture (settings, rows, switch on)

PROMPT_MARK = "PROMPT-MARK-NAMED-LOGGER-5252"
ANSWER_MARK = "ANSWER-MARK-NAMED-LOGGER-5353"
QUERY = f"what is the weather of the plant today {PROMPT_MARK}"
FORM = {"cmd": "raven.api.raven_message.send_message", "text": f"@ai {QUERY}"}


class _Logger:
    def __init__(self, records, name, more):
        self.records, self.name, self.more = records, name, more
        self.handlers, self.filters = [], []

    def _write(self, level, msg, *a, **kw):
        text = str(msg)
        if self.more:  # what SiteContextFilter does
            text += f"\nSite: site.invalid\nForm Dict: {FORM}"
        self.records.append((self.name, level, text))

    def __getattr__(self, level):
        if level in ("debug", "info", "warning", "error", "exception", "critical"):
            return lambda msg, *a, **kw: self._write(level, msg)
        raise AttributeError(level)


@pytest.fixture()
def logs(fm, monkeypatch):  # noqa: F811
    records, asked = [], []

    def logger(module=None, with_more_info=False, *a, **kw):
        asked.append((module, with_more_info))
        return _Logger(records, module, with_more_info or module is None)

    monkeypatch.setattr(fm, "logger", logger, raising=False)
    return records, asked


@pytest.fixture()
def provider(monkeypatch):
    from raven_ai_agent.providers import minimax

    state = {"status": 200, "seen": 0}

    def handler(request):
        state["seen"] += 1
        if state["status"] != 200:
            return httpx.Response(
                state["status"], content=f"echo: {request.content!r}".encode()
            )
        return httpx.Response(
            200, json={"choices": [{"message": {"content": ANSWER_MARK}}]}
        )

    real = httpx.Client

    def client(*a, **kw):
        kw.pop("transport", None)
        return real(*a, transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(minimax.httpx, "Client", client)
    return state


def _route():
    from unittest.mock import patch

    from raven_ai_agent.api import dispatcher

    with (
        patch(
            "raven_ai_agent.api.multi_agent_router.handle_multi_agent_command",
            return_value=None,
        ),
        patch(
            "raven_ai_agent.api.multi_agent_router.semantic_route", lambda q, p: None
        ),
    ):
        return dispatcher.route(QUERY, "user-one")


# The lines on the MiniMax call and provider-failure path (this ruling).
# The rest of the app still logs through the unnamed logger (not converted:
# listed in the reply), so only these records are held to the rule.
PATH = (
    "[MiniMax]",
    "[AI Agent V2] provider",
    "[AI Agent V2] Using provider",
    "[AI Agent V2] Primary provider",
    "[AI Agent V2] No LLM provider",
    "[AI Agent] AI provider error",
)


def _clean(records):
    on_path = [r for r in records if r[2].startswith(PATH)]
    for name, level, text in on_path:
        assert PROMPT_MARK not in text, (name, level, text)
        assert ANSWER_MARK not in text, (name, level, text)
        assert "Form Dict" not in text, (name, level, text)
        assert name == "raven_ai_agent", (name, level, text)
    return on_path


@pytest.mark.parametrize("status", [500, 404, 429])
def test_a_minimax_failure_leaves_no_prompt_in_any_record(fm, logs, provider, status):  # noqa: F811
    records, asked = logs
    provider["status"] = status
    _v2_ready(fm)
    res = _route()
    assert res["success"] is False and provider["seen"] >= 1
    _clean(records)
    texts = [t for _, _, t in records]
    assert any(t.startswith(f"[MiniMax] Error {status} (") for t in texts)
    assert any(t.startswith("[AI Agent V2] provider failure ref=") for t in texts)
    # both lines came through the named logger, asked without more info
    for name, _, text in records:
        if text.startswith(("[MiniMax]", "[AI Agent V2] provider failure")):
            assert name == "raven_ai_agent"
    assert ("raven_ai_agent", False) in asked


def test_a_minimax_success_leaves_no_prompt_or_answer_in_any_record(fm, logs, provider):  # noqa: F811
    records, _ = logs
    _v2_ready(fm)
    fm.log_level = logging.DEBUG
    res = _route()
    assert res["success"] is True and ANSWER_MARK in res["response"]
    assert any(t.startswith("[MiniMax] request") for _, _, t in _clean(records))


def test_the_minimax_provider_never_asks_the_unnamed_logger(logs, provider):
    from raven_ai_agent.providers.base import ProviderHTTPError
    from raven_ai_agent.providers.minimax import MiniMaxProvider

    records, asked = logs
    p = MiniMaxProvider({"minimax_api_key": "sk-cp-test-5454", "minimax_model": "gone"})
    msgs = [{"role": "user", "content": QUERY}]
    assert p.chat(msgs) == ANSWER_MARK
    provider["status"] = 500
    with pytest.raises(Exception):
        p.chat(msgs)
    with pytest.raises(ProviderHTTPError):
        list(p.chat_stream(msgs))
    assert asked and all(a == ("raven_ai_agent", False) for a in asked)
    _clean(records)


def test_llm_call_fallback_line_uses_the_named_logger(fm, logs, monkeypatch):  # noqa: F811
    from raven_ai_agent.api import error_rows, llm_call

    records, asked = logs

    def broken(**kw):
        raise RuntimeError("row cannot be written")

    monkeypatch.setattr(error_rows, "log_error", broken)
    llm_call.log_provider_error("minimax", "MiniMax-M3", RuntimeError("x"), "ref-1")
    assert asked == [("raven_ai_agent", False)]
    assert records and records[0][2].startswith("[AI Agent] ")


def test_app_logger_takes_a_site_context_filter_off(monkeypatch):
    import frappe

    from raven_ai_agent.api import app_log

    class SiteContextFilter(logging.Filter):
        pass

    log = logging.getLogger("raven_ai_agent-test-site")
    handler = logging.NullHandler()
    handler.addFilter(SiteContextFilter())
    log.addHandler(handler)
    log.addFilter(SiteContextFilter())
    asked = []

    def logger(module=None, with_more_info=False, **kw):
        asked.append((module, with_more_info))
        return log

    monkeypatch.setattr(frappe, "logger", logger, raising=False)
    try:
        assert app_log.app_logger() is log
        assert asked == [("raven_ai_agent", False)]
        assert handler.filters == [] and log.filters == []
    finally:
        log.removeHandler(handler)
