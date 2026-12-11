"""TASKS-501 G5: linked documents in chat answers are read as the author.

- Workflow pipeline status: the Work Order, Stock Entry, Delivery Note and
  Payment Entry steps show a name and status only when the author may read
  that document. One that exists but is unreadable says "exists, not
  readable", with no name.
- Payment agent: every document load on a chat path goes through
  chat_guard.read_doc / read_or_none:
  - the reconcile invoice rows show figures only when readable;
  - the outstanding list keeps only readable invoices;
  - the address preflight reads the Customer as the author, and uses a
    linked invoice, order, quotation or address only when readable.
- R&D agent: TDS details, the formulation BOM and BOM / BOM Creator details
  ask read first; refused and missing answer the same sentence.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network.
"""

from types import SimpleNamespace

import pytest

from t501_fakes import AUTHOR, World

SO = "SO-00126-ZZ"
LINKED = {  # step -> (doctype, name, link-table doctype)
    1: ("Work Order", "MFG-WO-0001"),
    2: ("Stock Entry", "MAT-STE-0001"),
    4: ("Work Order", "MFG-WO-0002"),
    5: ("Stock Entry", "MAT-STE-0002"),
    6: ("Delivery Note", "MAT-DN-0001"),
    8: ("Payment Entry", "ACC-PAY-0001"),
}
SI = "ACC-SINV-0001"
NOT_READABLE = "exists, not readable by you / existe, sin permiso de lectura"


def _cg():
    from raven_ai_agent.api import chat_guard

    return chat_guard


@pytest.fixture()
def wf(monkeypatch):
    world = World(monkeypatch)
    world.add("Sales Order", SO, status="To Deliver and Bill", docstatus=1, customer="C",
              items=[SimpleNamespace(item_code="0302", qty=1)])
    world.allow("Sales Order", "read", SO)
    world.add("Sales Invoice", SI, docstatus=1, outstanding_amount=0)
    world.allow("Sales Invoice", "read", SI)
    for dt, name in LINKED.values():
        world.add(dt, name, docstatus=1)
    world.docs[("Delivery Note", "MAT-DN-0001")] = {"docstatus": 1}
    world.docs[("Payment Entry", "ACC-PAY-0001")] = {"docstatus": 1}

    def get_all(doctype, filters=None, **k):
        filters = filters or {}
        if doctype == "Work Order":
            return [SimpleNamespace(name="MFG-WO-0001", status="Secret WO status", sales_order=None),
                    SimpleNamespace(name="MFG-WO-0002", status="Secret WO status", sales_order=SO)]
        if doctype == "Stock Entry":
            return [SimpleNamespace(name={"MFG-WO-0001": "MAT-STE-0001",
                                          "MFG-WO-0002": "MAT-STE-0002"}[filters["work_order"]])]
        if doctype == "Delivery Note Item":
            return [SimpleNamespace(parent="MAT-DN-0001")]
        if doctype == "Sales Invoice Item":
            return [SimpleNamespace(parent=SI)]
        if doctype == "Payment Entry Reference":
            return [SimpleNamespace(parent="ACC-PAY-0001")]
        return []

    world.frappe.get_all.side_effect = get_all
    from raven_ai_agent.agents import workflow_orchestrator as mod

    monkeypatch.setattr(mod, "resolve_document_name_safe", lambda dt, n: n, raising=False)
    return world


def _status():
    from raven_ai_agent.agents.workflow_orchestrator import WorkflowOrchestrator

    return WorkflowOrchestrator(AUTHOR).get_pipeline_status(SO)


def _step(out, n):
    return [d for d in out["dashboard"] if d["step"] == n][0]


def test_every_readable_step_shows_its_document(wf):
    for dt, name in LINKED.values():
        wf.allow(dt, "read", name)
    out = _status()
    for n, (_dt, name) in LINKED.items():
        assert name in _step(out, n).get("doc", ""), n


@pytest.mark.parametrize("step", sorted(LINKED))
def test_an_unreadable_step_shows_no_name_or_status(wf, step):
    for n, (dt, name) in LINKED.items():
        if n != step:
            wf.allow(dt, "read", name)
    out = _status()
    hidden = LINKED[step][1]
    assert _step(out, step)["status"] == NOT_READABLE and "doc" not in _step(out, step)
    assert hidden not in str(out)
    if step in (1, 4):
        assert "Secret WO status" not in str(_step(out, step))


# ------------------------------------------------------------ payment agent ----

PE = "ACC-PAY-0009"


@pytest.fixture()
def pay(monkeypatch):
    world = World(monkeypatch)
    world.add("Payment Entry", PE, docstatus=1, paid_amount=10, paid_from_account_currency="MXN",
              party_name="P", party="CUST-1", company="CO",
              references=[SimpleNamespace(reference_doctype="Sales Invoice", reference_name=SI, allocated_amount=10)])
    world.allow("Payment Entry", "read", PE)
    world.add("Sales Invoice", SI, outstanding_amount=55555.5, customer_address="ADDR-SI",
              items=[SimpleNamespace(sales_order=SO)])
    world.add("Sales Order", SO, customer_address="ADDR-SO", items=[])
    world.add("Customer", "CUST-1", customer_primary_address=None, customer_primary_contact="C-1")
    return world


def _pa():
    from raven_ai_agent.agents.payment_agent import PaymentAgent

    return PaymentAgent(AUTHOR)


def test_reconcile_shows_no_figure_of_an_unreadable_invoice(pay):
    out = _pa().reconcile_payment(PE)
    assert out["success"] is True and "55555" not in str(out) and ("Sales Invoice", SI) not in pay.loaded


def test_reconcile_shows_a_readable_invoice(pay):
    pay.allow("Sales Invoice", "read", SI)
    assert "55555.5" in _pa().reconcile_payment(PE)["message"]


def test_the_outstanding_list_keeps_only_readable_invoices(pay):
    rows = [SimpleNamespace(name=SI, customer="Hidden Customer", grand_total=1, outstanding_amount=1,
                            currency="MXN", posting_date="d", due_date="d"),
            SimpleNamespace(name="ACC-SINV-0002", customer="Shown", grand_total=1, outstanding_amount=2,
                            currency="MXN", posting_date="d", due_date="d")]
    pay.frappe.get_all.return_value = rows
    pay.allow("Sales Invoice", "read", "ACC-SINV-0002")
    out = _pa().get_outstanding_invoices()
    assert out["count"] == 1 and "Hidden Customer" not in out["message"] and SI not in out["message"]


def test_the_preflight_reads_the_customer_as_the_author(pay):
    pe = pay.frappe.get_doc("Payment Entry", PE)
    out = _pa()._ensure_customer_address_and_contact(pe)
    assert out["success"] is False and out["error"] == _cg().sentence("Customer", "read")
    assert not pay.writes


def test_the_preflight_uses_no_unreadable_linked_document(pay):
    pay.allow("Customer", "read", "CUST-1")
    pay.allow("Customer", "write", "CUST-1")
    pe = pay.frappe.get_doc("Payment Entry", PE)
    out = _pa()._ensure_customer_address_and_contact(pe)
    assert "ADDR-SI" not in str(out) and "ADDR-SO" not in str(out)
    assert ("Sales Invoice", SI) not in pay.loaded and ("Sales Order", SO) not in pay.loaded


def test_the_preflight_uses_a_readable_order(pay):
    for dt, name in (("Customer", "CUST-1"), ("Sales Invoice", SI), ("Sales Order", SO)):
        pay.allow(dt, "read", name)
    pay.allow("Customer", "write", "CUST-1")
    pay.allow("Payment Entry", "write", PE)
    pe = pay.frappe.get_doc("Payment Entry", PE)
    out = _pa()._ensure_customer_address_and_contact(pe)
    assert "ADDR-SO" in str(out["fixed"])


def test_the_quotation_trace_skips_unreadable_links(pay):
    pay.add("Quotation", "QTN-1", customer_address="ADDR-Q")
    pay.docs[("Sales Order", SO)]["items"] = [SimpleNamespace(prevdoc_docname="QTN-1")]
    pe = pay.frappe.get_doc("Payment Entry", PE)
    assert _pa()._trace_to_quotation(pe) is None
    for dt, name in (("Sales Invoice", SI), ("Sales Order", SO)):
        pay.allow(dt, "read", name)
    assert _pa()._trace_to_quotation(pe) is None
    pay.allow("Quotation", "read", "QTN-1")
    assert _pa()._trace_to_quotation(pe).name == "QTN-1"


# --------------------------------------------------------------- R&D agent ----

@pytest.fixture()
def rnd(monkeypatch):
    world = World(monkeypatch)
    world.add("TDS Product Specification", "TDS-9", item_code="0302", cas_number="SECRET-CAS")
    world.add("BOM", "BOM-0302-001", items=[SimpleNamespace(item_code="SECRET-RM", item_name="x", qty=1,
                                                           uom="Kg", rate=1)])
    world.add("BOM Creator", "BC-1", item_code="0302", status="Draft", items=[])
    return world


def _rnd():
    from raven_ai_agent.agents.rnd_agent import RnDAgent

    return RnDAgent(AUTHOR)


def test_tds_details_ask_read_first(rnd):
    out = _rnd().get_tds_details("TDS-9")
    assert out == {"success": False, "error": _cg().sentence("TDS Product Specification", "read")}
    rnd.allow("TDS Product Specification", "read", "TDS-9")
    assert _rnd().get_tds_details("TDS-9")["cas_number"] == "SECRET-CAS"


def test_the_formulation_bom_asks_read_first(rnd):
    rnd.frappe.get_value = lambda *a, **k: SimpleNamespace(name="BOM-0302-001", item="0302", quantity=1,
                                                          get=lambda k, d=None: d)
    out = _rnd().get_formulation("0302")
    assert out["success"] is False and "SECRET-RM" not in str(out)
    rnd.allow("BOM", "read", "BOM-0302-001")
    assert "SECRET-RM" in str(_rnd().get_formulation("0302"))


def test_bom_details_ask_read_on_the_bom_or_creator(rnd, monkeypatch):
    import raven_ai_agent.api.bom_fixer as bf

    monkeypatch.setattr(bf, "get_bom_details", lambda n: {"success": True, "item": "0302", "status_text": "Draft",
                                                          "items": [{"item_code": "SECRET-RM"}]})
    out = _rnd()._get_bom_or_creator("BOM-0302-001")
    assert out == "🚫 " + _cg().sentence("BOM", "read")
    rnd.allow("BOM", "read", "BOM-0302-001")
    assert "SECRET-RM" in _rnd()._get_bom_or_creator("BOM-0302-001")


def test_the_preflight_skips_an_unreadable_order_behind_a_readable_invoice(pay):
    for dt, name in (("Customer", "CUST-1"), ("Sales Invoice", SI)):
        pay.allow(dt, "read", name)
    pay.allow("Customer", "write", "CUST-1")
    pay.allow("Payment Entry", "write", PE)
    pe = pay.frappe.get_doc("Payment Entry", PE)
    out = _pa()._ensure_customer_address_and_contact(pe)
    assert "ADDR-SO" not in str(out) and ("Sales Order", SO) not in pay.loaded
    assert "ADDR-SI" in str(out["fixed"])
