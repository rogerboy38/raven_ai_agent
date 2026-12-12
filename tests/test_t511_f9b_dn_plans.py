"""TASKS-511 F9 (follow-up): the plan says what will be done.

For a Delivery Note whose items carry lots or serial numbers, chat makes a
draft with no lots (F9). The plans now say so instead of "create and
submit": follow-up ``delivery <SO>``, the router's ``delivery note from
sales order <SO>``, ``complete workflow <QTN>`` and step 6 of the
orchestrator's ``run <SO>`` (which then stops there). Plain items: the plan
is unchanged. The source document is read for the plan only when the author
may read it.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

import types
from unittest.mock import MagicMock

import pytest

from test_t501_a1_workflow_executor import QTN, SO, _route, w  # noqa: F401  (w is a fixture)
from test_t501_a4_chat_writes import _stub_writes, chat, pending


def _cg():
    from raven_ai_agent.api import chat_guard

    return chat_guard


def _items(world, code):
    world.add("Item", "LOT-ITEM", has_batch_no=1, has_serial_no=0)
    world.add("Item", "SERIAL-ITEM", has_batch_no=0, has_serial_no=1)
    world.add("Item", "PLAIN-ITEM", has_batch_no=0, has_serial_no=0)
    rows = [types.SimpleNamespace(item_code=code, qty=1)]
    world.docs[("Sales Order", SO)]["items"] = rows
    world.docs.setdefault(("Quotation", QTN), {})["items"] = rows


def _draft(code):
    cg = _cg()
    return cg.DN_DRAFT_EN.format(items=code), cg.DN_DRAFT_ES.format(items=code)


def _dn_rights(world):
    world.allow("Sales Order", "read", SO)
    world.allow("Delivery Note", "create")
    world.allow("Delivery Note", "submit")


CASES = [("LOT-ITEM", True), ("SERIAL-ITEM", True), ("PLAIN-ITEM", False)]


@pytest.mark.parametrize("code,draft", CASES)
def test_followup_delivery_plan(w, monkeypatch, code, draft):  # noqa: F811
    from raven_ai_agent.agents.sales_order_followup_agent import SalesOrderFollowupAgent

    _items(w, code)
    _dn_rights(w)
    agent = SalesOrderFollowupAgent("author@example.invalid")
    m = _stub_writes(monkeypatch, agent, "create_delivery_note")
    monkeypatch.setattr(agent, "_find_sales_order_intelligent", MagicMock(return_value=SO))
    out = chat(agent.process_command, f"delivery {SO}")
    en, es = _draft(code)
    assert (en in out and es in out) is draft
    assert ("create and submit a Delivery Note" in out) is (not draft)
    assert len(pending(w)) == 1 and not m["create_delivery_note"].called


@pytest.mark.parametrize("code,draft", CASES)
def test_router_delivery_plan(w, code, draft):  # noqa: F811
    _items(w, code)
    _dn_rights(w)
    out = _route(f"delivery note from sales order {SO}")
    en, es = _draft(code)
    assert out["plan"] is True
    assert (en in out["message"] and es in out["message"]) is draft
    assert ("and submit it" in out["message"]) is (not draft)
    assert w.writes == []


@pytest.mark.parametrize("code,draft", CASES)
def test_complete_workflow_plan(w, code, draft):  # noqa: F811
    _items(w, code)
    w.allow("Quotation", "read", QTN)
    w.allow("Quotation", "submit", QTN)
    for dt, pt in [("Sales Order", "create"), ("Sales Order", "submit"), ("Work Order", "create"),
                   ("BOM", "read"), ("Delivery Note", "create"), ("Delivery Note", "submit"),
                   ("Sales Invoice", "create")]:
        w.allow(dt, pt)
    out = _route(f"complete workflow {QTN}")
    en, es = _draft(code)
    assert out["plan"] is True
    assert (en in out["message"] and es in out["message"]) is draft
    assert ("create and submit a Delivery Note" in out["message"]) is (not draft)
    assert w.writes == []


@pytest.mark.parametrize("code,draft", [("SERIAL-ITEM", True), ("PLAIN-ITEM", False)])
def test_orchestrator_run_plan_step_6(w, monkeypatch, code, draft):  # noqa: F811
    from raven_ai_agent.agents import workflow_orchestrator as wo

    _items(w, code)
    w.allow("Sales Order", "read", SO)
    for dt, pt in [("Work Order", "create"), ("Work Order", "submit"), ("Stock Entry", "create"),
                   ("Stock Entry", "submit"), ("Sales Order", "submit"), ("Delivery Note", "create"),
                   ("Delivery Note", "submit"), ("Sales Invoice", "create"), ("Sales Invoice", "submit"),
                   ("Payment Entry", "create")]:
        w.allow(dt, pt)
    monkeypatch.setattr(wo, "resolve_document_name_safe", lambda dt, name: SO)
    agent = wo.WorkflowOrchestrator("author@example.invalid")
    m = _stub_writes(monkeypatch, agent, "run_full_cycle")
    out = chat(agent.process_command, f"run {SO}")
    en, es = _draft(code)
    line6 = next(x for x in out.splitlines() if x.strip().startswith("6."))
    if draft:
        assert en in line6 and es in line6 and "the run stops there" in line6
    else:
        assert line6.strip() == "6. " + wo.WorkflowOrchestrator.STEP_TEXT[6]
    assert not m["run_full_cycle"].called


def test_the_plan_reads_no_source_the_author_may_not_read(w):  # noqa: F811
    _items(w, "LOT-ITEM")
    with _cg().chat_scope("author@example.invalid", "CH-1", "bot", bot=None):
        assert _cg().plan_lot_items("Sales Order", SO) == []
    assert ("Sales Order", SO) not in w.loaded
