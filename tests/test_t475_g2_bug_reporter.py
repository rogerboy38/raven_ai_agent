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
    # TASKS-475b ruling 3: the reporter job switches to Administrator
    monkeypatch.setattr(fm, "set_user", MagicMock(name="set_user"), raising=False)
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

    def test_the_worker_failure_row_title_and_message_carry_no_exception_text(
        self, reporter_on, monkeypatch
    ):
        """TASKS-475 second read F2: the title is pinned too, not only the
        message: one row, exactly these two strings, no exception text."""
        from raven_ai_agent.bug_reporter import tasks

        def boom(payload):
            raise RuntimeError(f"provider said: {ANSWER_TEXT} for {QUERY_TEXT}")

        monkeypatch.setattr(tasks, "_do_publish", boom)
        tasks.publish_bug({"fp": "fp-w", "ref": "ref-w", "query": QUERY_TEXT})
        assert reporter_on.log_error.call_count == 1
        row = reporter_on.log_error.call_args.kwargs
        assert row["title"] == "[Raven Bug Reporter] worker failed for fp=fp-w"
        assert row["message"] == "ref: ref-w\nexception: RuntimeError"
        for marker in MARKERS + ("provider said",):
            assert marker not in repr(reporter_on.log_error.call_args), marker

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


# ------------------------------------------- the help-desk ticket (F1) -----
# TASKS-475 second read F1. ``raised_by`` "Administrator" alone broke the
# Issue tier: the worker runs as the user who queued it, Frappe sets a new
# document's owner to the session user, and ``raised_by`` (Data, options
# Email) is exempt from the e-mail check only when the owner AND the value are
# Guest or Administrator. Every Issue then failed the check (caught, logged
# as a warning) and none was created. Leaving ``raised_by`` empty does not
# help: ERPNext's Issue.validate fills it from the session user.
#
# The insert below is not mocked away: it runs the steps Frappe 16 and
# ERPNext run, in their order, with Frappe's own e-mail check (its pattern
# copied; test_the_rule_copied_here_is_the_installed_one compares the copy
# with the installed source when that source is there).
STANDARD_USERS = ("Guest", "Administrator")  # frappe.STANDARD_USERS
EMAIL_MATCH_PATTERN = re.compile(  # frappe.utils.EMAIL_MATCH_PATTERN
    r"[a-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[a-z0-9!#$%&'*+/=?^_`{|}~-]+)*@"
    r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]*[a-z0-9])?",
    re.IGNORECASE,
)


class InvalidEmailAddressError(Exception):
    """frappe.InvalidEmailAddressError"""


def _validate_email_address(email_str, throw=False):
    """frappe.utils.validate_email_address, as installed (Frappe 16)."""
    from email.utils import getaddresses

    email_str = (email_str or "").strip().replace("\n", ",").replace("\r", ",")
    out = []
    for name, addr in getaddresses([email_str]):
        if not addr or not EMAIL_MATCH_PATTERN.match(addr):
            if throw:
                raise InvalidEmailAddressError(f"{addr or name} is not valid")
            continue
        out.append(addr)
    return ", ".join(out)


class Session:
    """frappe.session is frappe.local.session: one object."""

    def __init__(self, user):
        self.user = user


class TicketDoc(dict):
    """``frappe.get_doc({...})`` of an Issue (or HD Ticket); ``insert`` runs
    what Frappe's Document.insert runs that bears on the user:

    1. ``set_user_and_timestamp``: owner = modified_by = session user (an
       owner set before the insert is overwritten);
    2. ``run_before_save_methods`` -> Issue.validate: an empty ``raised_by``
       is filled from the session user;
    3. ``_validate`` -> ``_validate_data_fields``: ``raised_by`` (Data,
       options Email) skips the check only when owner and value are both
       standard users; otherwise each address must be a valid e-mail.
    """

    def __init__(self, fm, data, created):
        super().__init__(data)
        self._fm = fm
        self._created = created
        self.name = None

    def insert(self, ignore_permissions=False):
        user = self._fm.session.user
        self["owner"] = self["modified_by"] = user
        if self["doctype"] == "Issue" and not self.get("raised_by"):
            self["raised_by"] = user
        value = self.get("raised_by")
        if value and not (self["owner"] in STANDARD_USERS and value in STANDARD_USERS):
            for address in re.split(r"[,\n]", value):
                if address.strip():
                    _validate_email_address(address, throw=True)
        self.name = f"{self['doctype']}-0001"
        self._created.append(dict(self))
        return self


@pytest.fixture()
def ticket_site(reporter_on, monkeypatch):
    """A worker running as the user who queued the job; Issue installed."""
    from raven_ai_agent.bug_reporter.destinations import helpdesk

    session = Session(USER)
    created = []
    set_user_calls = []

    def set_user(username):
        set_user_calls.append(username)
        session.user = username

    monkeypatch.setattr(reporter_on, "session", session, raising=False)
    monkeypatch.setattr(reporter_on.local, "session", session, raising=False)
    monkeypatch.setattr(reporter_on, "set_user", set_user, raising=False)
    monkeypatch.setattr(
        reporter_on, "get_doc", lambda d: TicketDoc(reporter_on, d, created)
    )
    monkeypatch.setattr(helpdesk, "_doctype_exists", lambda n: n == "Issue")
    return types.SimpleNamespace(
        fm=reporter_on,
        helpdesk=helpdesk,
        session=session,
        created=created,
        set_user_calls=set_user_calls,
    )


PAYLOAD_WITH_TEXT = {
    "fp": "f",
    "env": "test",
    "bot": "sales_order_bot",
    "intent": "agent_v2_llm",
    "ref": "ref-f1",
    "exception": {"type": "RuntimeError"},
    "user": USER,
    "query": QUERY_TEXT,
}


class TestTheHelpdeskTicketIsCreatedAsAdministrator:
    def test_the_issue_is_created_with_no_user(self, ticket_site):
        url = ticket_site.helpdesk.publish(dict(PAYLOAD_WITH_TEXT))
        assert len(ticket_site.created) == 1, "no Issue was created"
        issue = ticket_site.created[0]
        assert issue["doctype"] == "Issue"
        assert issue["owner"] == "Administrator"
        assert issue["modified_by"] == "Administrator"
        assert issue["raised_by"] == "Administrator"
        assert url == "http://site.invalid/app/issue/Issue-0001"
        for marker in MARKERS:
            assert marker not in repr(issue), marker
        assert not ticket_site.fm.logger.return_value.warning.called

    def test_the_session_user_is_restored(self, ticket_site):
        ticket_site.helpdesk.publish(dict(PAYLOAD_WITH_TEXT))
        assert ticket_site.session.user == USER
        assert ticket_site.set_user_calls == ["Administrator", USER]

    def test_the_session_user_is_restored_when_the_insert_raises(
        self, ticket_site, monkeypatch
    ):
        def boom(*a, **kw):
            raise RuntimeError("insert failed")

        monkeypatch.setattr(TicketDoc, "insert", boom)
        assert ticket_site.helpdesk.publish(dict(PAYLOAD_WITH_TEXT)) is None
        assert ticket_site.session.user == USER

    def test_the_session_user_is_restored_when_publishing_raises(
        self, ticket_site, monkeypatch
    ):
        def boom(*a, **kw):
            raise RuntimeError("format failed")

        monkeypatch.setattr(ticket_site.helpdesk, "_format_html", boom)
        with pytest.raises(RuntimeError):
            ticket_site.helpdesk.publish(dict(PAYLOAD_WITH_TEXT))
        assert ticket_site.session.user == USER

    def test_the_hd_ticket_is_created_as_administrator_too(
        self, ticket_site, monkeypatch
    ):
        monkeypatch.setattr(
            ticket_site.helpdesk, "_doctype_exists", lambda n: n == "HD Ticket"
        )
        ticket_site.helpdesk.publish(dict(PAYLOAD_WITH_TEXT))
        assert [d["doctype"] for d in ticket_site.created] == ["HD Ticket"]
        assert ticket_site.created[0]["owner"] == "Administrator"
        assert USER not in repr(ticket_site.created)

    def test_the_rule_reproduced_here_refuses_the_old_insert(self, ticket_site):
        """Run as the user, the old Issue (raised_by Administrator) fails the
        check, and an empty raised_by brings the user back."""
        doc = TicketDoc(
            ticket_site.fm,
            {"doctype": "Issue", "raised_by": "Administrator"},
            ticket_site.created,
        )
        with pytest.raises(InvalidEmailAddressError):
            doc.insert(ignore_permissions=True)
        empty = TicketDoc(ticket_site.fm, {"doctype": "Issue"}, ticket_site.created)
        empty.insert(ignore_permissions=True)
        assert empty["raised_by"] == USER


def _installed(*parts):
    """A file of an app installed beside this Python's env (bench layout)."""
    import sys

    path = os.path.join(os.path.dirname(sys.prefix), "apps", *parts)
    return path if os.path.isfile(path) else None


def test_the_rule_copied_here_is_the_installed_one():
    """The copied rule against the installed Frappe and ERPNext source."""
    base_document = _installed("frappe", "frappe", "model", "base_document.py")
    document = _installed("frappe", "frappe", "model", "document.py")
    utils = _installed("frappe", "frappe", "utils", "__init__.py")
    issue = _installed("erpnext", "erpnext", "support", "doctype", "issue", "issue.py")
    if not (base_document and document and utils and issue):
        pytest.skip("Frappe / ERPNext source not found")

    def squash(path):
        with open(path, encoding="utf-8") as fh:
            return re.sub(r"\s+", " ", fh.read())

    assert (
        'if data_field_options == "Email": if (self.owner in frappe.STANDARD_USERS)'
        " and (data in frappe.STANDARD_USERS): continue for email_address in"
        " split_emails(data): validate_email_address(email_address, throw=True)"
    ) in squash(base_document)
    assert "self.modified_by = frappe.session.user" in squash(
        document
    ) and "self.owner = self.modified_by" in squash(document)
    assert "if not self.raised_by: self.raised_by = frappe.session.user" in squash(
        issue
    )
    tree = ast.parse(open(utils, encoding="utf-8").read())
    keep = [
        n
        for n in tree.body
        if (isinstance(n, ast.FunctionDef) and n.name == "validate_email_address")
        or (
            isinstance(n, ast.Assign)
            and getattr(n.targets[0], "id", "") == "EMAIL_MATCH_PATTERN"
        )
    ]
    assert len(keep) == 2

    class Thrown(Exception):
        pass

    def throw(msg, exc=None):
        raise Thrown(msg)

    from email.utils import getaddresses

    shim = types.SimpleNamespace(
        throw=throw,
        _=lambda s: s,
        utils=types.SimpleNamespace(escape_html=str),
        InvalidEmailAddressError=Thrown,
    )
    ns = {"re": re, "getaddresses": getaddresses, "frappe": shim}
    exec(compile(ast.Module(body=keep, type_ignores=[]), utils, "exec"), ns)
    assert ns["EMAIL_MATCH_PATTERN"].pattern == EMAIL_MATCH_PATTERN.pattern
    for value in ("Administrator", "Guest", USER, "", "a@b.invalid, c"):
        assert ns["validate_email_address"](value) == _validate_email_address(value)
        try:
            ns["validate_email_address"](value, throw=True)
            real = "ok"
        except Thrown:
            real = "raised"
        try:
            _validate_email_address(value, throw=True)
            copy = "ok"
        except InvalidEmailAddressError:
            copy = "raised"
        assert real == copy, value
