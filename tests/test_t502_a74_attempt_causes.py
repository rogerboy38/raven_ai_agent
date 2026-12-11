"""TASKS-502 A7.4: a rescued retry leaves its cause.

- ``retry.call`` notes each attempt and, for each failed one, its number in
  the episode and the fixed cause word, in the open route trace.
- The V2 audit row (``pipeline_v2.process_command``) ends with those lines:
  ``attempt <n>: <cause>``, then ``provider: <name>`` and ``calls: <n>``;
  plus the trace of skills offered that declined (A7.1).
- The @iot audit row gets the attempt lines and ``calls: <n>``.
- No question, answer or exception text in any of it.

DB-free; providers are stubs; the socket is never opened.
"""

import json
import socket
from unittest.mock import MagicMock, patch

import pytest
from test_t493_a3_v2_no_text import MARK, _audits, fm  # noqa: F401


def _fast_episode(**kw):
    from raven_ai_agent.api import retry

    return retry.episode(budget=60, clock=lambda: 0.0, sleep=lambda s: None, **kw)


def test_a_rescued_retry_leaves_its_cause():
    from raven_ai_agent.api import retry, route_trace

    seen = []

    def fn(attempt):
        seen.append(attempt.number)
        if attempt.number == 1:
            raise ConnectionRefusedError("SECRET-TEXT")
        return "ok"

    with route_trace.trace() as t, _fast_episode():
        assert retry.call(fn, settings={retry.SETTINGS_FIELD: 3}) == "ok"
    assert seen == [1, 2]
    assert route_trace.lines(t) == ["attempt 1: refused", "provider: -", "calls: 2"]


def test_the_attempt_number_counts_in_the_episode():
    from raven_ai_agent.api import retry, route_trace

    def bad(attempt):
        raise socket.gaierror(socket.EAI_NONAME, "SECRET-HOST")

    with route_trace.trace() as t, _fast_episode():
        with pytest.raises(TimeoutError):
            retry.call(
                lambda a: (_ for _ in ()).throw(TimeoutError("x")),
                settings={retry.SETTINGS_FIELD: 0},
            )
        with pytest.raises(socket.gaierror):
            retry.call(bad, settings={retry.SETTINGS_FIELD: 0})
    assert t.failed == [(1, "timeout"), (2, "dns")]
    assert t.calls == 2


def test_outside_a_trace_nothing_is_kept():
    from raven_ai_agent.api import retry, route_trace

    with _fast_episode():
        assert retry.call(lambda a: "ok", settings={retry.SETTINGS_FIELD: 0}) == "ok"
    assert route_trace.current() is None and route_trace.lines() == []


@pytest.mark.parametrize(
    "value,kept",
    [
        ("minimax", "minimax"),
        ("OpenAI", "openai"),
        ("a b", ""),
        ("x" * 65, ""),
        (None, ""),
        ("é", ""),
    ],
)
def test_only_words_set_in_code_are_kept(value, kept):
    from raven_ai_agent.api import route_trace

    with route_trace.trace() as t:
        route_trace.note_answered(value)
        route_trace.note_declined(value)
        route_trace.note_failed_attempt(1, value)
    assert (t.provider or "") == kept
    assert t.declined == ([kept] if kept else [])
    assert t.failed == [(1, kept or "other")]


def test_a_nested_trace_joins_the_open_one():
    from raven_ai_agent.api import route_trace

    with route_trace.trace() as outer:
        with route_trace.trace() as inner:
            route_trace.note_attempt()
        assert inner is outer and outer.calls == 1


def test_the_lines_are_capped():
    from raven_ai_agent.api import route_trace

    with route_trace.trace() as t:
        for n in range(100):
            route_trace.note_failed_attempt(n, "timeout")
    assert len(route_trace.lines(t)) == route_trace.MAX_LINES


# ------------------------------------------------------------- V2 row --
def _route_through_a_provider(fail_first=True, decline=None):
    """A dispatcher.route stand-in that asks a stub provider through
    llm_call.LoggedProvider (and so retry.call)."""
    from raven_ai_agent.api import llm_call, retry, route_trace

    class Stub:
        calls = 0

        def chat(self, messages, **kw):
            def once(attempt):
                Stub.calls += 1
                if fail_first and attempt.number == 1:
                    raise TimeoutError("SECRET-TEXT")
                return "ANSWER-TEXT"

            return retry.call(once, settings={retry.SETTINGS_FIELD: 3})

    def route(query, user):
        if decline:
            route_trace.note_declined(decline)
        provider = llm_call.LoggedProvider(Stub(), "minimax", ref="req493")
        return {
            "success": True,
            "response": provider.chat([{"role": "user", "content": query}]),
            "stage": "llm",
        }

    return route


def _run(fm, route):  # noqa: F811
    from raven_ai_agent.api import pipeline_v2, retry

    args = dict(
        request_id="req493",
        message_name="MSG-1",
        channel_id="ch-1",
        user="agent-user-493",
    )
    with (
        patch("raven_ai_agent.api.dispatcher.route", route),
        patch.object(retry, "JOB_BUDGET", 60),
    ):
        pipeline_v2.process_command(**args)


def test_the_v2_row_has_the_cause_the_provider_and_the_calls(fm, monkeypatch):  # noqa: F811
    from raven_ai_agent.api import retry

    monkeypatch.setattr(retry, "BACKOFF", (0, 0, 0))
    _run(fm, _route_through_a_provider(decline="iot_motion"))
    [row] = _audits(fm)
    assert row["error_text"] == (
        f"length: {len(MARK)}\nref: req493\n"
        "offered: iot_motion, declined\nattempt 1: timeout\nprovider: minimax\ncalls: 2"
    )
    blob = json.dumps(row)
    assert MARK not in blob and "SECRET" not in blob and "ANSWER-TEXT" not in blob


def test_a_v2_row_with_no_provider_call_is_unchanged(fm):  # noqa: F811
    from raven_ai_agent.api import pipeline_v2

    route = MagicMock(
        return_value={"success": True, "response": "ok", "stage": "skill"}
    )
    with patch("raven_ai_agent.api.dispatcher.route", route):
        pipeline_v2.process_command(
            request_id="req493", message_name="MSG-1", channel_id="ch-1", user="u"
        )
    [row] = _audits(fm)
    assert row["error_text"] == f"length: {len(MARK)}\nref: req493"


def test_a_failed_v2_row_keeps_its_class_then_the_trace(fm, monkeypatch):  # noqa: F811
    from raven_ai_agent.api import retry, route_trace

    monkeypatch.setattr(retry, "BACKOFF", (0, 0, 0))

    def route(query, user):
        route_trace.note_attempt()
        route_trace.note_failed_attempt(1, "tls")
        raise ValueError("SECRET-TEXT")

    _run(fm, route)
    [row] = _audits(fm)
    assert row["error_text"] == (
        f"length: {len(MARK)}\nexception: ValueError\nref: req493\nattempt 1: tls\nprovider: -\ncalls: 1"
    )


def test_audit_text_takes_the_trace_lines():
    from raven_ai_agent.api import pipeline_v2

    assert (
        pipeline_v2.audit_text(3, None, "r", trace_lines=["calls: 1"])
        == "length: 3\nref: r\ncalls: 1"
    )
    assert pipeline_v2.audit_text(3, None, "r") == "length: 3\nref: r"
