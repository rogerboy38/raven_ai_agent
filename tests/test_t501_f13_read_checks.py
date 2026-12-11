"""TASKS-501 F13: the agents' read helpers that show a named document ask
the author's read right first; refused and missing answer the same sentence
and no field of the document reaches the reply (follow-up status / next /
inventory / purchase cycle / pending list; manufacturing WO status and
materials; workflow pipeline status; TaskValidator diagnoses).

DB-free (tests/conftest.py, tests/t501_fakes.py); no network.
"""

from types import SimpleNamespace

import pytest

from t501_fakes import AUTHOR, World

SO = "SO-00126-ZZ"
WO = "MFG-WO-00126"
QTN = "SAL-QTN-2026-00126"
SECRET = "Invented Customer 77"


@pytest.fixture()
def w(monkeypatch):
    world = World(monkeypatch)
    common = dict(customer=SECRET, status="To Deliver and Bill", grand_total=1234.5, docstatus=1,
                  delivery_date="2026-12-31", items=[SimpleNamespace(item_code="0302", qty=1, warehouse="W",
                                                                    delivered_qty=0, billed_amt=0, amount=1)],
                  currency="MXN", transaction_date="2026-12-01", per_delivered=0, per_billed=0,
                  production_item="0302", required_items=[], party_name=SECRET)
    world.add("Sales Order", SO, **common)
    world.add("Work Order", WO, **common)
    world.add("Quotation", QTN, **common)
    from raven_ai_agent.agents import sales_order_followup_agent as fu
    from raven_ai_agent.agents import workflow_orchestrator as wf

    monkeypatch.setattr(fu, "resolve_document_name_safe", lambda dt, n: n, raising=False)
    monkeypatch.setattr(wf, "resolve_document_name_safe", lambda dt, n: n, raising=False)
    return world


def _cg():
    from raven_ai_agent.api import chat_guard

    return chat_guard


def _calls():
    from raven_ai_agent.agents.manufacturing_agent import ManufacturingAgent
    from raven_ai_agent.agents.sales_order_followup_agent import SalesOrderFollowupAgent
    from raven_ai_agent.agents.task_validator import TaskValidator
    from raven_ai_agent.agents.workflow_orchestrator import WorkflowOrchestrator

    fu, mfg, wf = SalesOrderFollowupAgent(AUTHOR), ManufacturingAgent(AUTHOR), WorkflowOrchestrator(AUTHOR)
    tv = TaskValidator.__new__(TaskValidator)
    return {
        "so_status": ("Sales Order", lambda: fu.get_so_status(SO)),
        "so_next": ("Sales Order", lambda: fu.get_next_steps(SO)),
        "so_inventory": ("Sales Order", lambda: fu.check_inventory(SO)),
        "so_purchase": ("Sales Order", lambda: fu.track_purchase_cycle(SO)),
        "wo_status": ("Work Order", lambda: mfg.get_wo_status(WO)),
        "wo_materials": ("Work Order", lambda: mfg.check_materials_availability(WO)),
        "pipeline": ("Sales Order", lambda: wf.get_pipeline_status(SO)),
        "diag_qtn": ("Quotation", lambda: tv.handle(f"diagnose {QTN}", {})),
        "diag_wo": ("Work Order", lambda: tv.handle(f"diagnose {WO}", {})),
        "downstream": ("Quotation", lambda: tv.handle(QTN and f"validate {QTN}", {})),
    }


@pytest.mark.parametrize("key", ["so_status", "so_next", "so_inventory", "so_purchase", "wo_status",
                                 "wo_materials", "pipeline", "diag_wo"])
def test_unreadable_answers_the_sentence_and_no_field(w, key):
    doctype, call = _calls()[key]
    with _cg().chat_scope(AUTHOR, "CH-1", "r"):
        out = call()
    assert out["success"] is False and out["error"] == _cg().sentence(doctype, "read")
    assert SECRET not in str(out) and "1234" not in str(out)


@pytest.mark.parametrize("key", ["diag_qtn", "downstream"])
def test_validator_quotation_reads_are_checked(w, key):
    _doctype, call = _calls()[key]
    with _cg().chat_scope(AUTHOR, "CH-1", "r"):
        out = call()
    assert SECRET not in str(out)


def test_a_missing_document_answers_the_same_sentence(w):
    from raven_ai_agent.agents.sales_order_followup_agent import SalesOrderFollowupAgent

    w.allow("Sales Order", "read", "SO-00999")
    w.existing.discard(("Sales Order", "SO-00999"))
    out = SalesOrderFollowupAgent(AUTHOR).get_so_status("SO-00999")
    assert out["error"] == _cg().sentence("Sales Order", "read")


def test_read_doc_loads_only_after_the_right(w):
    w.allow("Sales Order", "read", SO)
    assert _cg().read_doc("Sales Order", SO).customer == SECRET
    with pytest.raises(_cg().ChatRefused):
        _cg().read_doc("Work Order", WO)


def test_the_pending_list_uses_the_authors_permissions(w):
    from raven_ai_agent.agents.sales_order_followup_agent import SalesOrderFollowupAgent

    SalesOrderFollowupAgent(AUTHOR).get_pending_orders()
    assert w.frappe.get_list.called and not [c for c in w.frappe.get_all.call_args_list
                                              if c.args and c.args[0] == "Sales Order"]


def test_follow_up_bare_message_shows_nothing_unreadable(w):
    from raven_ai_agent.agents.sales_order_followup_agent import SalesOrderFollowupAgent

    with _cg().chat_scope(AUTHOR, "CH-1", "r"):
        for text in (f"{SO} status", f"{SO} next", f"{SO} diagnose", SO, f"!create work orders from {SO}"):
            out = SalesOrderFollowupAgent(AUTHOR).process_command(text)
            assert SECRET not in str(out) and "To Deliver and Bill" not in str(out), text


def test_read_doc_answers_a_missing_document_with_the_refusal(w, monkeypatch):
    # the right is granted, the load finds nothing: the same sentence, not the
    # framework's "not found" text
    monkeypatch.setattr(_cg(), "may", lambda *a, **k: True)
    with pytest.raises(_cg().ChatRefused) as refused:
        _cg().read_doc("Sales Order", "SO-00404")
    assert str(refused.value) == _cg().sentence("Sales Order", "read")
