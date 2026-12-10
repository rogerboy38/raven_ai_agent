"""TASKS-490 A5: retry of connection failures and timeouts, with progress.

- ``api/retry.py`` is the one helper: it retries only a connection that
  could not be opened and a timeout; an HTTP answer (402, 404, 429, 5xx), a
  refusal and a parse error fail at once;
- ``provider_retries`` (AI Agent Settings, default 3, 0..5, validated by the
  DocType) sets the count;
- one deadline per episode (90 s in a web request, 240 s in V2's job, whose
  limit is 300 s); connect timeout 5 s; read timeout = min(client, budget
  left); backoff 1, 2, 4 s...; no retry with less than 15 s left;
- the chat paths post ONE bilingual progress line at the first retry and
  edit that same message afterwards; never one message per attempt;
- one Error Log row per provider per episode, with its attempt count; the
  failure sentence says how many attempts; a retry never switches provider
  (the fallback is asked once after the default's retries, as before).

No network anywhere: provider clients are stubs, MiniMax answers from an
in-process transport, ``requests`` is a stub, sleeps are recorded, not slept.
"""

import json
import types
from unittest.mock import MagicMock

import httpx
import openai
import pytest
import requests
import urllib3
from test_t472_iot import _author_holds_the_agent_role, fm  # noqa: F401

REQ = httpx.Request("POST", "http://provider.invalid/v1/chat/completions")


def _connect_error():
    import socket

    try:
        try:
            raise socket.gaierror(-2, "Name or service not known")
        except socket.gaierror as inner:
            raise httpx.ConnectError("[Errno -2]", request=REQ) from inner
    except httpx.ConnectError as e:
        return e


def _sdk(cls, cause):
    try:
        try:
            raise cause
        except Exception as inner:
            raise cls(request=REQ) from inner
    except cls as e:
        return e


def _status(code):
    return openai.APIStatusError(
        f"Error code: {code}", response=httpx.Response(code, request=REQ), body=None
    )


def _requests_new_connection():
    pool = urllib3.HTTPConnectionPool("provider.invalid")
    nce = urllib3.exceptions.NewConnectionError(
        pool, "Failed to establish a new connection"
    )
    mre = urllib3.exceptions.MaxRetryError(pool, "/v1", reason=nce)
    return requests.exceptions.ConnectionError(mre)


RETRIED = {
    "httpx-connect": lambda: _connect_error(),
    "httpx-connect-timeout": lambda: httpx.ConnectTimeout("t", request=REQ),
    "httpx-read-timeout": lambda: httpx.ReadTimeout("t", request=REQ),
    "sdk-connection(connect)": lambda: _sdk(
        openai.APIConnectionError, _connect_error()
    ),
    "sdk-timeout": lambda: _sdk(
        openai.APITimeoutError, httpx.ReadTimeout("t", request=REQ)
    ),
    "requests-new-connection": _requests_new_connection,
    "requests-timeout": lambda: requests.exceptions.ReadTimeout("t"),
    "refused": lambda: ConnectionRefusedError(111, "Connection refused"),
    "unreachable": lambda: OSError(101, "Network is unreachable"),
    "timeout-error": lambda: TimeoutError("timed out"),
}
NOT_RETRIED = {
    "402": lambda: _status(402),
    "404": lambda: _status(404),
    "429": lambda: _status(429),
    "500": lambda: _status(500),
    "503": lambda: _status(503),
    "httpx-status": lambda: httpx.HTTPStatusError(
        "x", request=REQ, response=httpx.Response(502, request=REQ)
    ),
    "provider-http": lambda: __import__(
        "raven_ai_agent.providers.base", fromlist=["x"]
    ).ProviderHTTPError("x", 404),
    "parse": lambda: json.JSONDecodeError("x", "doc", 0),
    "key-error": lambda: KeyError("choices"),
    "refusal": lambda: Exception("MiniMax API error (an error object in the response)"),
    "sdk-connection(read)": lambda: _sdk(
        openai.APIConnectionError, httpx.ReadError("reset", request=REQ)
    ),
    "requests-protocol": lambda: requests.exceptions.ConnectionError(
        urllib3.exceptions.ProtocolError("Connection aborted.")
    ),
}


@pytest.fixture()
def retry(monkeypatch):
    from raven_ai_agent.api import retry as mod

    slept = []
    monkeypatch.setattr(mod.time, "sleep", lambda s: slept.append(s))
    mod._slept = slept
    return mod


class TestWhatIsRetried:
    @pytest.mark.parametrize("name", sorted(RETRIED))
    def test_retried(self, retry, name):
        assert retry.is_retryable(RETRIED[name]()) is True

    @pytest.mark.parametrize("name", sorted(NOT_RETRIED))
    def test_not_retried(self, retry, name):
        assert retry.is_retryable(NOT_RETRIED[name]()) is False


def test_an_http_answer_raised_while_handling_a_timeout_is_not_retried(retry):
    """The status code decides, whatever the exception was raised during:
    an HTTP answer is never retried."""
    try:
        try:
            raise httpx.ReadTimeout("t", request=REQ)
        except httpx.ReadTimeout:
            raise _status(429)
    except openai.APIStatusError as e:
        exc = e
    assert isinstance(exc.__context__, httpx.ReadTimeout)
    assert retry.is_retryable(exc) is False


class TestTheCount:
    @pytest.mark.parametrize(
        "value,n",
        [
            (None, 3),
            ("", 3),
            (0, 0),
            ("2", 2),
            (5, 5),
            (9, 5),
            (-1, 0),
            ("x", 3),
            (True, 3),
        ],
    )
    def test_retries_from(self, retry, value, n):
        assert retry.retries_from(value) == n

    def test_settings_carry_the_field(self):
        from raven_ai_agent.api import ai_settings

        assert "provider_retries" in ai_settings.PLAIN_FIELDS


def _failing(n_fail, exc_factory, answer="ok", clock=None, per_attempt=0.0):
    seen = []

    def fn(attempt):
        seen.append(attempt)
        if clock is not None:
            clock.t += per_attempt
        if len(seen) <= n_fail:
            raise exc_factory()
        return answer

    return fn, seen


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class TestTheHelper:
    def test_a_connect_failure_then_an_answer(self, retry):
        fn, seen = _failing(1, _connect_error)
        progress = MagicMock()
        with retry.episode(budget=90, progress=progress):
            assert retry.call(fn, {"provider_retries": 3}) == "ok"
        assert len(seen) == 2 and retry._slept == [1.0]
        progress.assert_called_once_with(1, 3)

    def test_all_attempts_fail(self, retry):
        fn, seen = _failing(99, _connect_error)
        progress = MagicMock()
        with retry.episode(budget=90, progress=progress):
            with pytest.raises(httpx.ConnectError) as ei:
                retry.call(fn, {"provider_retries": 3})
        assert len(seen) == 4 and ei.value._raven_attempts == 4
        assert retry._slept == [1.0, 2.0, 4.0]
        assert [c.args for c in progress.call_args_list] == [(1, 3), (2, 3), (3, 3)]

    def test_zero_retries_is_one_attempt(self, retry):
        fn, seen = _failing(99, _connect_error)
        with retry.episode(budget=90):
            with pytest.raises(httpx.ConnectError):
                retry.call(fn, {"provider_retries": 0})
        assert len(seen) == 1 and retry._slept == []

    @pytest.mark.parametrize("name", ["429", "500", "parse", "refusal"])
    def test_an_answer_or_a_parse_error_fails_at_once(self, retry, name):
        fn, seen = _failing(99, NOT_RETRIED[name])
        progress = MagicMock()
        with retry.episode(budget=90, progress=progress):
            with pytest.raises(Exception) as ei:
                retry.call(fn, {"provider_retries": 5})
        assert len(seen) == 1 and not progress.called and retry._slept == []
        assert ei.value._raven_attempts == 1

    def test_connect_timeout_and_read_bounded_by_the_budget(self, retry):
        clock = Clock()
        fn, seen = _failing(
            99, lambda: httpx.ReadTimeout("t", request=REQ), clock=clock, per_attempt=30
        )
        with retry.episode(
            budget=90, clock=clock, sleep=lambda s: setattr(clock, "t", clock.t + s)
        ):
            with pytest.raises(httpx.ReadTimeout) as ei:
                retry.call(fn, {"provider_retries": 5})
        # t=0 read<=90; t=31 read<=59; t=63 read<=27; then 90-93-4 < 15: stop
        assert [a.read for a in seen] == [90, 59, 27]
        assert all(a.connect == 5.0 for a in seen)
        assert ei.value._raven_attempts == 3

    def test_no_retry_with_less_than_15_s_left(self, retry):
        clock = Clock()
        fn, seen = _failing(99, _connect_error, clock=clock, per_attempt=0)
        with retry.episode(
            budget=15.5, clock=clock, sleep=lambda s: setattr(clock, "t", clock.t + s)
        ):
            with pytest.raises(httpx.ConnectError):
                retry.call(fn, {"provider_retries": 3})
        assert len(seen) == 1  # 15.5 - 1 s backoff < 15

    def test_the_sdk_timeout_object(self, retry):
        a = retry.Attempt(5.0, 42.0, 1)
        t = a.httpx_timeout(600)
        assert (t.connect, t.read) == (5.0, 42.0)
        assert a.httpx_timeout(10).read == 10.0
        assert a.requests_timeout(60) == (5.0, 42.0)

    def test_one_deadline_for_the_whole_episode(self, retry):
        clock = Clock()
        f1, s1 = _failing(99, _connect_error, clock=clock, per_attempt=20)
        f2, s2 = _failing(0, _connect_error, clock=clock, per_attempt=0)
        with retry.episode(
            budget=90, clock=clock, sleep=lambda s: setattr(clock, "t", clock.t + s)
        ) as ep:
            with pytest.raises(httpx.ConnectError):
                retry.call(f1, {"provider_retries": 5})
            retry.call(f2, {"provider_retries": 5})
        assert s2[0].read == pytest.approx(90 - clock.t, abs=0.01)
        assert ep.attempts == len(s1) + 1

    def test_budgets(self, retry, monkeypatch):
        from raven_ai_agent.api import pipeline_v2

        assert retry.REQUEST_BUDGET < 120  # Frappe's web limit
        assert retry.JOB_BUDGET == pipeline_v2.JOB_TIMEOUT - 60
        monkeypatch.setattr(retry, "in_web_request", lambda: True)
        assert retry.default_budget() == 90
        monkeypatch.setattr(retry, "in_web_request", lambda: False)
        assert retry.default_budget() == 240


class TestProgressLine:
    def _frappe(self, monkeypatch):
        import frappe

        msg = MagicMock(name="raven_message")
        bot = MagicMock(name="bot")
        bot.send_message.return_value = "MSG-PROGRESS"
        get_doc = MagicMock(side_effect=lambda dt, name=None: msg)
        monkeypatch.setattr(frappe, "get_doc", get_doc, raising=False)
        return bot, msg, get_doc

    def test_posted_once_then_edited(self, retry, monkeypatch):
        bot, msg, get_doc = self._frappe(monkeypatch)
        p = retry.ChatProgress("chan-1", lambda: bot)
        p(1, 3)
        p(2, 3)
        p(3, 3)
        assert bot.send_message.call_count == 1
        assert bot.send_message.call_args.kwargs == {
            "channel_id": "chan-1",
            "text": "Retrying 1 of 3… / Reintentando 1 de 3…",
        }
        assert get_doc.call_args_list[-1].args == ("Raven Message", "MSG-PROGRESS")
        assert msg.save.call_count == 2
        assert msg.text == "Retrying 3 of 3… / Reintentando 3 de 3…"

    def test_no_bot_no_line(self, retry):
        p = retry.ChatProgress("chan-1", lambda: None)
        p(1, 3)
        assert p.message is None

    def test_a_line_that_fails_does_not_stop_the_call(self, retry, monkeypatch):
        bot, _msg, _ = self._frappe(monkeypatch)
        bot.send_message.side_effect = RuntimeError("down")
        fn, seen = _failing(1, _connect_error)
        with retry.episode(budget=90, progress=retry.ChatProgress("c", lambda: bot)):
            assert retry.call(fn, {}) == "ok"

    def test_the_chat_paths_open_an_episode_with_progress(self):
        import ast
        import inspect

        from raven_ai_agent.api import agent, pipeline_v2

        for fn in (agent.handle_raven_message_internal, pipeline_v2.process_command):
            src = ast.unparse(ast.parse(inspect.getsource(fn)))
            assert "retry.episode(" in src and "retry.ChatProgress(" in src, fn.__name__
        assert "budget=retry.JOB_BUDGET" in inspect.getsource(
            pipeline_v2.process_command
        )


class TestProviderClients:
    def test_openai_sdk_clients_have_no_retries_of_their_own(self):
        from raven_ai_agent.providers.openai_client import build_client

        seen = {}

        class SDK:
            def __init__(self, **kw):
                seen.update(kw)

        build_client(SDK, "k", "http://provider.invalid/v1")
        assert seen["max_retries"] == 0

    def test_openai_provider_retries_through_the_helper(self, retry, monkeypatch):
        from raven_ai_agent.providers import openai_provider

        calls = []
        answer = types.SimpleNamespace(
            choices=[types.SimpleNamespace(message=types.SimpleNamespace(content="hi"))]
        )

        def create(**kw):
            calls.append(kw)
            if len(calls) < 3:
                raise _sdk(openai.APIConnectionError, _connect_error())
            return answer

        p = openai_provider.OpenAIProvider.__new__(openai_provider.OpenAIProvider)
        p.settings, p.default_model = {"provider_retries": 3}, "gpt-4o-mini"
        p.client = types.SimpleNamespace(
            chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create))
        )
        assert p.chat([{"role": "user", "content": "x"}]) == "hi"
        assert len(calls) == 3
        assert all(c["timeout"].connect == 5.0 for c in calls)

    def _minimax(self, monkeypatch, script):
        from raven_ai_agent.providers import minimax

        seen = []

        def handler(request):
            seen.append(request)
            step = script[min(len(seen) - 1, len(script) - 1)]
            if isinstance(step, Exception):
                raise step
            return httpx.Response(
                step, json={"choices": [{"message": {"content": "mm"}}]}
            )

        real = httpx.Client

        def client(*a, **kw):
            kw.pop("transport", None)
            return real(*a, transport=httpx.MockTransport(handler), **kw)

        monkeypatch.setattr(minimax.httpx, "Client", client)
        p = minimax.MiniMaxProvider.__new__(minimax.MiniMaxProvider)
        p.settings, p.api_key, p.group_id = {"provider_retries": 3}, "k", "0"
        p.default_model = p.model = "MiniMax-M3"
        return p, seen

    def test_minimax_connect_error_is_retried(self, retry, monkeypatch):
        p, seen = self._minimax(
            monkeypatch, [httpx.ConnectError("x", request=REQ), 200]
        )
        assert p.chat([{"role": "user", "content": "x"}]) == "mm"
        assert len(seen) == 2

    def test_minimax_429_is_not_retried(self, retry, monkeypatch):
        p, seen = self._minimax(monkeypatch, [429, 200])
        with pytest.raises(httpx.HTTPStatusError):
            p.chat([{"role": "user", "content": "x"}])
        assert len(seen) == 1

    def test_the_relay_retries_a_connect_timeout(self, retry, monkeypatch):
        from raven_ai_agent.api import openai_webhook

        calls = []

        def post(*a, **kw):
            calls.append(kw)
            if len(calls) == 1:
                raise requests.exceptions.ConnectTimeout("t")
            return types.SimpleNamespace(status_code=200, json=lambda: {"ok": 1})

        monkeypatch.setattr(openai_webhook.requests, "post", post)
        src = __import__("inspect").getsource(openai_webhook.handler)
        assert "retry.call(" in src and "timeout=attempt.requests_timeout(" in src
        out = retry.call(
            lambda attempt: openai_webhook.requests.post(
                timeout=attempt.requests_timeout(60)
            ),
            retries=3,
        )
        assert out.status_code == 200 and len(calls) == 2
        assert calls[0]["timeout"][0] == 5.0


class TestRowsRepliesAndFallback:
    @pytest.fixture()
    def fl(self, monkeypatch):
        import frappe

        monkeypatch.setattr(
            frappe, "log_error", MagicMock(name="log_error"), raising=False
        )
        return frappe

    def test_one_row_with_the_attempt_count(self, retry, fl):
        from raven_ai_agent.api import llm_call

        class P:
            settings = {"provider_retries": 3}
            default_model = "m"

            def chat(self, **kw):
                return retry.call(
                    lambda a: (_ for _ in ()).throw(_connect_error()), self.settings
                )

        with retry.episode(budget=90):
            with pytest.raises(httpx.ConnectError):
                llm_call.LoggedProvider(P(), "openai", "ref-1").chat([])
        assert fl.log_error.call_count == 1
        msg = fl.log_error.call_args.kwargs["message"]
        assert "attempts: 4" in msg and "ref: ref-1" in msg

    def test_retries_stay_on_one_provider_then_the_fallback_once(self, retry, fl):
        from raven_ai_agent.api import llm_call

        asked = []

        class P:
            def __init__(self, name, fail):
                self.name, self.fail = name, fail
                self.settings, self.default_model = {"provider_retries": 2}, name

            def chat(self, **kw):
                def once(a):
                    asked.append(self.name)
                    if self.fail:
                        raise _connect_error()
                    return f"answer from {self.name}"

                return retry.call(once, self.settings)

        def factory(name, settings):
            return P(name, fail=(name == "openai"))

        settings = {"default_provider": "openai", "fallback_provider": "deepseek"}
        with retry.episode(budget=90):
            answer, used = llm_call.call_llm(settings, [], factory=factory, ref="ref-2")
        assert asked == ["openai", "openai", "openai", "deepseek"]
        assert used == "deepseek" and answer == "answer from deepseek"
        assert fl.log_error.call_count == 1  # one row for the default, attempts 3
        assert "attempts: 3" in fl.log_error.call_args.kwargs["message"]

    def test_the_failure_sentence_counts_the_attempts(self, retry, fl):
        from raven_ai_agent.api import llm_call

        settings = {"default_provider": "openai", "provider_retries": 3}

        class P:
            settings = {"provider_retries": 3}
            default_model = "m"

            def chat(self, **kw):
                return retry.call(
                    lambda a: (_ for _ in ()).throw(_connect_error()), self.settings
                )

        with retry.episode(budget=90):
            with pytest.raises(llm_call.ProviderCallFailed) as ei:
                llm_call.call_llm(settings, [], factory=lambda n, s: P(), ref="ref-3")
        text = llm_call.provider_failed_reply(ei.value)
        assert ei.value.attempts == 4
        assert "(4 attempts)" in text and "(4 intentos)" in text and "ref-3" in text

    def test_one_attempt_keeps_the_old_sentence(self):
        from raven_ai_agent.api import llm_call

        text = llm_call.provider_failed_reply(
            llm_call.ProviderCallFailed("r", ["HTTP 500"], 1)
        )
        assert "attempt" not in text and "intento" not in text


class TestTheSetting:
    def _doc(self):
        import os

        p = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "raven_ai_agent",
            "raven_ai_agent",
            "doctype",
            "ai_agent_settings",
            "ai_agent_settings.json",
        )
        with open(p, encoding="utf-8") as f:
            return json.load(f)

    def test_an_int_default_3(self):
        f = next(
            x for x in self._doc()["fields"] if x["fieldname"] == "provider_retries"
        )
        assert f["fieldtype"] == "Int" and f["default"] == "3"

    @pytest.mark.parametrize(
        "value,ok",
        [
            (0, True),
            (3, True),
            (5, True),
            ("4", True),
            (None, True),
            (6, False),
            (-1, False),
            ("x", False),
            (2.5, False),
            (True, False),
        ],
    )
    def test_validated_on_the_server(self, value, ok, monkeypatch):
        import sys

        import frappe

        # the suite's frappe.model.document is a MagicMock: a plain base class
        monkeypatch.setitem(
            sys.modules, "frappe.model.document", types.SimpleNamespace(Document=object)
        )
        from raven_ai_agent.raven_ai_agent.doctype.ai_agent_settings import (
            ai_agent_settings as mod,
        )

        class Refused(Exception):
            pass

        monkeypatch.setattr(
            frappe, "throw", MagicMock(side_effect=Refused), raising=False
        )
        doc = types.SimpleNamespace(get=lambda k: value)
        if ok:
            mod.AIAgentSettings.validate(doc)
        else:
            with pytest.raises(Refused):
                mod.AIAgentSettings.validate(doc)
            assert "0 to 5" in frappe.throw.call_args.args[0]
            assert "0 a 5" in frappe.throw.call_args.args[0]


class TestIotEndToEnd:
    """@iot through the chat hook (V1, in the web request): MiniMax's first
    two requests fail to connect; one progress line is posted by the IoT bot
    and edited once; then the answer follows."""

    @pytest.fixture()
    def flaky_minimax(self, monkeypatch):
        from raven_ai_agent.providers import minimax

        state = {"fail": 2, "posts": 0}

        class Client:
            def __init__(self, *a, **kw):
                self.timeout = kw.get("timeout")

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def post(self, url, headers=None, json=None):
                state["posts"] += 1
                if state["posts"] <= state["fail"]:
                    raise httpx.ConnectError("refused", request=REQ)
                return httpx.Response(
                    200,
                    json={"choices": [{"message": {"content": "iot stub answer"}}]},
                    request=REQ,
                )

        monkeypatch.setattr(minimax.httpx, "Client", Client)
        return state

    def test_progress_then_answer(self, fm, retry, flaky_minimax):  # noqa: F811
        from test_t472_iot import _send

        import frappe

        bot = frappe.get_doc.return_value
        _send("@iot ask what does a DHT22 measure")
        texts = [c.kwargs["text"] for c in bot.send_message.call_args_list]
        assert texts == ["Retrying 1 of 3… / Reintentando 1 de 3…", "iot stub answer"]
        assert bot.save.call_count == 1  # the same message, edited once
        assert bot.text == "Retrying 2 of 3… / Reintentando 2 de 3…"
        assert flaky_minimax["posts"] == 3 and retry._slept == [1.0, 2.0]
        assert not frappe.log_error.called  # it answered: no row

    def test_final_failure_says_the_attempts(self, fm, retry, flaky_minimax):  # noqa: F811
        from test_t472_iot import _send

        import frappe

        flaky_minimax["fail"] = 99
        bot = frappe.get_doc.return_value
        _send("@iot ask hi")
        texts = [c.kwargs["text"] for c in bot.send_message.call_args_list]
        assert len(texts) == 2 and texts[0].startswith("Retrying 1 of 3")
        assert "(4 attempts)" in texts[1] and "(4 intentos)" in texts[1]
        assert bot.save.call_count == 2
        assert frappe.log_error.call_count == 1
        assert "attempts: 4" in frappe.log_error.call_args.kwargs["message"]
