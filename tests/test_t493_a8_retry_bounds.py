"""TASKS-493 A8 (VM3 minors 1 and 4): retry bounds.

- the relay's ``requests`` path retries no TLS failure and no failure after
  the connection opened (``openai_webhook.relay_retryable``); connect
  failures and timeouts are still retried;
- a fallback provider is asked only with ``MIN_ATTEMPT_BUDGET`` left in the
  episode (FallbackProvider and call_llm), and its refusal is one row;
- no attempt starts in an episode whose deadline has passed;
- the worst case of one web request (refused / connect timeout / read
  timeout; lookups 0 s and 10 s) ends by REQUEST_BUDGET + LOOKUP_ALLOWANCE +
  CONNECT_TIMEOUT, under the web limit;
- consolidation of all users in one web call stops when the budget is
  spent, with one row;
- the CRM planner holds no LLM client of its own (LangChain removed).

Fake clock, fake frappe, every request a stub. No socket, no provider.
"""

import ast
import os
import ssl
import types
from unittest.mock import MagicMock

import httpx
import pytest
import requests
import urllib3

PKG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "raven_ai_agent")


def _requests_tls():
    """requests' shape of a TLS failure (handshake or after open alike)."""
    inner = urllib3.exceptions.SSLError(ssl.SSLError(1, "x"))
    return requests.exceptions.SSLError(urllib3.exceptions.MaxRetryError(None, "/", reason=inner))


def _requests_reset():
    proto = urllib3.exceptions.ProtocolError("aborted", ConnectionResetError(104, "x"))
    return requests.exceptions.ConnectionError(proto)


def _requests_new_connection():
    inner = urllib3.exceptions.NewConnectionError(None, "x")
    return requests.exceptions.ConnectionError(urllib3.exceptions.MaxRetryError(None, "/", reason=inner))


NOT_RETRIED = {
    "tls": _requests_tls,
    "ssl-eof": lambda: requests.exceptions.SSLError(ssl.SSLEOFError(8, "x")),
    "reset": _requests_reset,
    "chunked": lambda: requests.exceptions.ChunkedEncodingError(
        urllib3.exceptions.ProtocolError("x", ConnectionResetError(104, "x"))
    ),
    "http-answer": lambda: requests.exceptions.HTTPError(response=types.SimpleNamespace(status_code=502)),
}
RETRIED = {
    "connect-timeout": lambda: requests.exceptions.ConnectTimeout("x"),
    "read-timeout": lambda: requests.exceptions.ReadTimeout("x"),
    "new-connection": _requests_new_connection,
}


@pytest.mark.parametrize("name", sorted(NOT_RETRIED))
def test_relay_does_not_retry(name):
    from raven_ai_agent.api import openai_webhook

    assert openai_webhook.relay_retryable(NOT_RETRIED[name]()) is False


@pytest.mark.parametrize("name", sorted(RETRIED))
def test_relay_retries(name):
    from raven_ai_agent.api import openai_webhook

    assert openai_webhook.relay_retryable(RETRIED[name]()) is True


def _tls_under_a_connect_timeout():
    """requests' ConnectTimeout over urllib3's MaxRetryError whose reason is
    urllib3's SSLError (a TLS handshake that ran out of time): the top is a
    timeout, the TLS failure is two links down."""
    inner = urllib3.exceptions.SSLError(ssl.SSLError(1, "x"))
    return requests.exceptions.ConnectTimeout(urllib3.exceptions.MaxRetryError(None, "/", reason=inner))


def _tls_as_cause_of_a_connect_error():
    """httpx's shape of a TLS failure: ConnectError raised from ssl.SSLError."""
    try:
        try:
            raise ssl.SSLError(1, "x")
        except ssl.SSLError as tls:
            raise httpx.ConnectError("x") from tls
    except httpx.ConnectError as exc:
        return exc


@pytest.mark.parametrize("make", [_tls_under_a_connect_timeout, _tls_as_cause_of_a_connect_error])
def test_relay_walks_the_chain_for_tls(make):
    """TASKS-493 R7 (I5): an SSLError below the top is still TLS."""
    from raven_ai_agent.api import openai_webhook, retry

    exc = make()
    assert "SSLError" not in {c.__name__ for c in type(exc).__mro__}
    assert retry.is_retryable(exc) is True  # the shared rule would retry it
    assert openai_webhook.relay_retryable(exc) is False


def test_the_shared_rule_alone_retries_requests_tls():
    """Why the relay narrows it: is_retryable takes requests' SSLError as an
    open failure (it cannot tell a handshake from a failure after open)."""
    from raven_ai_agent.api import retry

    assert retry.is_retryable(_requests_tls()) is True


@pytest.mark.parametrize("make,calls", [(_requests_tls, 1), (_requests_reset, 1), (RETRIED["connect-timeout"], 4)])
def test_the_relay_handler_attempts(fm_relay, make, calls):
    mod, post = fm_relay
    post.side_effect = lambda *a, **k: (_ for _ in ()).throw(make())
    out = mod.handler()
    assert out["status"] == "failed"
    assert post.call_count == calls


@pytest.fixture()
def fm_relay(monkeypatch):
    import json

    import frappe
    import t490_std_webhook as std

    from raven_ai_agent.api import openai_webhook, retry

    payload = json.dumps({"prompt": "p"}).encode()
    request = MagicMock(name="request")
    request.get_data.return_value = payload
    key_doc = MagicMock(name="third_party_api")
    key_doc.get_password.return_value = "k"
    monkeypatch.setattr(frappe, "logger", MagicMock(return_value=MagicMock()), raising=False)
    monkeypatch.setattr(frappe, "log_error", MagicMock(name="log_error"), raising=False)
    monkeypatch.setattr(frappe.db, "get_single_value", MagicMock(return_value=1))
    monkeypatch.setattr(frappe.local, "response", {}, raising=False)
    monkeypatch.setattr(frappe.local, "message_log", [], raising=False)
    monkeypatch.setattr(frappe, "request", request, raising=False)
    monkeypatch.setattr(
        frappe, "get_conf", MagicMock(return_value=MagicMock(webhook_secret=std.WHSEC)), raising=False
    )
    monkeypatch.setattr(frappe, "get_request_header", std.header_mock(payload), raising=False)
    monkeypatch.setattr(frappe, "cache", std.FakeCache(), raising=False)
    monkeypatch.setattr(frappe, "parse_json", json.loads, raising=False)
    monkeypatch.setattr(frappe, "get_doc", MagicMock(return_value=key_doc), raising=False)
    monkeypatch.setattr(retry.time, "sleep", lambda s: None)
    monkeypatch.setattr(retry, "site_retries", lambda: 3)
    post = MagicMock(name="requests.post")
    monkeypatch.setattr(openai_webhook.requests, "post", post)
    return openai_webhook, post


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def _connect_error():
    return httpx.ConnectError("x")


class TestSpentEpisode:
    def test_no_attempt_starts_after_the_deadline(self):
        from raven_ai_agent.api import retry

        c = Clock()
        seen = []

        def first(attempt):
            c.t += 95.0
            raise httpx.ReadTimeout("x")

        with retry.episode(budget=90, clock=c, sleep=c.sleep):
            with pytest.raises(httpx.ReadTimeout):
                retry.call(first, retries=3)
            with pytest.raises(retry.BudgetSpent):
                retry.call(lambda a: seen.append(a), retries=3)
        assert seen == []

    def test_a_first_call_always_has_its_attempt(self):
        from raven_ai_agent.api import retry

        c = Clock()
        with retry.episode(budget=0.05, clock=c, sleep=c.sleep):
            c.t = 1.0
            assert retry.call(lambda a: "ok", retries=0) == "ok"

    def test_a_later_call_before_the_deadline_still_runs(self):
        from raven_ai_agent.api import retry

        c = Clock()
        with retry.episode(budget=90, clock=c, sleep=c.sleep):
            assert retry.call(lambda a: "one", retries=0) == "one"
            c.t = 89.0
            assert retry.call(lambda a: "two", retries=0) == "two"

    def test_room(self):
        from raven_ai_agent.api import retry

        assert retry.has_room() is True  # no episode open
        c = Clock()
        with retry.episode(budget=90, clock=c, sleep=c.sleep):
            c.t = 90 - retry.MIN_ATTEMPT_BUDGET
            assert retry.has_room() is True
            retry.require_room()
            c.t += 0.5
            assert retry.has_room() is False
            with pytest.raises(retry.BudgetSpent):
                retry.require_room()


@pytest.fixture()
def fl(monkeypatch):
    import frappe

    monkeypatch.setattr(frappe, "log_error", MagicMock(name="log_error"), raising=False)
    return frappe


class _Failing:
    """A provider whose every request takes ``cost`` seconds and fails to connect."""

    default_model = "m"

    def __init__(self, clock, cost):
        self.clock, self.cost, self.calls = clock, cost, 0

    def chat(self, **kw):
        from raven_ai_agent.api import retry

        def attempt(a):
            self.calls += 1
            self.clock.t += self.cost
            raise _connect_error()

        return retry.call(attempt, retries=0)


class _Answering:
    default_model = "f"

    def __init__(self):
        self.calls = 0

    def chat(self, **kw):
        self.calls += 1
        return "fallback answer"


@pytest.mark.parametrize("cost,asked", [(80.0, False), (70.0, True)])
def test_fallback_provider_needs_the_floor(fl, cost, asked):
    from raven_ai_agent.api import llm_call, retry

    c = Clock()
    default, fb = _Failing(c, cost), _Answering()
    p = llm_call.FallbackProvider(default, "openai", "ref-a8", fallback_name="claude", factory=lambda n, s: fb)
    with retry.episode(budget=90, clock=c, sleep=c.sleep):
        if asked:
            assert p.chat([]) == "fallback answer"
        else:
            with pytest.raises(retry.BudgetSpent):
                p.chat([])
    assert fb.calls == (1 if asked else 0)
    # one row for the default; and one for the fallback not asked
    assert fl.log_error.call_count == (1 if asked else 2)


@pytest.mark.parametrize("cost,asked", [(80.0, False), (70.0, True)])
def test_call_llm_fallback_needs_the_floor(fl, monkeypatch, cost, asked):
    from raven_ai_agent.api import ai_settings, llm_call, retry

    c = Clock()
    default, fb = _Failing(c, cost), _Answering()
    monkeypatch.setattr(ai_settings, "providers_in_use", lambda s: ["openai", "claude"])
    factory = lambda name, s: default if name == "openai" else fb  # noqa: E731
    with retry.episode(budget=90, clock=c, sleep=c.sleep):
        if asked:
            assert llm_call.call_llm({}, [], factory=factory) == ("fallback answer", "claude")
        else:
            with pytest.raises(llm_call.ProviderCallFailed):
                llm_call.call_llm({}, [], factory=factory)
    assert fb.calls == (1 if asked else 0)


def _one_web_request(outcome, lookup, retries, calls=4):
    """Default, fallback, then further provider calls, in one web episode;
    every attempt costs ``lookup`` then fails the ``outcome`` way. A read
    timeout comes after a connect that took its whole connect timeout
    (TASKS-493 R7: the connect phase is part of a read-timeout attempt)."""
    from raven_ai_agent.api import retry

    c = Clock()
    starts = []

    def fn(attempt):
        starts.append(c.t)
        c.t += lookup
        if outcome == "refused":
            raise ConnectionRefusedError(111, "x")
        if outcome == "connect timeout":
            c.t += attempt.connect
            raise httpx.ConnectTimeout("x")
        c.t += attempt.connect
        c.t += min(600.0, attempt.read)
        raise httpx.ReadTimeout("x")

    with retry.episode(budget=retry.REQUEST_BUDGET, clock=c, sleep=c.sleep):
        for i in range(calls):
            try:
                if i == 1:
                    retry.require_room()
                retry.call(fn, retries=retries)
            except Exception:
                pass
    return c.t, starts


@pytest.mark.parametrize("outcome", ["refused", "connect timeout", "read timeout"])
@pytest.mark.parametrize("lookup", [0.0, 10.0])
@pytest.mark.parametrize("retries", [3, 5])
def test_worst_case_of_one_web_request(outcome, lookup, retries):
    from raven_ai_agent.api import retry

    end, starts = _one_web_request(outcome, lookup, retries)
    assert all(s < retry.REQUEST_BUDGET for s in starts)
    bound = retry.REQUEST_BUDGET + retry.LOOKUP_ALLOWANCE + retry.CONNECT_TIMEOUT
    assert end <= bound < retry.WEB_LIMIT


def test_the_bound_is_under_the_web_limit_with_a_margin():
    from raven_ai_agent.api import retry

    assert retry.WEB_LIMIT - (retry.REQUEST_BUDGET + retry.LOOKUP_ALLOWANCE + retry.CONNECT_TIMEOUT) >= 15


@pytest.fixture()
def cons(monkeypatch, fl):
    from raven_ai_agent.api import ai_settings, consolidation_agent, llm_call

    memories = [
        {"name": f"M{u}{i}", "user": f"user-{u}", "content": "c", "importance_score": 0.5}
        for u in (1, 2, 3)
        for i in range(3)
    ]
    monkeypatch.setattr(fl, "get_list", MagicMock(return_value=memories), raising=False)
    monkeypatch.setattr(ai_settings, "new_ref", lambda: "ref-cons")
    agent = consolidation_agent.ConsolidationAgent()
    monkeypatch.setattr(agent, "_load", lambda: None)
    agent.settings = {"x": 1}
    return agent, llm_call


def test_consolidation_stops_when_the_budget_is_spent(cons, fl, monkeypatch):
    from raven_ai_agent.api import retry

    agent, llm_call = cons
    c = Clock()
    asked = []

    def call_llm(settings, messages, **kw):
        asked.append(1)
        c.t += 50.0
        raise llm_call.ProviderCallFailed("r", ["timeout"])

    monkeypatch.setattr(llm_call, "call_llm", call_llm)
    with retry.episode(budget=90, clock=c, sleep=c.sleep):
        out = agent.run_consolidation()
    assert out["status"] == "budget_spent"
    assert (out["users_processed"], out["users_not_reached"]) == (2, 1)
    assert len(asked) == 2
    [row] = [k.kwargs for k in fl.log_error.call_args_list]
    assert row["title"] == "Consolidation stopped: budget spent (ref ref-cons)"
    assert "users not reached: 1" in row["message"]
    for user in ("user-1", "user-2", "user-3"):
        assert user not in row["title"] + row["message"]


def test_consolidation_keeps_the_15_s_floor(cons, fl, monkeypatch):
    """TASKS-493 R7 (I4): with 10 s left, under MIN_ATTEMPT_BUDGET but above
    zero, the next user is not started."""
    from raven_ai_agent.api import retry

    agent, llm_call = cons
    c = Clock()
    asked = []

    def call_llm(settings, messages, **kw):
        asked.append(1)
        c.t += 40.0
        raise llm_call.ProviderCallFailed("r", ["timeout"])

    monkeypatch.setattr(llm_call, "call_llm", call_llm)
    with retry.episode(budget=90, clock=c, sleep=c.sleep):
        out = agent.run_consolidation()
    assert 0 < 90 - c.t < retry.MIN_ATTEMPT_BUDGET
    assert out["status"] == "budget_spent"
    assert (out["users_processed"], out["users_not_reached"]) == (2, 1)
    assert len(asked) == 2


def test_consolidation_without_an_episode_runs_every_user(cons, fl, monkeypatch):
    agent, llm_call = cons
    asked = []
    monkeypatch.setattr(
        llm_call, "call_llm", lambda *a, **k: asked.append(1) or (_ for _ in ()).throw(llm_call.ProviderCallFailed("r", []))
    )
    out = agent.run_consolidation()
    assert out["status"] == "completed" and len(asked) == 3
    assert fl.log_error.call_count == 0


def test_no_langchain_client_in_the_package():
    found = []
    for root, _dirs, files in os.walk(PKG):
        for f in files:
            if not f.endswith(".py"):
                continue
            path = os.path.join(root, f)
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
            for node in ast.walk(ast.parse(src)):
                if isinstance(node, ast.Import):
                    found += [path for a in node.names if a.name.startswith("langchain")]
                elif isinstance(node, ast.ImportFrom) and (node.module or "").startswith("langchain"):
                    found.append(path)
    assert found == []
    with open(os.path.join(PKG, "patterns", "crm", "planner.py"), encoding="utf-8") as fh:
        assert "ChatOpenAI(" not in fh.read()
