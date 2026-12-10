"""TASKS-475 G.2: no Error Log row this app writes carries the user's text.

Frappe 16.17.5's ``frappe.log_error`` (``frappe/utils/error.py``) stores a
``metadata`` column it fills from the context:

- in an RQ worker, ``sanitized_dict(job.kwargs)``: Pipeline V2 passes the
  user's ``query`` in the job's keyword arguments;
- in an HTTP request, ``sanitized_dict(frappe.form_dict)`` (the Raven
  message text, a whitelisted API's ``query``), the referrer and the user.

With no message it also stores ``frappe.get_traceback(with_context=True)``,
whose frame locals hold the request, and with telemetry on it hands the
request body to Sentry.

The rule: every row the app writes goes through
``raven_ai_agent.api.error_rows.log_error``, whose ``metadata`` is ``type``
plus the job's method name (worker) or the HTTP verb and an
``/api/method/<dotted.name>`` path (request) -- no job arguments, no
form_dict, no referrer, no user -- and whose default trace is frames and
the exception class only. Nothing goes to Sentry.

How the red proof works: ``frappe.log_error`` here is Frappe's own
``log_error`` and ``get_error_metadata`` (their source is read from the
installed Frappe and run against this fake module), with Frappe's own
``sanitized_dict``. Code that still calls ``frappe.log_error`` stores the
fake job's kwargs or the fake form_dict, exactly as on a site, and these
tests go red. The tests skip if Frappe's source cannot be found.

Every writer is run twice: inside a fake RQ job whose kwargs hold a
distinctive query, and inside a fake HTTP request whose form_dict and
referrer hold it. DB-free; no provider, no SDK client and no socket: the
writers are called with stub exceptions, and ``requests`` is refused.
"""

import ast
import importlib.machinery
import json
import os
import sys
import types
from copy import deepcopy
from unittest.mock import MagicMock

import pytest

pytestmark = pytest.mark.error_rows_real

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "raven_ai_agent")

QUERY = "zq-query-7731 please read invoice zq-inv-7731"
ANSWER = "zq-answer-4419 the provider said this"
USER = "zq-user-5502@x.invalid"
MARKERS = ("7731", "4419", "5502", "x.invalid")
JOB_METHOD = "raven_ai_agent.api.pipeline_v2.run_pipeline_job"
HTTP_PATH = "/api/method/raven_ai_agent.api.agent_v2.process_message"
ALLOWED_KEYS = {"type", "job_name", "method", "path"}


# ------------------------------------------------------------ Frappe's own --
def _frappe_source_dir():
    spec = importlib.machinery.PathFinder.find_spec("frappe", sys.path)
    candidates = []
    if spec and spec.submodule_search_locations:
        candidates.extend(spec.submodule_search_locations)
    candidates.append(
        os.path.join(os.path.dirname(sys.prefix), "apps", "frappe", "frappe")
    )
    for c in candidates:
        if os.path.isfile(os.path.join(c, "utils", "error.py")):
            return c
    return None


def _functions(path, names):
    tree = ast.parse(open(path, encoding="utf-8").read())
    keep = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    assert {n.name for n in keep} == set(names), path
    return ast.unparse(ast.Module(body=keep, type_ignores=[]))


FRAPPE_DIR = _frappe_source_dir()
needs_frappe = pytest.mark.skipif(FRAPPE_DIR is None, reason="Frappe source not found")


def _real_frappe_log_error(fm):
    """Frappe's log_error, get_error_metadata and sanitized_dict, run on ``fm``."""
    ns = {"frappe": fm, "deepcopy": deepcopy, "__name__": "frappe_error_under_test"}
    exec(
        _functions(os.path.join(FRAPPE_DIR, "utils", "logger.py"), ["sanitized_dict"]),
        ns,
    )
    logger_mod = types.ModuleType("frappe.utils.logger")
    logger_mod.sanitized_dict = ns["sanitized_dict"]
    exec(
        _functions(
            os.path.join(FRAPPE_DIR, "utils", "error.py"),
            ["log_error", "get_error_metadata"],
        ),
        ns,
    )
    return ns["log_error"], logger_mod


def _get_traceback(with_context=False):
    """frappe.utils.get_traceback: with_context prints every frame's locals."""
    exc_type, exc, tb = sys.exc_info()
    if exc is None:
        return ""
    if with_context:
        from traceback_with_variables import iter_exc_lines

        return "\n".join(iter_exc_lines())
    import traceback

    return "".join(traceback.format_exception(exc_type, exc, tb))


# ------------------------------------------------------------------ fakes --
class FakeJob:
    id = "job-1"
    origin = "long"

    def __init__(self):
        self.kwargs = {
            "site": "site.invalid",
            "user": USER,
            "method": JOB_METHOD,
            "job_name": JOB_METHOD,
            "is_async": True,
            "kwargs": {"query": QUERY, "user": USER, "request_id": "r-1"},
        }


class FakeRequest:
    method = "POST"
    path = HTTP_PATH
    referrer = f"http://site.invalid/app/raven?q={QUERY}"

    def get_json(self):
        raise ValueError(f"cannot parse {QUERY}")


class Rows:
    """Every Error Log document handed to frappe.get_doc, and how it was saved."""

    def __init__(self):
        self.rows = []
        self.saved = []

    def get_doc(self, *args, **kw):
        row = dict(args[0]) if args and isinstance(args[0], dict) else dict(kw)
        if row.get("doctype") != "Error Log":
            return MagicMock(name=f"get_doc {row.get('doctype')}")
        self.rows.append(row)
        rows = self

        class Doc:
            def insert(self, ignore_permissions=False):
                rows.saved.append(("insert", ignore_permissions))
                return self

            def deferred_insert(self):
                rows.saved.append(("deferred", None))

        return Doc()


@pytest.fixture(params=["worker", "http"])
def ctx(request, monkeypatch):
    if FRAPPE_DIR is None:
        pytest.skip("Frappe source not found")
    import frappe
    import requests

    def no_requests(*a, **kw):
        raise AssertionError("requests was called")

    for verb in ("get", "post", "put", "request"):
        monkeypatch.setattr(requests, verb, no_requests)

    rows = Rows()
    sentry = []
    job = FakeJob() if request.param == "worker" else None
    rq = types.ModuleType("rq")
    rq.get_current_job = lambda: job
    monitor = types.ModuleType("frappe.monitor")
    monitor.get_trace_id = lambda: "trace-1"
    sentry_mod = types.ModuleType("frappe.utils.sentry")
    sentry_mod.capture_exception = lambda message=None: sentry.append(message)
    real_log_error, logger_mod = _real_frappe_log_error(frappe)
    for name, mod in {
        "rq": rq,
        "frappe.monitor": monitor,
        "frappe.utils.sentry": sentry_mod,
        "frappe.utils.logger": logger_mod,
    }.items():
        monkeypatch.setitem(sys.modules, name, mod)

    http = request.param == "http"
    form_dict = {"cmd": "x", "query": QUERY, "message": QUERY} if http else {}
    local = types.SimpleNamespace(
        request=FakeRequest() if http else None,
        form_dict=form_dict,
        response={},
        message_log=[],
        site="site.invalid",
    )
    for attr, value in {
        "log_error": real_log_error,
        "get_doc": rows.get_doc,
        "get_traceback": _get_traceback,
        "as_unicode": lambda v: v if isinstance(v, str) else str(v),
        "as_json": lambda v: json.dumps(v, default=str, indent=1, sort_keys=True),
        "cstr": lambda v: "" if v is None else str(v),
        "local": local,
        "form_dict": form_dict,
        "request": local.request,
        "session": types.SimpleNamespace(user=USER),
        # TASKS-475b ruling 3: the reporter job switches to Administrator
        "set_user": lambda user: setattr(frappe.session, "user", user),
        "flags": types.SimpleNamespace(read_only=False),
        "db": MagicMock(name="db"),
        "logger": MagicMock(return_value=MagicMock()),
        "enqueue": MagicMock(name="enqueue"),
        "conf": {},
        "_": lambda s: s,
        "utils": types.SimpleNamespace(
            now=lambda: "2026-12-07 00:00:00",
            escape_html=lambda s: str(s),
            get_url=lambda: "http://site.invalid",
        ),
    }.items():
        monkeypatch.setattr(frappe, attr, value, raising=False)
    frappe.db.exists = MagicMock(return_value=False)
    return types.SimpleNamespace(
        kind=request.param, rows=rows, sentry=sentry, frappe=frappe
    )


def _assert_clean(ctx, at_least=1):
    rows = ctx.rows.rows
    assert len(rows) >= at_least, "no Error Log row was written"
    for row in rows:
        meta = json.loads(row["metadata"])
        stored = json.dumps(row, default=str)
        for marker in MARKERS:
            assert marker not in stored, f"{marker!r} in the row: {row}"
        assert set(meta) <= ALLOWED_KEYS, meta
        if ctx.kind == "worker":
            assert meta == {"type": "background_job", "job_name": JOB_METHOD}
        else:
            assert meta == {"type": "http_request", "method": "POST", "path": HTTP_PATH}
    assert ctx.sentry == [], "a row's text went to Sentry"


def _raise_answer(query=QUERY, prompt=f"prompt for {QUERY}"):
    """Raised from a frame whose locals hold the query and the prompt."""
    raise RuntimeError(f"provider said: {ANSWER} ({query})")


# --------------------------------------------------------------- writers --
def w_provider_row():  # E.5 (agent_v2, pipeline_v2, vector store, relay all use it)
    from raven_ai_agent.api import llm_call

    try:
        _raise_answer()
    except RuntimeError as exc:
        llm_call.log_provider_error("minimax", "MiniMax-M1", exc, "ref-e5")


def w_settings_row():  # E.4
    from raven_ai_agent.api import ai_settings

    ai_settings.report_settings_failure(
        ai_settings.AISettingsUnavailable("enabled", ValueError(QUERY))
    )


def w_job_may_run_row():  # F.2: an unreadable switch in a scheduled job
    import frappe
    from raven_ai_agent.api import ai_settings

    frappe.db.get_single_value = MagicMock(side_effect=RuntimeError(QUERY))
    assert ai_settings.job_may_run() is False


def w_relay_row():
    from raven_ai_agent.api import openai_webhook

    try:
        _raise_answer()
    except RuntimeError as exc:
        openai_webhook._log_relay_failure(exc, "ref-relay")


def w_reporter_row(monkeypatch=None):
    os.environ["RAVEN_BUG_REPORTER"] = "1"
    try:
        from raven_ai_agent.bug_reporter.collector import capture

        try:
            _raise_answer()
        except RuntimeError as exc:
            capture(
                severity="High",
                bot="sales_order_bot",
                intent="agent_v2_llm",
                user=USER,
                query=QUERY,
                exception=exc,
                failure_class="provider_error",
                result_text=ANSWER,
                ref="ref-e5",
            )
    finally:
        os.environ.pop("RAVEN_BUG_REPORTER", None)


def w_reporter_worker_row():
    from raven_ai_agent.bug_reporter import tasks

    def boom(payload):
        _raise_answer()

    tasks._do_publish, old = boom, tasks._do_publish
    try:
        tasks.publish_bug({"fp": "abcd1234", "ref": "ref-e5", "query": QUERY})
    finally:
        tasks._do_publish = old


def w_reporter_alarm_row():
    from raven_ai_agent.bug_reporter import tasks

    tasks._alarm_users, old = (lambda level: []), tasks._alarm_users
    try:
        tasks._emit_alarm(
            {"fingerprint": "abcd1234", "bot": "sales_order_bot", "severity": "High"},
            level=1,
        )
    finally:
        tasks._alarm_users = old


def w_alexa_row():
    # alexa_to_raven imports channel_utils.post_message_to_channel, which
    # channel_utils does not define (the module cannot be imported as it
    # stands); a stand-in lets the row writer be read.
    from raven_ai_agent.api import channel_utils

    if not hasattr(channel_utils, "post_message_to_channel"):
        channel_utils.post_message_to_channel = MagicMock(
            name="post_message_to_channel"
        )
    from raven_ai_agent.api import alexa_to_raven

    alexa_to_raven._log_alexa_request(
        alexa_user_id="amzn1.zq",
        frappe_user=USER,
        text=QUERY,
        intent="AskRavenIntent",
        session_id="s-1",
        channel="raven-alexa",
        status="ok",
    )


def w_webhook_handler_row():  # no message: Frappe used its with-context trace
    from raven_ai_agent.api import raven_webhook_handler

    # TASKS-475d ruling 5: a signed request reaches the body (the signature
    # rules are in test_t475d_r5_guest_signature.py).
    gate = raven_webhook_handler._unsigned_refusal
    raven_webhook_handler._unsigned_refusal = lambda: None
    try:
        out = raven_webhook_handler.handle_webhook(message=QUERY)
    finally:
        raven_webhook_handler._unsigned_refusal = gate
    assert out["success"] is False


def w_workflow_status_row():
    import frappe
    from raven_ai_agent.api.workflows import WorkflowExecutor

    frappe.get_all = MagicMock(side_effect=RuntimeError(f"bad filter {QUERY}"))
    out = WorkflowExecutor(user="Administrator").get_workflow_status(so_name="SO-1")
    assert out["success"] is False


def w_queue_row():
    from raven_ai_agent.api import queue_handlers

    fake = types.ModuleType("raven_ai_agent.api.channel_utils")

    def boom(*a, **kw):
        _raise_answer()

    fake.publish_message_created_event = boom
    old = sys.modules.get(fake.__name__)
    sys.modules[fake.__name__] = fake
    try:
        queue_handlers._send_raven_result("chan-1", QUERY)
    finally:
        if old is None:
            sys.modules.pop(fake.__name__, None)
        else:
            sys.modules[fake.__name__] = old


def w_crm_llm_row():
    from unittest.mock import patch

    from raven_ai_agent.api import ai_settings
    from raven_ai_agent.skills.crm_agent.agents import base

    class Provider:
        default_model = "m"

        def chat(self, **kw):
            _raise_answer()

    # TASKS-493 A10: the CRM agents ask through llm_call.call_llm.
    agent = base.CRMAgentBase.__new__(base.CRMAgentBase)
    agent.agent_name = "lead_enricher"
    with patch.object(ai_settings, "is_enabled", lambda: True), patch.object(
        ai_settings, "load_settings", lambda: {"default_provider": "openai"}
    ), patch("raven_ai_agent.providers.get_provider", lambda n, s: Provider()):
        assert agent.llm(system="sys", user=QUERY) == ""


WRITERS = {
    "provider_row_E5": w_provider_row,
    "settings_row_E4": w_settings_row,
    "job_may_run_row": w_job_may_run_row,
    "relay_row": w_relay_row,
    "reporter_row": w_reporter_row,
    "reporter_worker_row": w_reporter_worker_row,
    "reporter_alarm_row": w_reporter_alarm_row,
    "alexa_row": w_alexa_row,
    "webhook_handler_row": w_webhook_handler_row,
    "workflow_status_row": w_workflow_status_row,
    "queue_row": w_queue_row,
    "crm_llm_row": w_crm_llm_row,
}


@needs_frappe
@pytest.mark.parametrize("name", sorted(WRITERS))
def test_no_row_carries_the_query_or_the_user(ctx, name):
    WRITERS[name]()
    _assert_clean(ctx)


@needs_frappe
def test_one_provider_failure_still_gives_one_row(ctx):
    """E.5: one row per failure, with provider, model, status, ref and class."""
    from raven_ai_agent.api import llm_call

    class Inner:
        default_model = "MiniMax-M1"

        def chat(self, **kw):
            err = RuntimeError(f"provider body {ANSWER} for {QUERY}")
            err.status_code = 500
            raise err

    with pytest.raises(RuntimeError):
        llm_call.LoggedProvider(Inner(), "minimax", ref="ref-one").chat(
            [{"role": "user", "content": QUERY}]
        )
    assert len(ctx.rows.rows) == 1
    row = ctx.rows.rows[0]
    assert row["method"] == "AI provider error (minimax)"
    assert row["error"] == (
        "provider: minimax\nmodel: MiniMax-M1\nstatus: HTTP 500\nref: ref-one\nattempts: 1\nexception: RuntimeError\ncause: other"
    )
    assert ctx.rows.saved == [("insert", True)]
    _assert_clean(ctx)


# ---------------------------------------------------------- the helper --
@needs_frappe
def test_helper_without_a_message_stores_frames_and_class_only(ctx):
    from raven_ai_agent.api import error_rows

    try:
        _raise_answer()
    except RuntimeError:
        error_rows.log_error(title="[x] failed")
    row = ctx.rows.rows[0]
    assert row["method"] == "[x] failed"
    assert row["error"].startswith("Traceback (frames only; no message, no locals):")
    assert row["error"].rstrip().endswith("builtins.RuntimeError")
    assert "_raise_answer" in row["error"]
    _assert_clean(ctx)


@needs_frappe
def test_helper_keeps_frappes_columns_swap_and_deferred_insert(ctx):
    import frappe
    from raven_ai_agent.api import error_rows

    error_rows.log_error("line one\nline two", "the title", "Sales Order", "SO-1")
    frappe.flags.read_only = True
    error_rows.log_error(title="ro", message="m")
    frappe.flags.read_only = False
    error_rows.log_error(title="deferred", message="m", defer_insert=True)
    first = ctx.rows.rows[0]
    assert (first["method"], first["error"]) == ("the title", "line one\nline two")
    assert (first["reference_doctype"], first["reference_name"]) == (
        "Sales Order",
        "SO-1",
    )
    assert first["trace_id"] == "trace-1" and first["doctype"] == "Error Log"
    assert ctx.rows.saved == [("insert", True), ("deferred", None), ("deferred", None)]
    _assert_clean(ctx)


@needs_frappe
@pytest.mark.parametrize("ctx", ["http"], indirect=True)
def test_helper_drops_a_path_that_is_not_a_method_route(ctx):
    import frappe
    from raven_ai_agent.api import error_rows

    frappe.local.request.path = f"/app/raven/{QUERY}"
    error_rows.log_error(title="t", message="m")
    assert json.loads(ctx.rows.rows[0]["metadata"]) == {
        "type": "http_request",
        "method": "POST",
    }


@needs_frappe
@pytest.mark.parametrize("ctx", ["worker"], indirect=True)
def test_helper_keeps_no_job_name_that_is_not_a_dotted_name(ctx):
    import rq
    from raven_ai_agent.api import error_rows

    job = rq.get_current_job()
    job.kwargs["method"] = f"run {QUERY}"
    error_rows.log_error(title="t", message="m")
    assert json.loads(ctx.rows.rows[0]["metadata"]) == {
        "type": "background_job",
        "job_name": "",
    }


@needs_frappe
def test_frappes_own_log_error_would_store_the_query(ctx):
    """The instrument: Frappe's log_error, here, stores what a site stores."""
    import frappe

    frappe.log_error(title="t", message="m")
    meta = ctx.rows.rows[0]["metadata"]
    assert "7731" in meta and "5502" in meta


# ----------------------------------------------------- every call site --
def _production_files():
    for dirpath, dirnames, filenames in os.walk(PKG):
        dirnames[:] = [d for d in dirnames if d not in ("tests", "__pycache__")]
        for f in filenames:
            if f.endswith(".py") and not f.startswith("test_"):
                yield os.path.join(dirpath, f)


def _row_calls():
    """(file, line, call, enclosing except-handler names) for every row write."""
    out = []
    for path in _production_files():
        tree = ast.parse(open(path, encoding="utf-8").read())

        def walk(node, handlers):
            if isinstance(node, ast.ExceptHandler) and node.name:
                handlers = handlers + (node.name,)
            if (
                isinstance(node, ast.Call)
                and getattr(node.func, "attr", None) == "log_error"
            ):
                out.append((os.path.relpath(path, ROOT), node.lineno, node, handlers))
            for child in ast.iter_child_nodes(node):
                walk(child, handlers)

        walk(tree, ())
    return out


PATCHES = os.path.join("raven_ai_agent", "patches") + os.sep


def test_every_row_goes_through_the_helper():
    """Only the migrate-time patch rows (no request, no job, no user text)
    may call frappe.log_error; every other row goes through error_rows."""
    calls = _row_calls()
    assert len(calls) >= 55
    direct = [
        f"{f}:{line}"
        for f, line, call, _ in calls
        if not (
            isinstance(call.func.value, ast.Name) and call.func.value.id == "error_rows"
        )
        and not f.startswith(PATCHES)
    ]
    assert direct == []
    assert [f for f, *_ in calls if f.startswith(PATCHES)] == [
        os.path.join("raven_ai_agent", "patches", "v0_2", "register_crm_agent.py")
    ] * 3


def _uncovered(arg, name):
    """Uses of the handler's exception other than safe_trace(e) and type(e)."""
    covered = set()
    for n in ast.walk(arg):
        if isinstance(n, ast.Call) and (
            getattr(n.func, "attr", None) == "safe_trace"
            or (isinstance(n.func, ast.Name) and n.func.id == "type")
        ):
            covered.update(id(x) for x in ast.walk(n))
    return [
        n
        for n in ast.walk(arg)
        if isinstance(n, ast.Name) and n.id == name and id(n) not in covered
    ]


def test_no_row_takes_an_exception_message_or_a_full_traceback():
    bad = []
    for f, line, call, handlers in _row_calls():
        if f.startswith(PATCHES):
            continue
        for arg in list(call.args) + [k.value for k in call.keywords]:
            text = ast.unparse(arg)
            if (
                "get_traceback" in text
                or "format_exc" in text
                or "format_exception" in text
            ):
                bad.append(f"{f}:{line} {text}")
            for name in handlers:
                if _uncovered(arg, name):
                    bad.append(f"{f}:{line} {text}")
    assert bad == []


def test_the_alexa_fallback_row_names_no_text_and_no_user():
    src = open(os.path.join(PKG, "api", "alexa_to_raven.py"), encoding="utf-8").read()
    tree = ast.parse(src)
    for f, line, call, _ in _row_calls():
        if f.endswith("alexa_to_raven.py"):
            text = ast.unparse(call)
            assert (
                "text" not in text.replace("Text", "") and "frappe_user" not in text
            ), text
    assert tree is not None
