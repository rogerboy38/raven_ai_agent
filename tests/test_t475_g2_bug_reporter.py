"""TASKS-475 G.2: the bug reporter carries no query, prompt or answer text.

VM3 (A2): after a provider failure V2 called the bug reporter's
``capture(exception, query=...)`` (``api/agent_v2.py`` ->
``bug_reporter/collector.py``). With the reporter on, it wrote a second
Error Log row holding the user's query, and queued the same payload to the
help-desk ticket and GitHub destinations.

The rule:

- the user's query, the prompt and any provider answer text never enter the
  reporter's Error Log row, its queued payload, the Raven Agent Bug row
  (summary and occurrence), the help-desk ticket or the GitHub issue;
- the reporter carries the ref, the provider, the model, the status and the
  exception class only (plus its own labels: fingerprint, environment, app,
  severity, bot, intent, failure class);
- nothing is taken from the exception but its class: its message (which can
  hold a provider's answer body) and its traceback (which repeats the
  message, and whose frames hold the request in their locals) are not read;
- one failure still gives one provider row (E.5); the reporter's own row
  shares that ref.

Every caller is covered: V2's provider failure, the Pipeline V2 job's
exception, and the supervisor's guardrail block and reflection rejection.

DB-free (tests/conftest.py mocks frappe). The MiniMax provider is the real
class with ``httpx.Client`` replaced by a stub (the fixtures of
test_t473_small_fixes); ``requests`` is refused; GitHub and the help-desk
are never reached (the payload is only formatted). No test opens a socket.
"""

import ast
import os
import re
import types
from unittest.mock import MagicMock, patch

import pytest

import test_t473_small_fixes as small_fixes
from test_t473_small_fixes import QUERY, _v2_ready

fm = small_fixes.fm
minimax_stub = small_fixes.minimax_stub

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QUERY_TEXT = "the user's query 6620 about invoice ACC-SINV-6620"
ANSWER_TEXT = "the provider's answer body 4417"
PROMPT_TEXT = "the prompt text 5309"
USER = "someone@x.invalid"
MARKERS = ("6620", "4417", "5309", "x.invalid", "ACC-SINV")
REF_RE = re.compile(r"ref: ([0-9a-z-]+)")


@pytest.fixture()
def reporter_on(fm, monkeypatch):
    monkeypatch.setenv("RAVEN_BUG_REPORTER", "1")
    monkeypatch.setattr(
        fm,
        "utils",
        types.SimpleNamespace(
            now=lambda: "2026-12-07 00:00:00",
            escape_html=lambda s: str(s),
            get_url=lambda: "http://site.invalid",
        ),
        raising=False,
    )
    return fm


def _reporter_rows(fm):
    return [
        c.kwargs
        for c in fm.log_error.call_args_list
        if str(c.kwargs.get("title", "")).startswith("[Raven Bug:")
    ]


def _payloads(fm):
    return [
        c.kwargs["payload"]
        for c in fm.enqueue.call_args_list
        if c.args and c.args[0] == "raven_ai_agent.bug_reporter.tasks.publish_bug"
    ]


def _everything_written(fm):
    """Every Error Log row and every payload, plus what the worker and both
    destinations would build from each payload."""
    from raven_ai_agent.bug_reporter import tasks
    from raven_ai_agent.bug_reporter.destinations import github, helpdesk

    out = [str(c) for c in fm.log_error.call_args_list]
    for p in _payloads(fm):
        out.append(repr(p))
        out.append(tasks._summary(p))
        out.append(repr(tasks._occurrence_row(p)))
        out.append(repr(github._build_issue(p)))
        out.append(helpdesk._format_html(p, None))
    return "\n".join(out)


def _assert_no_text(fm):
    text = _everything_written(fm)
    for marker in MARKERS:
        assert marker not in text, f"{marker!r} reached a row or a payload"


def _raise_with_text():
    """An exception whose message is a provider answer, raised from a frame
    whose locals hold the query and the prompt, chained from another one."""
    query = QUERY_TEXT  # noqa: F841 -- a local a with-context traceback would print
    prompt = PROMPT_TEXT  # noqa: F841
    try:
        raise ValueError(f"inner {ANSWER_TEXT}")
    except ValueError as inner:
        err = RuntimeError(f"provider said: {ANSWER_TEXT} for {QUERY_TEXT}")
        err.status_code = 500
        raise err from inner


def _capture_everything(**kw):
    from raven_ai_agent.bug_reporter.collector import capture

    try:
        _raise_with_text()
    except RuntimeError as exc:
        return capture(
            severity="High",
            bot="sales_order_bot",
            intent="agent_v2_llm",
            user=USER,
            query=QUERY_TEXT,
            exception=exc,
            failure_class="provider_error",
            result_text=ANSWER_TEXT,
            expected=PROMPT_TEXT,
            supervisor_meta={"draft": ANSWER_TEXT, "query": QUERY_TEXT},
            extra={"prompt": PROMPT_TEXT},
            **kw,
        )


# ------------------------------------------------------------ the reporter --
class TestTheReporterCarriesNoText:
    def test_nothing_the_caller_passes_reaches_a_row_or_a_payload(self, reporter_on):
        fp = _capture_everything(
            ref="ref-g2-0001", provider="minimax", model="MiniMax-M3", status="HTTP 500"
        )
        assert fp and len(_reporter_rows(reporter_on)) == 1
        assert len(_payloads(reporter_on)) == 1
        _assert_no_text(reporter_on)

    def test_the_row_and_payload_carry_the_five_fields(self, reporter_on):
        _capture_everything(
            ref="ref-g2-0002", provider="minimax", model="MiniMax-M3", status="HTTP 500"
        )
        row = _reporter_rows(reporter_on)[0]["message"]
        for line in (
            "ref: ref-g2-0002",
            "provider: minimax",
            "model: MiniMax-M3",
            "status: HTTP 500",
            "exception: RuntimeError",
        ):
            assert line in row.splitlines(), (line, row)
        p = _payloads(reporter_on)[0]
        assert (p["ref"], p["provider"], p["model"], p["status"]) == (
            "ref-g2-0002",
            "minimax",
            "MiniMax-M3",
            "HTTP 500",
        )
        assert p["exception"] == {"type": "RuntimeError"}

    def test_the_payload_has_only_the_allowed_keys(self, reporter_on):
        from raven_ai_agent.bug_reporter import collector

        _capture_everything(ref="r")
        p = _payloads(reporter_on)[0]
        assert set(p) == set(collector.PAYLOAD_KEYS)
        assert set(p["exception"]) == {"type"}
        for gone in (
            "query",
            "user",
            "result_text",
            "expected",
            "supervisor_meta",
            "extra",
        ):
            assert gone not in p

    def test_no_ref_given_gets_one_shared_by_row_and_payload(self, reporter_on):
        _capture_everything()
        row = _reporter_rows(reporter_on)[0]["message"]
        ref = REF_RE.search(row).group(1)
        assert re.fullmatch(r"[0-9a-f]{12}", ref)
        assert _payloads(reporter_on)[0]["ref"] == ref

    def test_the_exception_message_and_traceback_are_not_read(
        self, reporter_on, monkeypatch
    ):
        import traceback

        def refused(*a, **k):
            raise AssertionError("a traceback was formatted")

        monkeypatch.setattr(traceback, "format_exc", refused)
        monkeypatch.setattr(traceback, "format_exception", refused)

        class Loud(Exception):
            def __str__(self):
                raise AssertionError("the exception message was read")

        from raven_ai_agent.bug_reporter.collector import capture

        try:
            raise Loud()
        except Loud as exc:
            assert capture(exception=exc, ref="r") is not None
        assert "exception: Loud" in _reporter_rows(reporter_on)[0]["message"]

    def test_the_title_carries_no_text(self, reporter_on):
        _capture_everything(ref="r")
        title = _reporter_rows(reporter_on)[0]["title"]
        assert "\n" not in title
        assert title.endswith("— RuntimeError")

    def test_a_bot_label_with_text_is_cut_to_its_first_line(self, reporter_on):
        from raven_ai_agent.bug_reporter.collector import capture

        capture(bot=f"x_bot\n{QUERY_TEXT}", intent="i", ref="r")
        _assert_no_text(reporter_on)

    def test_an_older_payload_with_text_is_not_read(self, reporter_on):
        """A payload queued by the previous version may still sit in the queue."""
        from raven_ai_agent.bug_reporter import tasks
        from raven_ai_agent.bug_reporter.destinations import github, helpdesk

        old = {
            "fp": "abcd1234",
            "env": "test",
            "app": "raven_ai_agent",
            "severity": "High",
            "bot": "b",
            "intent": "i",
            "user": USER,
            "query": QUERY_TEXT,
            "failure_class": "exception",
            "exception": {
                "type": "RuntimeError",
                "module": "m",
                "message": ANSWER_TEXT,
                "traceback": PROMPT_TEXT,
            },
            "result_text": ANSWER_TEXT,
            "expected": PROMPT_TEXT,
            "supervisor_meta": {"q": QUERY_TEXT},
            "extra": {"p": PROMPT_TEXT},
        }
        built = "\n".join(
            [
                tasks._summary(old),
                repr(tasks._occurrence_row(old)),
                repr(github._build_issue(old)),
                helpdesk._format_html(old, None),
            ]
        )
        for marker in MARKERS:
            assert marker not in built

    def test_the_helpdesk_issue_is_not_raised_by_the_user(
        self, reporter_on, monkeypatch
    ):
        from raven_ai_agent.bug_reporter.destinations import helpdesk

        inserted = []

        def get_doc(d):
            inserted.append(d)
            return MagicMock(name="doc")

        monkeypatch.setattr(helpdesk, "_doctype_exists", lambda n: n == "Issue")
        monkeypatch.setattr(reporter_on, "get_doc", get_doc)
        helpdesk.publish({"fp": "f", "user": USER, "query": QUERY_TEXT})
        assert inserted and inserted[0]["raised_by"] == "Administrator"
        assert "6620" not in repr(inserted)

    def test_the_worker_failure_row_carries_the_class_only(
        self, reporter_on, monkeypatch
    ):
        from raven_ai_agent.bug_reporter import tasks

        def boom(payload):
            raise RuntimeError(f"failed on {QUERY_TEXT}")

        monkeypatch.setattr(tasks, "_do_publish", boom)
        tasks.publish_bug({"fp": "f", "ref": "ref-w"})
        msg = reporter_on.log_error.call_args.kwargs["message"]
        assert "6620" not in msg and "RuntimeError" in msg and "ref-w" in msg

    def test_off_writes_nothing(self, fm, monkeypatch):
        monkeypatch.setenv("RAVEN_BUG_REPORTER", "0")
        assert _capture_everything(ref="r") is None
        assert not fm.log_error.called and not _payloads(fm)


# ------------------------------------------------------------- the callers --
class TestV2ProviderFailure:
    def test_one_provider_row_and_one_reporter_row_with_one_ref_and_no_query(
        self, reporter_on, minimax_stub
    ):
        from raven_ai_agent.api.agent_v2 import RaymondLucyAgentV2

        sent, state = minimax_stub
        state["status"] = 404
        _v2_ready(reporter_on)
        agent = RaymondLucyAgentV2("user-one")
        res = agent.process_query(f"{QUERY} {QUERY_TEXT}")
        assert res["success"] is False
        provider_rows = [
            c.kwargs
            for c in reporter_on.log_error.call_args_list
            if c.kwargs.get("title") == "AI provider error (minimax)"
        ]
        bug_rows = _reporter_rows(reporter_on)
        assert len(provider_rows) == 1 and len(bug_rows) == 1
        assert len(reporter_on.log_error.call_args_list) == 2
        refs = {REF_RE.search(r["message"]).group(1) for r in provider_rows + bug_rows}
        assert refs == {res["error_ref"]}
        bug = bug_rows[0]["message"].splitlines()
        assert "provider: minimax" in bug and "model: MiniMax-M3" in bug
        assert "status: HTTP 404" in bug and "exception: ProviderCallFailed" in bug
        p = _payloads(reporter_on)[0]
        assert p["ref"] == res["error_ref"] and p["status"] == "HTTP 404"
        _assert_no_text(reporter_on)
        assert QUERY not in _everything_written(reporter_on)


class TestPipelineV2Exception:
    def test_the_reporter_row_shares_the_request_ref_and_has_no_query(
        self, reporter_on
    ):
        from raven_ai_agent.api import pipeline_v2

        def route(query, user):
            raise RuntimeError(f"dispatcher broke on {query}")

        _v2_ready(reporter_on)
        with (
            patch("raven_ai_agent.api.dispatcher.route", side_effect=route),
            patch.object(pipeline_v2, "_insert_bot_message", MagicMock()),
        ):
            pipeline_v2.process_command(
                "req-g2-77", "MSG-1", "chan-1", QUERY_TEXT, USER
            )
        rows = _reporter_rows(reporter_on)
        assert len(rows) == 1 and "ref: req-g2-77" in rows[0]["message"].splitlines()
        assert _payloads(reporter_on)[0]["ref"] == "req-g2-77"
        _assert_no_text(reporter_on)


class TestSupervisor:
    @pytest.fixture()
    def layer(self, reporter_on, monkeypatch):
        from raven_ai_agent.api import agent_supervisor

        layer = MagicMock(name="intelligence")
        layer.classify_complexity.return_value = MagicMock(label="planning")
        report = MagicMock(name="report")
        report.has_high = True
        report.format.return_value = f"blocked: {QUERY_TEXT}"
        report.violations = [types.SimpleNamespace(rule="r", detail=QUERY_TEXT)]
        layer.guard.return_value = report
        layer.refine.return_value = types.SimpleNamespace(
            final_answer=ANSWER_TEXT, accepted=False, iterations=1
        )
        monkeypatch.setattr(agent_supervisor, "is_enabled", lambda: True)
        monkeypatch.setattr(agent_supervisor, "_get_layer", lambda user: layer)
        return agent_supervisor

    def test_the_guardrail_block_carries_no_text(self, layer, monkeypatch, reporter_on):
        monkeypatch.setattr(layer, "_autonomy_from_query", lambda q: "agent")
        out = layer.pre_supervise(QUERY_TEXT, USER, "sales_order_bot")
        assert out["short_circuit"] is not None
        rows = _reporter_rows(reporter_on)
        assert len(rows) == 1 and "guardrail_block" in rows[0]["message"]
        _assert_no_text(reporter_on)

    def test_the_rejected_reflection_carries_no_answer(self, layer, reporter_on):
        result = {"success": True, "response": ANSWER_TEXT}
        layer.supervise(
            result, f"!submit {QUERY_TEXT}", USER, None, complexity="planning"
        )
        rows = _reporter_rows(reporter_on)
        assert len(rows) == 1 and "reflection_rejected" in rows[0]["message"]
        _assert_no_text(reporter_on)


# ---------------------------------------------------------- every caller ----
TEXT_KWARGS = {"query", "user", "result_text", "expected", "supervisor_meta", "extra"}


def _capture_calls():
    """Every call of the reporter's capture in the app (file, line, kwargs)."""
    out = []
    pkg = os.path.join(ROOT, "raven_ai_agent")
    for dirpath, _dirs, files in os.walk(pkg):
        if "tests" in dirpath.split(os.sep):
            continue
        for name in files:
            if not name.endswith(".py"):
                continue
            path = os.path.join(dirpath, name)
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            if "bug_reporter" not in text:
                continue
            for node in ast.walk(ast.parse(text)):
                if isinstance(node, ast.Call):
                    fn = node.func
                    called = (
                        fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", "")
                    )
                    if called in ("capture", "_capture_bug"):
                        out.append(
                            (
                                os.path.relpath(path, ROOT),
                                node.lineno,
                                {k.arg for k in node.keywords},
                            )
                        )
    return out


def test_every_caller_passes_no_text():
    calls = _capture_calls()
    files = sorted({c[0] for c in calls})
    assert files == [
        "raven_ai_agent/api/agent_supervisor.py",
        "raven_ai_agent/api/agent_v2.py",
        "raven_ai_agent/api/pipeline_v2.py",
    ], calls
    assert len(calls) == 4, calls
    for path, line, kwargs in calls:
        assert not (kwargs & TEXT_KWARGS), (path, line, kwargs)


def test_the_collector_formats_no_traceback_and_reads_no_message():
    with open(
        os.path.join(ROOT, "raven_ai_agent", "bug_reporter", "collector.py"),
        encoding="utf-8",
    ) as fh:
        tree = ast.parse(fh.read())
    names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    names |= {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert "format_exc" not in names and "traceback" not in names
    assert "get_traceback" not in names
