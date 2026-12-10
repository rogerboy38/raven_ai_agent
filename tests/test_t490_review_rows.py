"""TASKS-490 review 7: the attempt counts are right.

- The relay's row for an HTTP error answer (or an answer that is not JSON)
  carries the attempts made to get that answer, not 1.
- The failure sentence counts the DEFAULT provider's attempts in the call
  that failed (Node B's choice: the default only, not per provider and
  not the sum). It shows the count only when that is more than one. The
  fallback's attempts are not added. Neither are the attempts of earlier
  calls of the same episode that answered (V2's stages: the sentence no
  longer falls back to the episode's count).

DB-free; no network: requests.post and the providers are stubs.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests
from test_t473b_relay_row import _answer, _rows, fm, relay  # noqa: F401


# ------------------------------------------------------------------ relay --
@pytest.mark.parametrize("status,body", [(500, {"error": "x"}), (200, None)])
def test_the_relay_row_carries_the_attempts_behind_the_answer(
    fm,  # noqa: F811
    relay,  # noqa: F811
    monkeypatch,
    status,
    body,  # noqa: F811
):
    from raven_ai_agent.api import retry

    monkeypatch.setattr(retry.time, "sleep", lambda s: None)
    monkeypatch.setattr(retry, "site_retries", lambda: 3)
    mod, post = relay
    post.side_effect = [
        requests.Timeout("t"),
        requests.Timeout("t"),
        _answer(status, body),
    ]
    mod.handler()
    rows = _rows(fm)
    assert len(rows) == 1
    assert "attempts: 3\n" in rows[0]["message"], rows[0]["message"]


def test_a_first_time_http_error_row_says_one(fm, relay):  # noqa: F811
    mod, post = relay
    post.return_value = _answer(502, None)
    mod.handler()
    assert "attempts: 1\n" in _rows(fm)[0]["message"]


# --------------------------------------------------------------- call_llm --
class _Failing(Exception):
    pass


def _failing(attempts):
    exc = _Failing("x")
    exc._raven_attempts = attempts
    return exc


@pytest.fixture()
def llm(monkeypatch):
    import frappe

    from raven_ai_agent.api import ai_settings, llm_call

    monkeypatch.setattr(frappe, "log_error", MagicMock(), raising=False)
    monkeypatch.setattr(
        ai_settings, "providers_in_use", lambda s: ["openai", "deepseek"][: s["n"]]
    )
    return llm_call


def _call(llm, raises, n=2, factory=None):
    def invoke(provider, name, *a):
        raise raises[name]

    factory = factory or (lambda name, s: SimpleNamespace(default_model="m"))
    with pytest.raises(llm.ProviderCallFailed) as ei:
        llm.call_llm(
            {"n": n}, [{"role": "user", "content": "q"}], invoke=invoke, factory=factory
        )
    return ei.value


def test_the_default_only_is_counted(llm):
    exc = _call(llm, {"openai": _failing(3), "deepseek": _failing(4)})
    assert exc.attempts == 3
    reply = llm.provider_failed_reply(exc)
    assert "(3 attempts)" in reply and "(3 intentos)" in reply


def test_one_attempt_each_shows_no_count(llm):
    # 1 + 1 used to read "(2 attempts)": no provider was retried
    exc = _call(llm, {"openai": _failing(1), "deepseek": _failing(1)})
    assert "attempts)" not in llm.provider_failed_reply(exc)


def test_a_retried_fallback_alone_shows_no_count(llm):
    exc = _call(llm, {"openai": _failing(1), "deepseek": _failing(4)})
    assert exc.attempts == 1
    assert "attempts)" not in llm.provider_failed_reply(exc)


def test_earlier_answered_calls_of_the_episode_are_not_counted(llm):
    from raven_ai_agent.api import retry

    with retry.episode(budget=90) as ep:
        ep.attempts = 5  # earlier stages, retried and answered
        exc = llm.ProviderCallFailed("REF-1", ["error"])
        assert "attempts)" not in llm.provider_failed_reply(exc)


# ----------------------------------------------------------- V2 / fallback --
def test_the_fallback_provider_keeps_the_defaults_attempts(llm):
    class Inner:
        default_model = "m"

        def chat(self, **kw):
            raise _failing(3)

    p = llm.FallbackProvider(Inner(), "openai", "REF-2", [], exhausted=[])
    with pytest.raises(_Failing):
        p.chat([{"role": "user", "content": "q"}])
    assert p.default_attempts == 3


def _v2_reply(provider):
    from raven_ai_agent.api import agent_v2

    agent = agent_v2.RaymondLucyAgentV2.__new__(agent_v2.RaymondLucyAgentV2)
    agent.error_ref = "REF-3"
    agent.provider_failures = ["error"]
    agent.provider = provider
    return agent.provider_failure_response()["response"]


def test_v2_counts_the_failed_calls_default_only(llm):
    from raven_ai_agent.api import retry

    with retry.episode(budget=90) as ep:
        ep.attempts = 6  # earlier stages that answered
        reply = _v2_reply(SimpleNamespace(default_attempts=1, name="openai"))
        assert "attempts)" not in reply
        reply = _v2_reply(SimpleNamespace(default_attempts=3, name="openai"))
        assert "(3 attempts)" in reply and "(3 intentos)" in reply
        assert "attempts)" not in _v2_reply(MagicMock())  # not counted
