"""TASKS-501 G2: the per-row read checks of TASKS-501 F13 have tests.

- The follow-up agent's purchase cycle (Material Request, Request for
  Quotation, Supplier Quotation, Purchase Order, Purchase Receipt): a row the
  author may not read is left out; its name, status and supplier do not reach
  the reply. A Material Request the author may not read hides its RFQs and
  Supplier Quotations as well, and a Purchase Order its Purchase Receipts.
- The workflow pipeline status: the linked Sales Invoice's figures show only
  when the author may read it; else "exists, not readable".

DB-free (tests/conftest.py, tests/t501_fakes.py); no network.
"""

from types import SimpleNamespace

import pytest

from t501_fakes import AUTHOR, World

SO = "SO-00126-ZZ"
ROWS = {  # doctype -> (name, the link table the agent reads, filter key, parent it hangs from)
    "Material Request": ("MAT-MR-0001", "Material Request Item", "sales_order", SO),
    "Request for Quotation": ("PUR-RFQ-0001", "Request for Quotation Item", "material_request", "MAT-MR-0001"),
    "Supplier Quotation": ("PUR-SQTN-0001", "Supplier Quotation Item", "request_for_quotation", "PUR-RFQ-0001"),
    "Purchase Order": ("PUR-ORD-0001", "Purchase Order Item", "material_request", "MAT-MR-0001"),
    "Purchase Receipt": ("MAT-PRE-0001", "Purchase Receipt Item", "purchase_order", "PUR-ORD-0001"),
}


def _link_rows(table, filters=None, **_k):
    for _dt, (name, tab, key, parent) in ROWS.items():
        if tab == table and (filters or {}).get(key) == parent:
            return [SimpleNamespace(parent=name)]
    return []


@pytest.fixture()
def w(monkeypatch):
    world = World(monkeypatch)
    world.add("Sales Order", SO, status="To Deliver and Bill", docstatus=1, customer="Invented Customer 77",
              items=[SimpleNamespace(item_code="0302", qty=1)])
    world.allow("Sales Order", "read", SO)
    for dt, (name, *_rest) in ROWS.items():
        world.add(dt, name, status=f"Secret status {name}", docstatus=1, supplier=f"Invented Supplier {name}")
    world.frappe.get_all.side_effect = lambda doctype, filters=None, **k: _link_rows(doctype, filters)
    return world


def _cycle():
    from raven_ai_agent.agents.sales_order_followup_agent import SalesOrderFollowupAgent

    return SalesOrderFollowupAgent(AUTHOR).track_purchase_cycle(SO)


KEYS = {"Material Request": "material_requests", "Request for Quotation": "rfqs",
        "Supplier Quotation": "supplier_quotations", "Purchase Order": "purchase_orders",
        "Purchase Receipt": "purchase_receipts"}
HIDDEN_WITH = {"Material Request": {"Material Request", "Request for Quotation", "Supplier Quotation"},
               "Request for Quotation": {"Request for Quotation", "Supplier Quotation"},
               "Purchase Order": {"Purchase Order", "Purchase Receipt"}}


def test_every_readable_row_is_listed(w):
    for dt, (name, *_r) in ROWS.items():
        w.allow(dt, "read", name)
    out = _cycle()
    for dt, (name, *_r) in ROWS.items():
        assert [r["name"] for r in out["cycle"][KEYS[dt]]] == [name], dt


@pytest.mark.parametrize("unreadable", list(ROWS))
def test_a_row_the_author_may_not_read_is_left_out(w, unreadable):
    for dt, (name, *_r) in ROWS.items():
        if dt != unreadable:
            w.allow(dt, "read", name)
    out = _cycle()
    hidden = HIDDEN_WITH.get(unreadable, {unreadable})
    for dt, (name, *_r) in ROWS.items():
        listed = [r["name"] for r in out["cycle"][KEYS[dt]]]
        assert listed == ([] if dt in hidden else [name]), dt
    for dt in hidden:
        name = ROWS[dt][0]
        assert name not in str(out) and f"Secret status {name}" not in str(out)
        assert (dt, name) not in w.loaded


# ---------------------------------------------- workflow invoice row ----

SI = "ACC-SINV-0001"


@pytest.fixture()
def wf(monkeypatch):
    world = World(monkeypatch)
    world.add("Sales Order", SO, status="To Deliver and Bill", docstatus=1, customer="C",
              items=[SimpleNamespace(item_code="0302", qty=1)])
    world.allow("Sales Order", "read", SO)
    world.add("Sales Invoice", SI, docstatus=1, outstanding_amount=98765.43)

    def get_all(doctype, filters=None, **k):
        if doctype == "Sales Invoice Item":
            return [SimpleNamespace(parent=SI)]
        return []

    world.frappe.get_all.side_effect = get_all
    world.frappe.get_list.side_effect = get_all
    from raven_ai_agent.agents import workflow_orchestrator as mod

    monkeypatch.setattr(mod, "resolve_document_name_safe", lambda dt, n: n, raising=False)
    return world


def _status():
    from raven_ai_agent.agents.workflow_orchestrator import WorkflowOrchestrator

    return WorkflowOrchestrator(AUTHOR).get_pipeline_status(SO)


def test_an_unreadable_invoice_shows_no_figure(wf):
    out = _status()
    step7 = [d for d in out["dashboard"] if d["step"] == 7][0]
    assert step7["status"] == "exists, not readable by you / existe, sin permiso de lectura"
    assert "98765" not in str(out) and ("Sales Invoice", SI) not in wf.loaded


def test_a_readable_invoice_shows_its_outstanding(wf):
    wf.allow("Sales Invoice", "read", SI)
    out = _status()
    assert "98765.43" in [d for d in out["dashboard"] if d["step"] == 7][0]["status"]
