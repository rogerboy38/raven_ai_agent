"""TASKS-490 A9, VM3 479 m2: after the role check, a missing document and a
refused one answer alike wherever a whitelisted function takes a name from
the caller (the functions of REPLY-475d point 1), through ``agent_role.may``.

The ``fl`` fixture of tests/test_t475d_r3_same_answer.py fakes Frappe's
throw / msgprint / has_permission (a missing name throws "not found" and
queues it, as ``Document.load_from_db`` does). For each function the answer
for a missing name and for a refused one is compared whole: the raised 403
(status, class, sentence, ``_server_messages``) or the returned value, and
the messages queued. Nothing past the check runs. DB-free; no network.
"""

import json
from unittest.mock import MagicMock

import pytest
from test_t475d_r3_same_answer import _fresh_body, fl  # noqa: F401

import test_t475d_r3_same_answer as base

HIDDEN = {
    ("Sales Invoice", "SI-HIDDEN"),
    ("BOM Creator", "BC-HIDDEN"),
    ("Quotation", "SAL-QTN-HIDDEN"),
    ("Sales Order", "SAL-ORD-HIDDEN"),
    ("Account", "ACC-HIDDEN"),
}


@pytest.fixture()
def fx(fl, monkeypatch):  # noqa: F811
    import sys

    monkeypatch.setattr(base, "EXISTING", base.EXISTING | HIDDEN)
    # a DocType-level question (no doc) is allowed; per document as the fake
    per_doc = fl.has_permission.side_effect
    fl.has_permission.side_effect = lambda doctype=None, ptype="read", doc=None, **kw: (
        True if doc is None else per_doc(doctype, ptype, doc, **kw)
    )
    # the upload modules import these names from frappe.utils
    monkeypatch.setitem(sys.modules, "frappe.utils", MagicMock(name="frappe.utils"))
    fl.get_doc = MagicMock(name="get_doc", side_effect=AssertionError("loaded"))
    fl.db.get_value = MagicMock(name="get_value")
    fl.db.exists = MagicMock(name="exists", side_effect=AssertionError("exists asked"))
    fl.session = MagicMock(user="agent-user")
    fl.local.site = "site.invalid"
    return fl


def _answer(fk, fn, *args):
    """What the caller gets: a raised refusal or the returned value, and the
    messages queued."""
    fk.local.message_log = []
    try:
        out = fn(*args)
    except Exception as exc:
        out = ("raised", type(exc).__name__, str(exc))
    return out, list(fk.local.message_log)


def _alike(fk, fn, hidden, missing="NOPE-404", *rest):
    a = _answer(fk, fn, hidden, *rest)
    b = _answer(fk, fn, missing, *rest)
    assert a == b, (a, b)
    blob = json.dumps(a, default=str)
    assert "not found" not in blob and missing not in blob
    return a


class TestRaising:
    @pytest.mark.parametrize(
        "module,fn,doctype,hidden",
        [
            (
                "api.sales_order_upload",
                "upload_customer_po",
                "Sales Order",
                "SAL-ORD-HIDDEN",
            ),
            (
                "api.sales_invoice_upload",
                "upload_pedimento",
                "Sales Invoice",
                "SI-HIDDEN",
            ),
            (
                "agents.bom_creator_agent",
                "validate_bom_creator",
                "BOM Creator",
                "BC-HIDDEN",
            ),
            (
                "agents.bom_creator_agent",
                "submit_bom_creator",
                "BOM Creator",
                "BC-HIDDEN",
            ),
        ],
    )
    def test_missing_and_refused_alike(self, fx, module, fn, doctype, hidden):
        import importlib

        f = getattr(importlib.import_module(f"raven_ai_agent.{module}"), fn)
        refused = _fresh_body(fx, f, hidden)
        missing = _fresh_body(fx, f, "NOPE-404")
        assert refused == missing
        assert (
            refused["exc_type"] == "PermissionError" and refused["http_status"] == 403
        )
        assert doctype in refused["exception"]
        assert "not found" not in json.dumps(missing)

    @pytest.mark.parametrize("fn", ["fix_invoice_debit_to", "repost_invoice_gl"])
    def test_invoice_fixers(self, fx, fn):
        from raven_ai_agent.api import account_utils

        fx.get_roles = MagicMock(return_value=["Accounts Manager"])
        f = getattr(account_utils, fn)
        args = ("ACC-1",) if fn == "fix_invoice_debit_to" else ()
        refused = _fresh_body(fx, f, "SI-HIDDEN", *args)
        missing = _fresh_body(fx, f, "NOPE-404", *args)
        assert refused == missing and refused["exc_type"] == "PermissionError"

    def test_an_empty_name_answers_alike_too(self, fx):
        from raven_ai_agent.api import sales_order_upload

        assert _fresh_body(
            fx, sales_order_upload.upload_customer_po, ""
        ) == _fresh_body(fx, sales_order_upload.upload_customer_po, "SAL-ORD-HIDDEN")


class TestReturning:
    def test_get_document_details(self, fx):
        from raven_ai_agent.api import raven_v2_functions as v2

        out, msgs = _alike(
            fx, lambda n: v2.get_document_details("Sales Order", n), "SAL-ORD-HIDDEN"
        )
        assert json.loads(out)["success"] is False and msgs == []
        assert not fx.get_doc.called

    def test_submit_bom_creator_v2(self, fx):
        from raven_ai_agent.api import raven_v2_functions as v2

        out, msgs = _alike(fx, v2.submit_bom_creator, "BC-HIDDEN")
        assert "submit" in json.loads(out)["error"] and msgs == []

    @pytest.mark.parametrize(
        "action,hidden",
        [
            ("workflow_status", "SAL-QTN-HIDDEN"),
            ("workflow_status", "SAL-ORD-HIDDEN"),
            ("submit_quotation", "SAL-QTN-HIDDEN"),
            ("create_sales_order", "SAL-QTN-HIDDEN"),
            ("submit_sales_order", "SAL-ORD-HIDDEN"),
            ("create_work_orders", "SAL-ORD-HIDDEN"),
            ("create_delivery_note", "SAL-ORD-HIDDEN"),
        ],
    )
    def test_execute_workflow(self, fx, monkeypatch, action, hidden):
        import sys
        import types

        from raven_ai_agent.api import raven_v2_functions as v2

        executor = MagicMock(side_effect=AssertionError("the action ran"))
        monkeypatch.setitem(
            sys.modules,
            "raven_ai_agent.api.workflows",
            types.SimpleNamespace(WorkflowExecutor=lambda user: executor),
        )
        missing = hidden.rsplit("-", 1)[0] + "-NOPE"
        a = _answer(fx, lambda n: v2.execute_workflow(action, n), hidden)
        b = _answer(fx, lambda n: v2.execute_workflow(action, n), missing)
        assert a == b and json.loads(a[0])["success"] is False
        assert not executor.mock_calls

    def test_the_debit_to_account_too(self, fx):
        """An Account the caller may not read answers like a missing one."""
        from raven_ai_agent.api import account_utils

        fx.get_roles = MagicMock(return_value=["Accounts Manager"])
        base.ALLOWED.add(("Sales Invoice", "SI-OK"))
        base.EXISTING.add(("Sales Invoice", "SI-OK"))
        try:
            fx.db.count = MagicMock(return_value=0)

            def get_value(doctype, name, fields, as_dict=False):
                if doctype == "Sales Invoice":
                    return MagicMock(docstatus=1, debit_to="OLD")
                if name == "ACC-HIDDEN":
                    return MagicMock(
                        is_group=0, account_type="Receivable", account_currency="X"
                    )
                return None

            fx.db.get_value = MagicMock(side_effect=get_value)
            fx.db.sql = MagicMock(side_effect=AssertionError("updated"))
            a = account_utils.fix_invoice_debit_to("SI-OK", "ACC-HIDDEN")
            b = account_utils.fix_invoice_debit_to("SI-OK", "ACC-NOPE")
            assert a["success"] is False and b["success"] is False
            assert a["error"].replace("ACC-HIDDEN", "X") == b["error"].replace(
                "ACC-NOPE", "X"
            )
        finally:
            base.ALLOWED.discard(("Sales Invoice", "SI-OK"))
            base.EXISTING.discard(("Sales Invoice", "SI-OK"))


def test_allowed_documents_still_pass_the_check(fx):
    from raven_ai_agent.api import agent_role

    assert agent_role.may("Sales Order", "SO-1", "read") is True
    assert (
        agent_role.may("Sales Order", "SO-1", "submit") is False
    )  # the fake allows read/write
