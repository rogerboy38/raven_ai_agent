"""TASKS-501 A6: VM3's minors on 7fb1a0e1 (REPLY-TASKS-498).

- minor 1: the log detector classifies Error Log rows (``log_error``,
  ``error_rows.log_error``, ``frappe.log_error``), and the two name-shaped
  routes VM3 showed (the scanner's ``SO-`` name, the router's ``QTN-``
  name) hold a document name to its real shape: words a user joins with
  hyphens after the prefix reach no log line;
- minor 2: ``handle_webhook`` decides through ``hmac.compare_digest``;
- minor 4: our own name-lookup timeout and at most two addresses inside an
  episode; the worst case of one web request is under the web limit with
  three name servers at the resolver's defaults;
- minor 5: ``BudgetSpent`` has its own status and cause word and is not
  retried;
- note 2: the operator-tools docstring;
- note 3: the two duplicate BOM permission checks are each pinned in their
  own layer (``tests/test_t501_a6_duplicate_checks.py``).

DB-free; every name lookup is a fake; no socket is opened.
"""

import ast
import os
import re
import socket
import threading
import time
from unittest.mock import MagicMock

import pytest

import t493_log_allowlist as allow
from test_t475d_r5_guest_signature import BODY, UNSIGNED, fw  # noqa: F401

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "raven_ai_agent")


# ---------------------------------------------------------------- minor 1 --
ERROR_ROW_POSITIVES = [
    'frappe.log_error(message=frappe.get_traceback(), title="x")',
    "frappe.log_error(frappe.get_traceback())",
    'error_rows.log_error(title=f"not found: {query}")',
    'error_rows.log_error(title="x", message=f"Sales Order {supplier_name} not found")',
    'log_error(f"{text}")',
    'frappe.log_error("t", str(e))',
    'error_rows.log_error(title="x", message=f"{e}")',
    'error_rows.log_error(title="x", reference_name=customer_name)',
    'self.rows.log_error(title=f"{content}")',
]
ERROR_ROW_NEGATIVES = [
    'error_rows.log_error(title="fixed")',
    'error_rows.log_error(title="x", message=f"ref: {ref}\\n{error_rows.safe_trace(e)}")',
    'error_rows.log_error(title=f"[x] {so_name}", message=f"ref: {ref}\\nexception: {type(e).__name__}")',
    'frappe.log_error(title=_("PDF Processing Error"))',
    'error_rows.log_error(title="x", message=f"cause: {retry.classify_cause(exc)}")',
    'error_rows.log_error(title="x", message=f"field: {exc.where}\\nexception: {exc.cause_class}")',
    'log_error(title="x", message=f"doc: {log_id(doc_name)}")',
]


@pytest.mark.parametrize("src", ERROR_ROW_POSITIVES)
def test_an_error_log_row_with_unsafe_text_is_a_finding(src):
    assert allow.findings("x.py", ast.parse(src)), src


@pytest.mark.parametrize("src", ERROR_ROW_NEGATIVES)
def test_an_error_log_row_of_safe_forms_passes(src):
    assert allow.findings("x.py", ast.parse(src)) == [], src


def test_error_log_calls_are_classified():
    for src in (
        'frappe.log_error("x")',
        'error_rows.log_error(title="x")',
        'log_error("x")',
    ):
        call = ast.parse(src).body[0].value
        assert allow.classify(call) == "error_row", src


def test_the_waived_lines_are_the_bug_reporters_error_rows():
    assert set(allow.WAIVED) == {
        "bug_reporter/collector.py:194",
        "bug_reporter/tasks.py:340",
    }
    for where in allow.WAIVED:
        rel, line = where.rsplit(":", 1)
        src = open(os.path.join(PKG, rel), encoding="utf-8").read().splitlines()
        assert "log_error(" in src[int(line) - 1], where


def test_the_package_has_no_unsafe_error_log_row():
    findings = allow.scan_package(PKG)
    assert findings == []


@pytest.mark.parametrize(
    "name,shape",
    [
        ("SO-ANY-WORDS-A-USER-TYPES", "-"),
        ("SO-00752-LEGOSAN", "SO-00752"),
        ("SO-00752", "SO-00752"),
        ("sal-qtn-2024-00783", "SAL-QTN-2024-00783"),
        ("SAL-QTN-2024-00783-1", "SAL-QTN-2024-00783-1"),
        ("MFG-WO-00012", "MFG-WO-00012"),
        ("QTN-ANY-WORDS", "-"),
        ("", "-"),
        (None, "-"),
        ("plain words", "-"),
    ],
)
def test_log_id_keeps_the_series_and_numbers_only(name, shape):
    from raven_ai_agent.api.app_log import log_id

    assert log_id(name) == shape


def test_the_scanners_log_line_carries_the_name_shape_only():
    src = open(
        os.path.join(PKG, "skills", "data_quality_scanner", "skill.py"),
        encoding="utf-8",
    ).read()
    lines = [line for line in src.splitlines() if "Extracted doc_name" in line]
    assert len(lines) == 1 and "log_id(doc_name)" in lines[0]


def _qtn_regex():
    src = open(os.path.join(PKG, "api", "command_router.py"), encoding="utf-8").read()
    for node in ast.walk(ast.parse(src)):
        # combined with TASKS-501 A1/A4: the quotation name of the workflow
        # grammar (``WorkflowMixin._QTN``)
        if (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "_QTN" for t in node.targets)
            and isinstance(node.value, ast.Constant)
        ):
            return node.value.value
    raise AssertionError("_QTN not found")


@pytest.mark.parametrize(
    "text,found",
    [
        ("submit quotation SAL-QTN-2024-00783", "SAL-QTN-2024-00783"),
        ("quotation SAL-QTN-2024-00783-1 to sales order", "SAL-QTN-2024-00783-1"),
        ("submit quotation QTN-00752", "QTN-00752"),
        ("submit quotation QTN-ANY-WORDS-A-USER-TYPES", None),
        ("submit quotation SAL-QTN-WORDS-TYPED-HERE", None),
        (
            "submit quotation SAL-QTN-2024-00783-WORDS",
            "SAL-QTN-2024-00783",
        ),  # the words stay out
    ],
)
def test_the_routers_quotation_name_has_its_real_shape(text, found):
    m = re.search(_qtn_regex(), text, re.IGNORECASE)
    assert (m.group(1) if m else None) == found


# ---------------------------------------------------------------- minor 2 --
def test_handle_webhook_decides_through_compare_digest(fw, monkeypatch):  # noqa: F811
    import hmac

    from raven_ai_agent.api import raven_webhook_handler, x_signature

    fw._r5["conf"]["raven_handle_webhook_secret"] = "own-key-501"
    good = hmac.new(b"own-key-501", BODY, "sha256").hexdigest()
    fw._r5["headers"]["X-Signature"] = good
    spy = MagicMock(side_effect=hmac.compare_digest)
    monkeypatch.setattr(x_signature.hmac, "compare_digest", spy)
    assert raven_webhook_handler.handle_webhook() == {
        "success": True,
        "message": "Webhook processed",
    }
    assert spy.call_count == 1
    given, computed = spy.call_args[0]
    assert given == good.encode() and computed == good.encode()

    # the compare alone decides: a valid signature refused by it is a 401
    monkeypatch.setattr(
        x_signature.hmac, "compare_digest", MagicMock(return_value=False)
    )
    assert raven_webhook_handler.handle_webhook() == UNSIGNED
    assert fw.local.response["http_status_code"] == 401


def test_x_signature_has_no_plain_equality():
    src = open(os.path.join(PKG, "api", "x_signature.py"), encoding="utf-8").read()
    fn = next(
        n
        for n in ast.walk(ast.parse(src))
        if isinstance(n, ast.FunctionDef) and n.name == "x_signature_ok"
    )
    for node in ast.walk(fn):
        if isinstance(node, ast.Compare):
            assert not any(
                isinstance(op, (ast.Eq, ast.NotEq, ast.Is, ast.IsNot))
                for op in node.ops
            ), ast.unparse(node)


# ---------------------------------------------------------------- minor 5 --
def test_budget_spent_is_not_a_timeout_and_not_retried():
    from raven_ai_agent.api import llm_call, retry

    exc = retry.BudgetSpent("no room")
    assert not isinstance(exc, TimeoutError)
    assert retry.is_retryable(exc) is False
    assert retry.classify_cause(exc) == "budget"
    assert "budget" in retry.CAUSES
    assert llm_call.classify(exc) == "budget spent"
    wrapped = RuntimeError("x")
    wrapped.__cause__ = exc
    assert retry.is_retryable(wrapped) is False
    assert retry.classify_cause(wrapped) == "budget"


def test_budget_spent_inside_a_call_gets_one_attempt():
    from raven_ai_agent.api import retry

    n = {"k": 0}

    def fn(attempt):
        n["k"] += 1
        raise retry.BudgetSpent("x")

    with retry.episode(budget=100, sleep=lambda s: None):
        with pytest.raises(retry.BudgetSpent):
            retry.call(fn, retries=3)
    assert n["k"] == 1


def test_the_error_row_of_budget_spent_says_budget(monkeypatch):
    from raven_ai_agent.api import error_rows, llm_call, retry

    rows = MagicMock()
    monkeypatch.setattr(error_rows, "log_error", rows)
    status = llm_call.log_provider_error(
        "minimax", "m", retry.BudgetSpent("x"), "ref501"
    )
    assert status == "budget spent"
    msg = rows.call_args.kwargs["message"]
    assert (
        "status: budget spent" in msg
        and "cause: budget" in msg
        and "timeout" not in msg
    )


# ---------------------------------------------------------------- minor 4 --
ADDR = [
    (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.%d" % i, 443))
    for i in range(1, 5)
]


def test_a_lookup_that_answers_late_is_cut_at_our_timeout():
    from raven_ai_agent.api import retry

    release = threading.Event()

    def slow(*a, **k):
        release.wait(5)
        return ADDR

    t0 = time.monotonic()
    with pytest.raises(retry.LookupTimedOut) as info:
        retry.bounded_lookup(slow, ("provider.invalid", 443), {}, timeout=0.2)
    took = time.monotonic() - t0
    release.set()
    assert 0.15 <= took < 2.0
    assert isinstance(info.value, socket.gaierror)
    assert retry.classify_cause(info.value) == "dns"
    assert retry.is_retryable(info.value) is True


def test_a_lookup_answers_at_most_two_addresses():
    from raven_ai_agent.api import retry

    out = retry.bounded_lookup(lambda *a, **k: ADDR, ("provider.invalid", 443), {})
    assert out == ADDR[: retry.MAX_ADDRESSES] and retry.MAX_ADDRESSES == 2


def test_a_lookup_failure_is_handed_back_as_it_is():
    from raven_ai_agent.api import retry

    def fail(*a, **k):
        raise socket.gaierror(socket.EAI_NONAME, "x")

    with pytest.raises(socket.gaierror) as info:
        retry.bounded_lookup(fail, ("provider.invalid", 443), {})
    assert not isinstance(info.value, retry.LookupTimedOut)


def test_the_bound_applies_inside_an_episode_only(monkeypatch):
    from raven_ai_agent.api import retry

    plain = MagicMock(return_value=ADDR)
    monkeypatch.setattr(retry, "_PLAIN_GETADDRINFO", plain)
    assert (
        retry.bounded_getaddrinfo("provider.invalid", 443) == ADDR
    )  # outside: unchanged
    with retry.episode(budget=50):
        assert retry.bounded_getaddrinfo("provider.invalid", 443) == ADDR[:2]
    assert plain.call_count == 2


def test_install_replaces_only_the_lookup_found_at_import(monkeypatch):
    from raven_ai_agent.api import retry

    plain = MagicMock(name="plain")
    monkeypatch.setattr(retry, "_PLAIN_GETADDRINFO", plain)
    monkeypatch.setattr(socket, "getaddrinfo", plain)
    assert retry.install_lookup_bound() is True
    assert socket.getaddrinfo is retry.bounded_getaddrinfo
    assert retry.install_lookup_bound() is True  # idempotent
    fake = MagicMock(name="a test's fake")
    monkeypatch.setattr(socket, "getaddrinfo", fake)
    assert retry.install_lookup_bound() is False
    assert socket.getaddrinfo is fake


def test_call_installs_the_bound(monkeypatch):
    from raven_ai_agent.api import retry

    plain = MagicMock(name="plain")
    monkeypatch.setattr(retry, "_PLAIN_GETADDRINFO", plain)
    monkeypatch.setattr(socket, "getaddrinfo", plain)
    retry.call(lambda attempt: "ok", retries=0)
    assert socket.getaddrinfo is retry.bounded_getaddrinfo


def test_the_worst_case_is_under_the_web_limit_with_three_name_servers():
    from raven_ai_agent.api import retry

    resolver_alone = (
        retry.RESOLVER_TIMEOUT * retry.RESOLVER_ATTEMPTS * retry.RESOLVER_SERVERS
    )
    assert resolver_alone == 30.0 and retry.RESOLVER_SERVERS == 3
    assert retry.LOOKUP_TIMEOUT < resolver_alone
    worst = (
        retry.REQUEST_BUDGET
        + retry.LOOKUP_TIMEOUT
        + (retry.MAX_ADDRESSES + 1) * retry.CONNECT_TIMEOUT
    )
    assert worst == retry.WORST_CASE == 115.0 < retry.WEB_LIMIT == 120.0
    without = (
        retry.REQUEST_BUDGET
        + resolver_alone
        + (retry.MAX_ADDRESSES + 1) * retry.CONNECT_TIMEOUT
    )
    assert without > retry.WEB_LIMIT
    doc = retry.__doc__
    assert (
        "115 s" in doc and "name lookup" in doc and "addresses" in doc and "TLS" in doc
    )


# ---------------------------------------------------------------- note 2 --
def test_the_operator_tools_comment_says_what_imports_them():
    src = open(
        os.path.join(ROOT, "tests", "t493_log_allowlist.py"), encoding="utf-8"
    ).read()
    assert "not imported by any other module of the package" not in src
    init = open(os.path.join(PKG, "cli", "__init__.py"), encoding="utf-8").read()
    imported = {
        rel
        for rel in allow.OPERATOR_TOOLS
        if rel.startswith("cli/") and "raven_ai_agent.cli." + rel[4:-3] in init
    }
    assert imported == {
        "cli/so_lifecycle_scenario.py",
        "cli/load_test_multi_agent.py",
        "cli/capture_golden_transcripts.py",
    }
    for rel in imported:
        assert os.path.basename(rel)[:-3] in src


def test_budget_spent_over_a_timeout_is_still_not_retried():
    """The whole chain is read: a BudgetSpent raised from a timeout is not
    a timeout to retry."""
    from raven_ai_agent.api import retry

    try:
        try:
            raise TimeoutError("first")
        except TimeoutError as inner:
            raise retry.BudgetSpent("spent") from inner
    except retry.BudgetSpent as exc:
        assert retry.is_retryable(exc) is False
        assert retry.classify_cause(exc) == "budget"
