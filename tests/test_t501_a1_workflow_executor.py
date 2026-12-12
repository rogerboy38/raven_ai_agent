"""TASKS-501 A1 (VM3 major 1): the chat workflow executor.

``api/command_router.py`` builds a ``WorkflowExecutor`` (``api/workflows.py``)
that makes a Sales Order from a Quotation, Delivery Notes, Sales Invoices and
Work Orders, and submits Quotations, Sales Orders and Delivery Notes. Each
method now checks the author's read on its source before loading it (missing
and refused alike) and the right on the document it writes right before the
write; nothing is inserted with ``ignore_permissions``; a submit asks the
submit right. Inside chat, a write needs a confirmed command
(``chat_guard``), and the router only acts on whole commands of its grammar.

Also the shared layer itself (``api/chat_guard.py``): the pending entry is
tied to author, channel and route, expires, is consumed once and holds the
canonical command, not the message.

DB-free (tests/conftest.py fakes frappe; tests/t501_fakes.py); no network.
"""

import json
import time
from unittest.mock import MagicMock

import pytest

from t501_fakes import AUTHOR, OTHER, FakeDoc, World, fake_module

QTN = "SAL-QTN-2026-00001"
SO = "SAL-ORD-2026-00001"


@pytest.fixture()
def w(monkeypatch):
    world = World(monkeypatch)
    world.add("Quotation", QTN, docstatus=1)
    world.add("Sales Order", SO, docstatus=1, customer="CUST-1", items=[], company="CO")
    made = {}

    def make_sales_order(name):
        made["so"] = FakeDoc(world, "Sales Order", None, payment_schedule=[])
        return made["so"]

    def make_delivery_note(name):
        made["dn"] = FakeDoc(world, "Delivery Note", None, items=[])
        return made["dn"]

    def make_sales_invoice(name):
        made["si"] = FakeDoc(world, "Sales Invoice", None, items=[])
        return made["si"]

    fake_module(monkeypatch, "erpnext.selling.doctype.quotation.quotation", make_sales_order=make_sales_order)
    fake_module(monkeypatch, "erpnext.selling.doctype.sales_order.sales_order",
                make_delivery_note=make_delivery_note, make_sales_invoice=make_sales_invoice)
    fake_module(monkeypatch, "raven_ai_agent.api.truth_hierarchy",
                check_existing_dn=lambda *a, **k: None, check_existing_si=lambda *a, **k: None)
    from raven_ai_agent.api import workflows

    monkeypatch.setattr(workflows, "_preflight_delivery_check", lambda so: {"warnings": [], "blockers": []})
    monkeypatch.setattr(workflows, "_auto_assign_batches", lambda dn: {"assigned": 0, "issues": []})
    monkeypatch.setattr(workflows, "_resolve_mx_cfdi_fields", lambda *a, **k: {
        "mx_payment_option": "PUE", "mx_cfdi_use": "G03", "mode_of_payment": "x"})
    monkeypatch.setattr(workflows, "create_work_orders_from_sales_order_with_tds",
                        lambda so: {"success": False})
    monkeypatch.setattr(workflows, "get_default_bom_for_item", lambda item: "BOM-1")
    monkeypatch.setattr(workflows, "get_default_fg_warehouse", lambda: "FG")
    monkeypatch.setattr(workflows, "get_default_wip_warehouse", lambda: "WIP")
    world.made = made
    return world


def _ex():
    from raven_ai_agent.api.workflows import WorkflowExecutor

    return WorkflowExecutor(user=AUTHOR)


def _sentence(ptype, doctype):
    from raven_ai_agent.api import chat_guard

    return chat_guard._SENTENCES[ptype].format(doctype=doctype)


# ------------------------------------------------------------ executor ----

CASES = [
    # method, args, source doctype, source name
    ("submit_quotation", (QTN,), "Quotation", QTN),
    ("create_sales_order_from_quotation", (QTN,), "Quotation", QTN),
    ("submit_sales_order", (SO,), "Sales Order", SO),
    ("create_delivery_note_from_sales_order", (SO,), "Sales Order", SO),
    ("create_invoice_from_sales_order", (SO,), "Sales Order", SO),
    ("create_work_orders_from_sales_order", (SO,), "Sales Order", SO),
]


@pytest.mark.parametrize("method,args,doctype,name", CASES)
@pytest.mark.parametrize("missing", [False, True])
def test_no_read_on_the_source_refuses_alike_and_loads_nothing(w, method, args, doctype, name, missing):
    if missing:
        w.existing.discard((doctype, name))
    out = getattr(_ex(), method)(*args, confirm=True)
    assert out["success"] is False
    assert out["error"] == _sentence("read", doctype)
    assert w.loaded == [] and w.writes == []
    assert w.local.message_log == []  # the "not found" queued by the check is gone


def test_sales_order_from_quotation_needs_create_and_inserts_with_permissions_on(w):
    w.allow("Quotation", "read", QTN)
    out = _ex().create_sales_order_from_quotation(QTN, confirm=True)
    assert out == {"success": False, "error": _sentence("create", "Sales Order")}
    assert w.writes == []
    w.allow("Sales Order", "create")
    out = _ex().create_sales_order_from_quotation(QTN, confirm=True)
    assert out["success"] is True
    assert w.writes == [("insert", "Sales Order", out["name"], {})]


def test_submit_quotation_asks_submit(w):
    w.add("Quotation", QTN, docstatus=0)
    w.allow("Quotation", "read", QTN)
    out = _ex().submit_quotation(QTN, confirm=True)
    assert out == {"success": False, "error": _sentence("submit", "Quotation")}
    w.allow("Quotation", "submit", QTN)
    assert _ex().submit_quotation(QTN, confirm=True)["success"] is True
    assert w.writes == [("submit", "Quotation", QTN, {})]


def test_submit_sales_order_asks_submit_before_any_address_fix(w):
    w.add("Sales Order", SO, docstatus=0, customer="C", customer_address="GONE")
    w.allow("Sales Order", "read", SO)
    out = _ex().submit_sales_order(SO, confirm=True)
    assert out == {"success": False, "error": _sentence("submit", "Sales Order")}
    assert w.writes == []


def test_address_fix_on_an_existing_document_needs_write_and_saves_with_permissions_on(w):
    w.add("Sales Order", SO, docstatus=0, customer="C", customer_address="GONE")
    w.allow("Sales Order", "read", SO)
    w.allow("Sales Order", "submit", SO)
    w.frappe.get_all.return_value = []
    out = _ex().submit_sales_order(SO, confirm=True)
    assert out == {"success": False, "error": _sentence("write", "Sales Order")}
    assert w.writes == []
    w.allow("Sales Order", "write", SO)
    assert _ex().submit_sales_order(SO, confirm=True)["success"] is True
    assert w.writes == [("save", "Sales Order", SO, {}), ("submit", "Sales Order", SO, {})]


def test_address_fix_on_a_new_document_does_not_insert_it(w):
    from raven_ai_agent.api.workflows import WorkflowExecutor

    doc = FakeDoc(w, "Sales Invoice", None)
    WorkflowExecutor._save_fixed_address(doc)
    assert w.writes == []


def test_delivery_note_asks_create_then_submit(w):
    w.allow("Sales Order", "read", SO)
    out = _ex().create_delivery_note_from_sales_order(SO, confirm=True)
    assert out["error"] == _sentence("create", "Delivery Note") and w.writes == []
    w.allow("Delivery Note", "create")
    out = _ex().create_delivery_note_from_sales_order(SO, confirm=True)
    # created, but its submit was refused: the note stays a draft
    assert [a for a, *_ in w.writes] == ["insert"]
    assert w.writes[0][3] == {}
    assert "Draft" in out["message"]


def test_invoice_from_sales_order_asks_create_and_never_ignores_permissions(w):
    w.allow("Sales Order", "read", SO)
    out = _ex().create_invoice_from_sales_order(SO, confirm=True)
    assert out["error"] == _sentence("create", "Sales Invoice") and w.writes == []
    w.allow("Sales Invoice", "create")
    out = _ex().create_invoice_from_sales_order(SO, confirm=True)
    assert out["success"] is True
    assert w.writes == [("insert", "Sales Invoice", out["name"], {})]


def test_invoice_from_sales_order_submits_a_draft_note_only_with_its_submit_right(w):
    w.allow("Sales Order", "read", SO)
    w.allow("Sales Invoice", "create")
    w.add("Delivery Note", "DN-1", docstatus=0)
    w.frappe.get_all.return_value = [type("R", (), {"parent": "DN-1"})()]
    out = _ex().create_invoice_from_sales_order(SO, confirm=True)
    assert out["error"] == _sentence("read", "Delivery Note") and w.writes == []
    w.allow("Delivery Note", "read", "DN-1")
    out = _ex().create_invoice_from_sales_order(SO, confirm=True)
    assert out["error"] == _sentence("submit", "Delivery Note") and w.writes == []


def test_work_orders_ask_read_on_the_bom_and_create(w):
    w.add("Sales Order", SO, docstatus=1, company="CO",
          items=[type("I", (), {"item_code": "ITEM-1", "qty": 2})()])
    w.allow("Sales Order", "read", SO)
    out = _ex().create_work_orders_from_sales_order(SO, confirm=True)
    assert out["error"] == _sentence("read", "BOM") and w.writes == []
    w.allow("BOM", "read", "BOM-1")
    out = _ex().create_work_orders_from_sales_order(SO, confirm=True)
    assert out["error"] == _sentence("create", "Work Order") and w.writes == []
    w.allow("Work Order", "create")
    out = _ex().create_work_orders_from_sales_order(SO, confirm=True)
    assert out["success"] is True
    assert [(a, d, k) for a, d, _, k in w.writes] == [("insert", "Work Order", {})]


def test_tds_work_order_asks_create_with_permissions_on(w, monkeypatch):
    from raven_ai_agent.api import tds_resolver

    monkeypatch.setattr(tds_resolver, "resolve_tds_bom", lambda *a, **k: {
        "success": True, "production_item": "P-1", "bom": "BOM-1"})
    fake_module(monkeypatch, "raven_ai_agent.api.bom_helpers",
                get_default_fg_warehouse=lambda: "FG", get_default_wip_warehouse=lambda: "WIP")
    w.allow("BOM", "read", "BOM-1")
    out = tds_resolver.create_work_order_from_tds("S-1", 1)
    assert out["success"] is False and w.writes == []
    w.allow("Work Order", "create")
    out = tds_resolver.create_work_order_from_tds("S-1", 1)
    assert out["success"] is True
    assert [(a, d, k) for a, d, _, k in w.writes] == [("insert", "Work Order", {})]


def test_the_author_is_asked_not_the_session_user(w):
    from raven_ai_agent.api import chat_guard

    w.frappe.session.user = OTHER
    w.allow("Quotation", "read", QTN)
    with chat_guard.chat_scope(AUTHOR, "CH-1", "bot"):
        chat_guard.require("Quotation", "read", QTN)
    assert w.checks[-1] == ("Quotation", "read", QTN, AUTHOR)


def test_inside_chat_a_write_without_a_confirmed_command_is_refused(w):
    from raven_ai_agent.api import chat_guard

    w.allow("Quotation", "read", QTN)
    w.allow("Sales Order", "create")
    with chat_guard.chat_scope(AUTHOR, "CH-1", "bot"):
        out = _ex().create_sales_order_from_quotation(QTN, confirm=True)
    assert out == {"success": False, "error": chat_guard.NOT_CONFIRMED}
    assert w.writes == []


def test_no_ignore_permissions_left_in_the_executor():
    import inspect

    from raven_ai_agent.api import workflows

    src = inspect.getsource(workflows.WorkflowExecutor)
    assert "ignore_permissions" not in src


# -------------------------------------------------------------- router ----

class _Router:
    def __init__(self):
        from raven_ai_agent.api.command_router import CommandRouterMixin

        self.__class__ = type("R", (CommandRouterMixin,), {})
        self.user = AUTHOR
        for h in ("manufacturing", "bom", "web_search", "sales", "quotation", "quality", "analytics"):
            setattr(self, f"_handle_{h}_commands", MagicMock(return_value=None))


def _route(text, channel="CH-1", route="bot"):
    from raven_ai_agent.api import chat_guard

    r = _Router()
    with chat_guard.chat_scope(AUTHOR, channel, route, bot="sales_order_bot"):
        return r.execute_workflow_command(text, channel_id=channel)


def _rights_for_so_from_qtn(w):
    w.allow("Quotation", "read", QTN)
    w.allow("Sales Order", "create")


def test_a_command_answers_its_plan_and_writes_nothing(w):
    from raven_ai_agent.api import chat_guard

    _rights_for_so_from_qtn(w)
    out = _route(f"sales order from {QTN}")
    assert out["success"] is True and out["plan"] is True
    assert "Quotation" in out["message"] and QTN in out["message"] and "Sales Order" in out["message"]
    assert w.writes == []
    entry = json.loads(w.cache.data[f"raven_chat_pending:{AUTHOR}:CH-1"])
    assert entry["canonical"] == f"sales order from quotation {QTN}"
    assert entry["args"] == {"qtn": QTN} and entry["route"] == "bot"
    assert chat_guard.PENDING_TTL == 600


def test_the_confirm_prefix_acts(w):
    _rights_for_so_from_qtn(w)
    out = _route(f"!sales order from {QTN}")
    assert out["success"] is True
    assert [a for a, *_ in w.writes] == ["insert"]


def test_rights_come_before_the_plan(w):
    out = _route(f"sales order from {QTN}")
    assert out == {"success": False, "error": _sentence("read", "Quotation")}
    assert w.cache.data == {} and w.writes == []


@pytest.mark.parametrize("text", [
    f"please make a sales order from {QTN} yes confirm",
    f"sales order from {QTN} confirm",
    f"what about sales order from {QTN}?",
    f"I said !sales order from {QTN}",
    f"{QTN} sales order",
])
def test_not_the_grammar_or_a_word_inside_text_does_not_act(w, text):
    _rights_for_so_from_qtn(w)
    out = _route(text)
    assert w.writes == []
    assert not (out or {}).get("plan")


@pytest.mark.parametrize("text,cmd", [
    (f"submit quotation {QTN}", "submit_quotation"),
    (f"create sales order from quotation {QTN}", "so_from_quotation"),
    (f"submit sales order {SO}", "submit_sales_order"),
    (f"work orders from {SO}", "work_orders_from_so"),
    (f"create delivery note from sales order {SO}", "delivery_from_so"),
    (f"complete workflow {QTN}", "complete_workflow"),
    ("submit bom BOM-0001-001", "submit_bom"),
    ("create bom for batch LOTE-1", "bom_for_batch"),
])
def test_the_grammar_lines(text, cmd):
    r = _Router()
    assert r._workflow_command(text)[0] == cmd
    assert r._workflow_command(text + " now")[0] is None
    assert r._workflow_command("hey " + text)[0] is None


def test_the_old_substring_triggers_no_longer_write(w):
    """Before: a quotation id and the words anywhere (``"sales order" in
    query_lower``) created the order; ``yes`` anywhere confirmed it."""
    _rights_for_so_from_qtn(w)
    out = _route(f"yes, is there a sales order for {QTN} yesterday?")
    assert w.writes == [] and not (out or {}).get("plan")


def test_complete_workflow_dry_run_writes_nothing(w):
    w.allow("Quotation", "read", QTN)
    _route(f"complete workflow {QTN} --dry-run")
    assert w.writes == []


# ---------------------------------------------------------- chat_guard ----

def _store(route="bot", channel="CH-1", user=AUTHOR):
    from raven_ai_agent.api import chat_guard

    with chat_guard.chat_scope(user, channel, route, bot="b"):
        return chat_guard.gate(False, "cmd", {"a": 1}, "canonical command", "PLAN")


def test_pending_is_tied_to_author_channel_and_route_and_consumed_once(w):
    from raven_ai_agent.api import chat_guard

    reply = _store()
    assert reply.startswith("PLAN") and "confirm" in reply and "confirmar" in reply
    assert chat_guard.take(OTHER, "CH-1", "bot") is None
    assert chat_guard.take(AUTHOR, "CH-2", "bot") is None
    assert chat_guard.take(AUTHOR, "CH-1", "other-route", keep_other=True) is None  # G9: kept only on request
    entry = chat_guard.take(AUTHOR, "CH-1", "bot")
    assert entry["canonical"] == "canonical command" and entry["bot"] == "b"
    assert chat_guard.take(AUTHOR, "CH-1", "bot") is None


def test_pending_expires(w, monkeypatch):
    from raven_ai_agent.api import chat_guard

    _store()
    now = time.time()
    monkeypatch.setattr(chat_guard.time, "time", lambda: now + chat_guard.PENDING_TTL + 1)
    assert chat_guard.take(AUTHOR, "CH-1", "bot") is None


def test_pending_holds_no_message_text(w):
    _rights_for_so_from_qtn(w)
    _route(f"Sales   Order FROM {QTN}")
    raw = w.cache.data[f"raven_chat_pending:{AUTHOR}:CH-1"]
    assert "Sales   Order FROM" not in raw
    assert set(json.loads(raw)) == {"route", "bot", "command", "args", "canonical", "user", "channel", "message", "expires", "nonce"}  # G4: the message name, not its text; TASKS-511 F7: a random nonce


@pytest.mark.parametrize("text,bare", [
    ("confirm", True), (" Confirmar ", True), ("CONFIRM", True),
    ("confirm please", False), ("yes", False), ("si", False), ("I confirm", False), ("", False),
])
def test_bare_confirm(text, bare):
    from raven_ai_agent.api import chat_guard

    assert chat_guard.is_bare_confirm(text) is bare


@pytest.mark.parametrize("text,out", [
    ("!submit x", (True, "submit x")), ("  !submit x", (True, "submit x")),
    ("submit x !", (False, "submit x !")), ("submit !x", (False, "submit !x")),
])
def test_split_confirm(text, out):
    from raven_ai_agent.api import chat_guard

    assert chat_guard.split_confirm(text) == out


def test_outside_chat_the_gate_lets_internal_callers_through(w):
    from raven_ai_agent.api import chat_guard

    assert chat_guard.gate(False, "c", {}, "c", "PLAN") is None
    assert w.cache.data == {}


def test_a_failing_permission_check_is_a_refusal(w):
    from raven_ai_agent.api import chat_guard

    w.frappe.has_permission.side_effect = RuntimeError("boom")
    with pytest.raises(chat_guard.ChatRefused) as e:
        chat_guard.require("Quotation", "read", QTN)
    assert str(e.value) == _sentence("read", "Quotation")
    assert chat_guard.may("Quotation", "read", "") is False


def test_a_truthy_non_true_permission_answer_is_no_right(w, monkeypatch):
    # TASKS-501 mutation follow-up: only ``True`` from has_permission grants
    import frappe
    from unittest.mock import MagicMock

    from raven_ai_agent.api import chat_guard

    monkeypatch.setattr(frappe, "has_permission", MagicMock(return_value=MagicMock()), raising=False)
    assert chat_guard.may("Sales Order", "read", "SO-1") is False
