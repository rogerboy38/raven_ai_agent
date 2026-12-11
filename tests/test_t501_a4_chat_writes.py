"""TASKS-501 A4 (owner's ruling 7 on TASKS-494; coordinator addendum 1-8):
every chat command that writes asks the author's own right, then the one
shared confirmation; commands are whole commands of a stated grammar; chat
makes or picks no stock Batch; the stamping note is in the Sales Invoice and
Payment Entry confirmations; point 11 (force fix bom, fix folio, scan
migration, census commands).

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

import inspect
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from t501_fakes import AUTHOR, FakeDoc, World

APP = Path(__file__).resolve().parent.parent / "raven_ai_agent"
WO = "MFG-WO-03726"
SO = "SO-00752"
SI = "ACC-SINV-2026-00001"
PE = "ACC-PAY-2026-00014"


@pytest.fixture()
def w(monkeypatch):
    return World(monkeypatch)


def _cg():
    from raven_ai_agent.api import chat_guard

    return chat_guard


def chat(fn, *a, route="bot", **k):
    with _cg().chat_scope(AUTHOR, "CH-1", route, bot=None):
        return fn(*a, **k)


def pending(w):
    return [v for k, v in w.cache.data.items() if k.startswith("raven_chat_pending:")]


def _s(ptype, doctype):
    return _cg()._SENTENCES[ptype].format(doctype=doctype)


def _mfg():
    from raven_ai_agent.agents.manufacturing_agent import ManufacturingAgent

    return ManufacturingAgent(AUTHOR)


def _pay():
    from raven_ai_agent.agents.payment_agent import PaymentAgent

    return PaymentAgent(AUTHOR)


def _fu():
    from raven_ai_agent.agents.sales_order_followup_agent import SalesOrderFollowupAgent

    return SalesOrderFollowupAgent(AUTHOR)


def _wf():
    from raven_ai_agent.agents.workflow_orchestrator import WorkflowOrchestrator

    return WorkflowOrchestrator(AUTHOR)


def _stub_writes(monkeypatch, obj, *names):
    mocks = {}
    for n in names:
        m = MagicMock(return_value={"success": True, "message": f"did {n}"})
        monkeypatch.setattr(obj, n, m)
        mocks[n] = m
    return mocks


# ------------------------------------------- Node A's example messages ----

MFG_WRITES = ("create_stock_entry_manufacture", "create_material_transfer", "create_work_order",
              "submit_work_order", "create_work_order_from_so", "create_wo_plan", "create_named_batch")
FU_WRITES = ("create_sales_invoice", "create_delivery_note", "submit_sales_order", "create_from_quotation")
PAY_WRITES = ("create_payment_entry", "submit_payment_entry", "cancel_payment_entry")


@pytest.mark.parametrize("text", [f"any issues on {WO}", f"is {WO} finished?",
                                  f"!any issues on {WO}", f"!is {WO} finished?"])
def test_node_a_manufacturing_examples_do_not_act(w, monkeypatch, text):
    agent = _mfg()
    m = _stub_writes(monkeypatch, agent, *MFG_WRITES)
    monkeypatch.setattr(agent, "get_wo_status", MagicMock(return_value={"message": "status"}))
    monkeypatch.setattr(agent, "check_materials_availability", MagicMock(return_value={"message": "m"}))
    chat(agent.process_command, text)
    assert not any(x.called for x in m.values()) and w.writes == [] and pending(w) == []


@pytest.mark.parametrize("text", [f"{SO} siguiente", f"{SO} diagnosis", f"!{SO} siguiente"])
def test_node_a_followup_examples_do_not_act(w, monkeypatch, text):
    agent = _fu()
    m = _stub_writes(monkeypatch, agent, *FU_WRITES)
    monkeypatch.setattr(agent, "_find_sales_order_intelligent", MagicMock(return_value=SO))
    monkeypatch.setattr(agent, "get_so_status", MagicMock(return_value={"success": False, "error": "x"}))
    monkeypatch.setattr(agent, "get_next_steps", MagicMock(return_value={"success": False, "error": "x"}))
    chat(agent.process_command, text)
    assert not any(x.called for x in m.values()) and w.writes == [] and pending(w) == []


@pytest.mark.parametrize("text", [f"is {SO} running?", f"!is {SO} running?"])
def test_node_a_workflow_example_does_not_act(w, monkeypatch, text):
    agent = _wf()
    m = _stub_writes(monkeypatch, agent, "run_full_cycle", "create_so_from_quotation")
    monkeypatch.setattr(agent, "get_pipeline_status", MagicMock(return_value={"message": "s"}))
    chat(agent.process_command, text)
    assert not any(x.called for x in m.values()) and pending(w) == []


@pytest.mark.parametrize("text", [f"show {SI}", f"!show {SI}", SI])
def test_node_a_payment_example_does_not_act(w, monkeypatch, text):
    agent = _pay()
    m = _stub_writes(monkeypatch, agent, *PAY_WRITES)
    chat(agent.process_command, text)
    assert not any(x.called for x in m.values()) and pending(w) == []


# ------------------------------------------------- manufacturing agent ----

def _mfg_world(w, batch=True, lot_item="P-1"):
    w.add("Work Order", WO, production_item="P-1", docstatus=1, status="In Process", qty=5)
    w.add("Item", "P-1", has_batch_no=1 if batch else 0)
    w.add("Batch", "LOT-1", item=lot_item)
    w.allow("Work Order", "read", WO)
    w.allow("Batch", "read", "LOT-1")
    w.allow("Stock Entry", "create")
    w.allow("Stock Entry", "submit")


@pytest.mark.parametrize("text", ["create batch L-9 for P-1", "!create batch L-9 for P-1", "crear lote L-9"])
def test_create_batch_is_refused_with_the_lot_sentence(w, monkeypatch, text):
    agent = _mfg()
    out = chat(agent.process_command, text)
    assert out == _cg().BATCH_REFUSAL and w.writes == []
    assert agent.create_named_batch("L-9", "P-1") == {"success": False, "error": _cg().BATCH_REFUSAL}


def test_finish_without_a_lot_is_refused(w, monkeypatch):
    _mfg_world(w)
    agent = _mfg()
    m = _stub_writes(monkeypatch, agent, "create_stock_entry_manufacture")
    assert chat(agent.process_command, f"!finish {WO}") == _cg().LOT_NEEDED
    assert not m["create_stock_entry_manufacture"].called and pending(w) == []


def test_finish_into_a_lot_of_another_item_is_refused(w, monkeypatch):
    _mfg_world(w, lot_item="OTHER")
    agent = _mfg()
    m = _stub_writes(monkeypatch, agent, "create_stock_entry_manufacture")
    assert chat(agent.process_command, f"!finish {WO} lot LOT-1") == _cg().LOT_OTHER_ITEM
    assert not m["create_stock_entry_manufacture"].called


def test_finish_into_an_unreadable_or_missing_lot_is_refused_alike(w, monkeypatch):
    _mfg_world(w)
    w.rights.discard(("Batch", "read", "LOT-1"))
    agent = _mfg()
    m = _stub_writes(monkeypatch, agent, "create_stock_entry_manufacture")
    a = chat(agent.process_command, f"!finish {WO} lot LOT-1")
    b = chat(agent.process_command, f"!finish {WO} lot LOT-404")
    assert a == b == _s("read", "Batch") and not m["create_stock_entry_manufacture"].called


def test_finish_answers_its_plan_then_acts_on_the_prefix(w, monkeypatch):
    _mfg_world(w)
    agent = _mfg()
    m = _stub_writes(monkeypatch, agent, "create_stock_entry_manufacture")
    out = chat(agent.process_command, f"finish {WO} qty 2 lot LOT-1")
    assert "Plan" in out and "LOT-1" in out and "P-1" in out and not m["create_stock_entry_manufacture"].called
    assert pending(w) and '"canonical": "manufacture MFG-WO-03726 qty 2 lot LOT-1"' in pending(w)[0]
    chat(agent.process_command, f"!finish {WO} qty 2 lot LOT-1")
    m["create_stock_entry_manufacture"].assert_called_once_with(WO, 2.0, skip_transfer=False, lot="LOT-1")


def test_finish_without_stock_entry_rights_is_refused_before_the_plan(w, monkeypatch):
    _mfg_world(w)
    w.doctype_rights.discard(("Stock Entry", "submit"))
    agent = _mfg()
    out = chat(agent.process_command, f"finish {WO} lot LOT-1")
    assert out == _s("submit", "Stock Entry") and pending(w) == []


def test_the_manufacture_entry_goes_into_the_named_lot_with_permissions_on(w, monkeypatch):
    from raven_ai_agent.api import chat_guard
    import types
    import sys

    _mfg_world(w)
    w.docs[("Work Order", WO)].update(produced_qty=0, material_transferred_for_manufacturing=5)
    fg = types.SimpleNamespace(item_code="P-1", is_finished_item=1, batch_no=None, s_warehouse=None)
    rm = types.SimpleNamespace(item_code="RM-1", is_finished_item=0, batch_no=None, s_warehouse="WIP")
    se = FakeDoc(w, "Stock Entry", None, items=[fg, rm])
    monkeypatch.setitem(sys.modules, "erpnext.manufacturing.doctype.work_order.work_order",
                        types.SimpleNamespace(make_stock_entry=lambda *a: {"doctype": "Stock Entry"}))
    w.frappe.get_doc.side_effect = lambda *a, **k: se if a and isinstance(a[0], dict) else w._get_doc(*a, **k)
    w.rights.add(("Stock Entry", "submit", "NEW-STOCK-ENTRY-1"))
    with chat_guard.chat_scope(AUTHOR, "CH-1", "bot") as scope:
        scope.confirmed = True
        out = _mfg().create_stock_entry_manufacture(WO, 1, skip_transfer=True, lot="LOT-1")
    assert out.get("success") is not False, out
    assert fg.batch_no == "LOT-1" and rm.batch_no is None
    assert [(a, d, k) for a, d, n, k in w.writes] == [("insert", "Stock Entry", {}), ("submit", "Stock Entry", {})]


def test_unconfirmed_write_inside_chat_is_refused_at_the_write_site(w):
    from raven_ai_agent.api import chat_guard

    w.add("Item", "P-1")
    w.allow("Item", "read", "P-1")
    w.allow("BOM", "read", "BOM-1")
    w.add("BOM", "BOM-1", docstatus=1, is_active=1, item="P-1", company="C")
    w.allow("Work Order", "create")
    out = chat(_mfg().create_work_order, "P-1", 1, bom="BOM-1")
    assert out == {"success": False, "error": chat_guard.NOT_CONFIRMED} and w.writes == []


@pytest.mark.parametrize("text,cmd", [
    (f"submit wo {WO}", "submit_wo"),
    (f"manufacture {WO} qty 3 lot L-1 no_transfer", "manufacture"),
    (f"transfer materials for {WO} qty 2", "transfer"),
    ("create wo for P-1 qty 10", "create_wo"),
    (f"create wo from so {SO}", "create_wo_from_so"),
    (f"wo plan {SO} each 500", "wo_plan"),
])
def test_manufacturing_grammar(text, cmd):
    from raven_ai_agent.agents.manufacturing_agent import ManufacturingAgent

    hits = [c for c, p in ManufacturingAgent.WRITE_GRAMMAR if _cg().fullmatch(p, text)]
    assert hits[:1] == [cmd]


@pytest.mark.parametrize("text", [f"is {WO} finished?", f"any issues on {WO}", f"please submit wo {WO} now",
                                  f"{WO} finished", f"issues {WO}"])
def test_manufacturing_grammar_rejects_text_around_a_command(text):
    from raven_ai_agent.agents.manufacturing_agent import ManufacturingAgent

    assert not [c for c, p in ManufacturingAgent.WRITE_GRAMMAR if _cg().fullmatch(p, text)]


# --------------------------------------------------------------- payment ----

def test_payment_create_plans_with_the_stamping_note_when_the_invoice_is_a_draft(w, monkeypatch):
    w.add("Sales Invoice", SI, docstatus=0)
    w.allow("Sales Invoice", "read", SI)
    w.allow("Sales Invoice", "submit", SI)
    w.allow("Payment Entry", "create")
    agent = _pay()
    m = _stub_writes(monkeypatch, agent, *PAY_WRITES)
    out = chat(agent.process_command, f"create {SI}")
    assert _cg().STAMPING_NOTE in out and not m["create_payment_entry"].called and pending(w)
    chat(agent.process_command, f"!create {SI}")
    m["create_payment_entry"].assert_called_once()


def test_payment_create_without_submit_on_a_draft_invoice_is_refused(w, monkeypatch):
    w.add("Sales Invoice", SI, docstatus=0)
    w.allow("Sales Invoice", "read", SI)
    w.allow("Payment Entry", "create")
    agent = _pay()
    m = _stub_writes(monkeypatch, agent, *PAY_WRITES)
    assert chat(agent.process_command, f"!create {SI}") == _s("submit", "Sales Invoice")
    assert not m["create_payment_entry"].called


def test_payment_submit_plan_says_stamping(w, monkeypatch):
    w.allow("Payment Entry", "read", PE)
    w.allow("Payment Entry", "submit", PE)
    agent = _pay()
    m = _stub_writes(monkeypatch, agent, *PAY_WRITES)
    out = chat(agent.process_command, f"submit {PE}")
    assert _cg().STAMPING_NOTE in out and not m["submit_payment_entry"].called


def test_payment_cancel_of_a_draft_asks_delete(w, monkeypatch):
    w.add("Payment Entry", PE, docstatus=0)
    w.allow("Payment Entry", "read", PE)
    w.allow("Payment Entry", "cancel", PE)
    agent = _pay()
    m = _stub_writes(monkeypatch, agent, *PAY_WRITES)
    assert chat(agent.process_command, f"!cancel {PE}") == _s("delete", "Payment Entry")
    assert not m["cancel_payment_entry"].called


def test_payment_helper_needs_write_on_the_customer_and_has_no_raw_sql(w):
    pe = FakeDoc(w, "Payment Entry", PE, party="CUST-1", references=[], company="C")
    w.add("Customer", "CUST-1", customer_primary_address=None)
    w.allow("Customer", "read", "CUST-1")  # TASKS-501 G5: the customer is read as the author
    agent = _pay()
    agent._trace_to_quotation = MagicMock(return_value=FakeDoc(w, "Quotation", "Q", customer_address="ADDR-1"))
    with _cg().chat_scope(AUTHOR, "CH-1", "bot") as scope:
        scope.confirmed = True
        out = agent._ensure_customer_address_and_contact(pe)
    assert out["success"] is False and out["error"] == _s("write", "Customer")
    assert w.writes == [] and not w.db.sql.called
    src = inspect.getsource(type(agent)._ensure_customer_address_and_contact)
    assert "UPDATE `tabCustomer`" not in src and "ignore_permissions" not in inspect.getsource(type(agent))


# ------------------------------------------------- sales-order follow-up ----

def test_followup_invoice_plan_says_stamping_and_acts_on_the_prefix(w, monkeypatch):
    w.add("Sales Order", SO)
    w.allow("Sales Order", "read", SO)
    w.allow("Sales Invoice", "create")
    w.allow("Sales Invoice", "submit")
    agent = _fu()
    m = _stub_writes(monkeypatch, agent, *FU_WRITES)
    monkeypatch.setattr(agent, "_find_sales_order_intelligent", MagicMock(return_value=SO))
    out = chat(agent.process_command, f"invoice {SO}")
    assert _cg().STAMPING_NOTE in out and not m["create_sales_invoice"].called
    chat(agent.process_command, f"!invoice {SO}")
    m["create_sales_invoice"].assert_called_once_with(SO, from_dn=True)


def test_followup_batch_invoicing_is_not_done_by_chat(w, monkeypatch):
    from raven_ai_agent.agents.sales_order_followup_agent import BATCH_TO_BILL_REFUSAL

    agent = _fu()
    assert chat(agent.process_command, "!batch invoices to bill") == BATCH_TO_BILL_REFUSAL
    assert w.writes == []


def test_followup_delivery_without_rights_is_refused_before_the_plan(w, monkeypatch):
    w.add("Sales Order", SO)
    w.allow("Sales Order", "read", SO)
    agent = _fu()
    monkeypatch.setattr(agent, "_find_sales_order_intelligent", MagicMock(return_value=SO))
    assert chat(agent.process_command, f"delivery {SO}") == _s("create", "Delivery Note")
    assert pending(w) == []


# -------------------------------------------------------------- workflow ----

def _wf_rights(w):
    w.add("Sales Order", SO)
    w.allow("Sales Order", "read", SO)
    for dt, pt in [("Work Order", "create"), ("Work Order", "submit"), ("Stock Entry", "create"),
                   ("Stock Entry", "submit"), ("Sales Order", "submit"), ("Delivery Note", "create"),
                   ("Delivery Note", "submit"), ("Sales Invoice", "create"), ("Sales Invoice", "submit"),
                   ("Payment Entry", "create")]:
        w.allow(dt, pt)


@pytest.mark.parametrize("text", [f"dry run {SO}", f"run {SO} dry run", f"run {SO} --dry-run",
                                  f"!dry run {SO}", f"!run {SO} dry run"])
def test_dry_run_never_writes_and_queues_nothing(w, monkeypatch, text):
    _wf_rights(w)
    agent = _wf()
    m = _stub_writes(monkeypatch, agent, "run_full_cycle")
    out = chat(agent.process_command, text)
    assert "Dry run" in out and _cg().STAMPING_NOTE in out
    assert not m["run_full_cycle"].called and pending(w) == []


def test_run_plans_then_acts_on_the_prefix(w, monkeypatch):
    _wf_rights(w)
    agent = _wf()
    m = _stub_writes(monkeypatch, agent, "run_full_cycle")
    out = chat(agent.process_command, f"run {SO} skip 1,2")
    assert "Plan" in out and not m["run_full_cycle"].called and pending(w)
    chat(agent.process_command, f"!run {SO} skip 1,2")
    m["run_full_cycle"].assert_called_once_with(SO, mfg_bom=None, sales_bom=None, skip_steps=[1, 2], lot=None)


def test_run_without_a_step_right_is_refused(w, monkeypatch):
    _wf_rights(w)
    w.doctype_rights.discard(("Payment Entry", "create"))
    agent = _wf()
    m = _stub_writes(monkeypatch, agent, "run_full_cycle")
    assert chat(agent.process_command, f"!run {SO}") == _s("create", "Payment Entry")
    assert not m["run_full_cycle"].called


# ---------------------------------------------------- batch orchestrator ----

def test_batch_never_writes_and_lists_at_most_the_cap(w, monkeypatch):
    from raven_ai_agent.agents import batch_orchestrator as bo

    rows = [{"name": f"SO-{i:05d}"} for i in range(30)]
    w.frappe.get_list.side_effect = lambda *a, **k: rows[: k.get("limit", 0)]
    agent = bo.BatchOrchestrator(AUTHOR)
    for meth in ("batch_create_invoices", "batch_create_delivery_notes", "batch_run_pipeline"):
        monkeypatch.setattr(agent, meth, MagicMock())
    out = chat(agent.process_command, "!batch create invoices for to bill limit 50")
    assert out.count("- `invoice SO-") == bo.BATCH_LIST_CAP == 10
    assert not w.frappe.get_all.called and w.writes == []
    assert not any(getattr(agent, n).called for n in ("batch_create_invoices", "batch_create_delivery_notes", "batch_run_pipeline"))


# --------------------------------------------------------- task validator ----

def _tv(monkeypatch):
    import raven_ai_agent.agents.task_validator as tvm

    monkeypatch.setattr(tvm, "DataQualityScannerSkill", MagicMock())
    return tvm.TaskValidator()


def test_validator_payment_plans_with_stamping_then_acts(w, monkeypatch):
    w.add("Sales Invoice", SI)
    w.allow("Sales Invoice", "read", SI)
    w.allow("Payment Entry", "create")
    w.allow("Payment Entry", "submit")
    tv = _tv(monkeypatch)
    m = MagicMock(return_value={"success": True, "message": "pe"})
    monkeypatch.setattr(tv, "_create_payment_entry", m)
    out = chat(tv.handle, f"create payment for {SI}")
    assert _cg().STAMPING_NOTE in out["message"] and not m.called
    chat(tv.handle, f"!create payment for {SI}")
    m.assert_called_once_with(SI)


def test_validator_fix_needs_write_and_the_prefix(w, monkeypatch):
    q = "SAL-QTN-2024-00752"
    w.add("Quotation", q)
    w.allow("Quotation", "read", q)
    tv = _tv(monkeypatch)
    m = MagicMock(return_value={"success": True, "message": "fixed"})
    monkeypatch.setattr(tv, "_handle_fix", m)
    assert chat(tv.handle, f"!fix {q}")["error"] == _s("write", "Quotation")
    w.allow("Quotation", "write", q)
    assert "Plan" in chat(tv.handle, f"fix {q}")["message"] and not m.called
    chat(tv.handle, f"!fix {q}")
    m.assert_called_once_with(q, "Quotation")


def test_validator_bom_check_only_reports(w, monkeypatch):
    import types
    import sys

    w.allow("BOM", "read", "BOM-1")
    helper = MagicMock(return_value={"success": True, "message": "ok"})
    monkeypatch.setitem(sys.modules, "raven_ai_agent.api.bom_helpers",
                        types.SimpleNamespace(validate_and_fix_bom_internal=helper))
    tv = _tv(monkeypatch)
    chat(tv.handle, "!validate bom BOM-1")
    helper.assert_called_once_with("BOM-1", auto_fix=False)


def test_point_11_force_fix_bom_is_not_by_chat_and_fix_folio_reaches_the_migration_skill(w, monkeypatch):
    from raven_ai_agent.skills.migration_fixer import skill as mf

    tv = _tv(monkeypatch)
    assert chat(tv.handle, "force fix bom BOM-0302-001")["error"] == _cg().NOT_BY_CHAT
    seen = []
    monkeypatch.setattr(mf.MigrationFixerSkill, "handle",
                        lambda self, q, c=None: seen.append(q) or {"response": "migration"})
    monkeypatch.setattr(mf, "MigrationFixer", MagicMock())
    assert chat(tv.handle, "fix folio 00752")["message"] == "migration" and seen == ["fix folio 00752"]


# ---------------------------------------------------- data-quality scanner ----

def _dqs(monkeypatch, w):
    from raven_ai_agent.skills.data_quality_scanner.skill import DataQualityScannerSkill

    s = DataQualityScannerSkill()
    w.add("Quotation", "SAL-QTN-2024-00752", docstatus=0)
    w.allow("Quotation", "read", "SAL-QTN-2024-00752")
    monkeypatch.setattr(s, "_extract_document_name", lambda q: "SAL-QTN-2024-00752")
    monkeypatch.setattr(s, "_infer_document_type", lambda n: "Quotation")
    monkeypatch.setattr(s, "scan_quotation", lambda n: {"issues": [{"field": "customer_address", "auto_fix": True,
                                                                        "auto_fix_value": "A-1"}]})
    monkeypatch.setattr(s, "diagnose_quotation_pipeline", lambda n: {}, raising=False)
    return s


def test_dqs_fix_word_is_a_preview_and_apply_fix_waits_for_the_confirmation(w, monkeypatch):
    s = _dqs(monkeypatch, w)
    w.allow("Quotation", "write", "SAL-QTN-2024-00752")
    chat(s.handle, "scan SAL-QTN-2024-00752 and fix it")
    assert w.writes == [] and pending(w) == []
    out = chat(s.handle, "apply fix SAL-QTN-2024-00752")
    assert "Plan" in out["response"] and w.writes == [] and pending(w)
    chat(s.handle, "!apply fix SAL-QTN-2024-00752")
    assert [(a, d) for a, d, n, k in w.writes] == [("save", "Quotation")]


def test_dqs_apply_fix_without_write_is_refused(w, monkeypatch):
    s = _dqs(monkeypatch, w)
    out = chat(s.handle, "!apply fix SAL-QTN-2024-00752")
    assert out["response"] == "🚫 " + _s("write", "Quotation") and w.writes == []


# ------------------------------------------- legacy router handler mixins ----

def _router(w):
    from raven_ai_agent.api.command_router import CommandRouterMixin
    from raven_ai_agent.api.handlers import (BOMMixin, ManufacturingMixin, QualityManagementMixin,
                                             QuotationMixin, SalesMixin)

    class R(CommandRouterMixin, ManufacturingMixin, BOMMixin, SalesMixin, QuotationMixin, QualityManagementMixin):
        user = AUTHOR

        def _handle_web_search_commands(self, q, ql):
            return None

        def _handle_analytics_commands(self, q, ql, is_confirm=False):
            return None

    return R()


def test_mixin_preview_queues_the_command_and_the_prefix_submits(w, monkeypatch):
    w.add("Work Order", WO, docstatus=0, status="Draft", production_item="P-1", qty=1, sales_order=None)
    w.allow("Work Order", "read", WO)
    w.allow("Work Order", "submit", WO)
    r = _router(w)
    out = chat(r._dispatch_handlers, f"start production {WO}", f"start production {WO}".lower(), False)
    assert out["requires_confirmation"] and "confirm" in out["preview"] and w.writes == []
    assert '"canonical": "start production MFG-WO-03726"' in pending(w)[0]
    chat(r._dispatch_handlers, f"start production {WO}", f"start production {WO}".lower(), True)
    assert [(a, d) for a, d, n, k in w.writes] == [("submit", "Work Order")]


@pytest.mark.parametrize("text", [f"was {WO} submitted?", f"{WO} released?"])
def test_mixin_submit_words_inside_other_words_do_not_match(w, text):
    w.add("Work Order", WO, docstatus=0, status="Draft", production_item="P-1", qty=1, sales_order=None)
    w.allow("Work Order", "read", WO)
    w.allow("Work Order", "submit", WO)
    out = chat(_router(w)._dispatch_handlers, text, text.lower(), True)
    assert w.writes == [] and not (out or {}).get("requires_confirmation")


def test_mixin_finish_needs_a_lot_and_never_picks_or_makes_one(w):
    w.add("Work Order", WO, docstatus=1, production_item="P-1", qty=5, produced_qty=0, fg_warehouse="FG")
    w.add("Item", "P-1", has_batch_no=1)
    w.allow("Work Order", "read", WO)
    out = chat(_router(w)._dispatch_handlers, f"finish work order {WO}", f"finish work order {WO}", True)
    assert out == {"success": False, "error": _cg().LOT_NEEDED} and w.writes == []
    src = (APP / "api/handlers/manufacturing.py").read_text()
    assert 'order_by="creation desc",\n                        limit=1' not in src
    assert '"doctype": "Batch"' not in src and "ignore_permissions" not in src


def test_mixin_reserve_and_material_status_ask_read(w):
    r = _router(w)
    for text in (f"reserve stock {WO}", f"material status {WO}"):
        out = chat(r._dispatch_handlers, text, text, False)
        assert out == {"success": False, "error": _s("read", "Work Order")}
    assert ("Work Order", WO) not in w.loaded


@pytest.mark.parametrize("text", [
    "!fix quotation from SAL-QTN-2024-00752 to SAL-QTN-2024-00760",
    "!revert bom BOM-0302-001 to draft",
    "!force fix bom BOM-0302-001 label LBL0302",
])
def test_raw_sql_writers_are_not_by_chat(w, text):
    out = chat(_router(w)._dispatch_handlers, text, text.lower(), True)
    assert out == {"success": False, "error": _cg().NOT_BY_CHAT}
    assert w.writes == [] and not w.db.sql.called


def test_cancelled_quotation_fix_is_not_by_chat(w):
    q = "SAL-QTN-2024-00752"
    w.add("Quotation", q, docstatus=2, party_name="P", grand_total=1)
    w.allow("Quotation", "read", q)
    out = chat(_router(w)._dispatch_handlers, f"!fix quotation {q}", f"fix quotation {q}", True)
    assert out == {"success": False, "error": _cg().NOT_BY_CHAT} and not w.db.sql.called


def test_create_supplier_asks_create_then_confirmation(w):
    r = _router(w)
    out = chat(r._dispatch_handlers, "create supplier Acme Test", "create supplier acme test", False)
    assert "Supplier" in out["error"] and w.writes == []
    w.allow("Supplier", "create")
    out = chat(r._dispatch_handlers, "create supplier Acme Test", "create supplier acme test", False)
    assert out["requires_confirmation"] and w.writes == []


def test_quality_insert_asks_create_and_keeps_permissions_on(w):
    src = (APP / "api/handlers/quality_management.py").read_text()
    assert "ignore_permissions" not in src
    r = _router(w)
    out = chat(r._dispatch_handlers, "!create nc for lot X", "create nc for lot x", True)
    assert out == {"success": False, "error": _s("create", "Non Conformance")} and w.writes == []


# ------------------------------------------------------------- skills ----

def test_skill_creator_is_refused_in_chat_and_writes_no_file(w, monkeypatch, tmp_path):
    from raven_ai_agent.skills.skill_creator.skill import SKILL_CREATOR_REFUSAL, SkillCreatorSkill

    s = SkillCreatorSkill()
    s.skills_dir = tmp_path
    out = chat(s.handle, "create skill sneaky")
    assert out["response"] == SKILL_CREATOR_REFUSAL and list(tmp_path.iterdir()) == []


def test_migration_census_commands_are_system_manager_only(w, monkeypatch):
    from raven_ai_agent.api import agent_role
    from raven_ai_agent.skills.migration_fixer import skill as mf

    monkeypatch.setattr(mf, "MigrationFixer", MagicMock())
    s = mf.MigrationFixerSkill()
    for text in ("migrate scan folio 752", "migrate scan 2024"):
        assert chat(s.handle, text)["response"] == agent_role.SYSTEM_MANAGER_REFUSAL


def test_fix_folio_confirm_word_inside_the_text_confirms_nothing(w, monkeypatch):
    from raven_ai_agent.skills.migration_fixer import skill as mf

    fixer = MagicMock()
    fixer.fix_quotation.return_value = {"changes": [{"field": "f", "old": 1, "new": 2}]}
    monkeypatch.setattr(mf, "MigrationFixer", MagicMock(return_value=fixer))
    w.roles.append("System Manager")
    s = mf.MigrationFixerSkill()
    chat(s.handle, "fix folio 00752 confirm")
    fixer.fix_quotation.assert_called_with("00752", dry_run=True)
    assert '"canonical": "fix folio 00752"' in pending(w)[0]
    chat(s.handle, "!fix folio 00752")
    fixer.fix_quotation.assert_called_with("00752", dry_run=False)


def test_coa_validator_asks_write_then_confirmation(w, monkeypatch):
    from raven_ai_agent.skills.coa_validator.skill import COAValidatorSkill

    fn = MagicMock(return_value={"message": "m", "summary": {}})
    monkeypatch.setattr(w.frappe, "get_attr", MagicMock(return_value=fn), raising=False)
    w.add("COA AMB", "COA-26-0011")
    w.allow("COA AMB", "read", "COA-26-0011")
    s = COAValidatorSkill()
    assert chat(s.handle, "validate COA-26-0011")["response"] == "🚫 " + _s("write", "COA AMB")
    w.allow("COA AMB", "write", "COA-26-0011")
    assert "Plan" in chat(s.handle, "validate COA-26-0011")["response"] and not fn.called
    chat(s.handle, "!validate COA-26-0011")
    fn.assert_called_once_with("COA-26-0011")


# ------------------------------------------------- guard and source pins ----

def test_guard_clears_a_stored_per_document_ignore_flag(w):
    import types

    doc = FakeDoc(w, "Payment Entry", PE)
    doc.flags = types.SimpleNamespace(ignore_permissions=True)
    w.allow("Payment Entry", "submit", PE)
    with _cg().chat_scope(AUTHOR, "CH-1", "bot") as scope:
        scope.confirmed = True
        _cg().guard("Payment Entry", "submit", doc)
    assert doc.flags.ignore_permissions is False


@pytest.mark.parametrize("text,yes", [("issue materials", True), ("any issues", False), ("submitted", False),
                                      ("relationship", False), ("ship it", True), ("MFG-WO-1 finished", False)])
def test_word(text, yes):
    assert _cg().word(text, "issue materials", "ship", "submit", "finish") is yes


AGENT_FILES = ["agents/manufacturing_agent.py", "agents/payment_agent.py", "agents/sales_order_followup_agent.py",
               "agents/workflow_orchestrator.py", "api/handlers/manufacturing.py", "api/handlers/quality_management.py",
               "api/handlers/quotation.py", "api/handlers/bom.py", "api/bom_fixer.py"]


@pytest.mark.parametrize("rel", AGENT_FILES)
def test_no_ignore_permissions_left_on_chat_writes(rel):
    src = (APP / rel).read_text()
    assert not re.search(r"\.(insert|save|submit)\(ignore_permissions=True\)", src), rel


def test_the_pre_processor_runs_its_skills_inside_the_chat_scope():
    src = (APP / "api/agent.py").read_text()
    # TASKS-501 H3: with the message name
    assert 'with chat_guard.chat_scope(doc.owner, doc.channel_id, "pre:coa", message=doc.name):' in src
    assert 'with chat_guard.chat_scope(doc.owner, doc.channel_id, "pre:dqs", message=doc.name):' in src
    assert r"\bscan\s+migration\b" in src


# ------------------------------------- mutation follow-ups (TASKS-501 A4) ----

@pytest.mark.parametrize("confirmed,auto_fix", [(False, False), (True, True)])
def test_fix_bom_writes_only_when_confirmed(w, monkeypatch, confirmed, auto_fix):
    from raven_ai_agent.api import bom_fixer
    from raven_ai_agent.api.handlers.bom import BOMMixin

    for p in ("write", "submit", "cancel", "create"):
        w.allow("BOM", p)
    seen = MagicMock(return_value={"label_code": "L", "label_exists": True, "boms_found": [],
                                   "boms_fixed": [], "boms_skipped": [], "errors": []})
    monkeypatch.setattr(bom_fixer, "check_and_fix_item", seen)
    with _cg().chat_scope(AUTHOR, "CH-1", "bot", bot=None) as scope:
        scope.confirmed = confirmed
        BOMMixin()._handle_bom_commands("fix bom for 0302", "fix bom for 0302", is_confirm=confirmed)
    seen.assert_called_once_with("0302", auto_fix=auto_fix)


def test_payment_entry_insert_asks_create_at_the_write(w, monkeypatch):
    from t501_fakes import fake_module

    w.add("Sales Invoice", SI, docstatus=1, outstanding_amount=100, customer="CUST-1", company="C",
          currency="MXN", conversion_rate=1)
    w.allow("Sales Invoice", "read", SI)
    w.db.sql.return_value = []
    pe = MagicMock(references=[])
    fake_module(monkeypatch, "erpnext.accounts.doctype.payment_entry.payment_entry",
                make_payment_entry=MagicMock(return_value=pe), get_payment_entry=MagicMock(return_value=pe))
    with _cg().chat_scope(AUTHOR, "CH-1", "bot", bot=None) as scope:
        scope.confirmed = True
        try:
            _pay().create_payment_entry(SI)
        except _cg().ChatRefused:
            pass
    assert not pe.insert.called
