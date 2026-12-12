"""TASKS-511 F9 (ruled): chat does not pick lots for a Delivery Note.

- In chat, when an item of the Delivery Note carries lots (or serial
  numbers), the note is inserted as a draft with no lot and no bundle, and
  the answer says that a person picks the lots in the form. It is not
  submitted. This holds for the three chat paths that make one: the
  workflow executor (``delivery note from sales order``, the complete
  workflow), the follow-up agent (``delivery <SO>``) and step 6 of the
  workflow orchestrator (``run <SO>``).
- ``auto_assign_batches`` is not called inside a chat scope; outside chat
  (the REST twins) it runs as before, and its bundle insert no longer
  ignores permissions.
- An item that carries no lot: as today (created and submitted).

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from t501_fakes import AUTHOR, FakeDoc, fake_module
from test_t501_a1_workflow_executor import SO, _ex, w  # noqa: F401  (w is a fixture)

APP = Path(__file__).resolve().parent.parent / "raven_ai_agent"
DN = "NEW-DELIVERY-NOTE-1"  # the fake's name for the first insert


def _cg():
    from raven_ai_agent.api import chat_guard

    return chat_guard


def _dn_items(world, monkeypatch, *codes):
    def make_delivery_note(name):
        rows = [types.SimpleNamespace(item_code=c, qty=1, warehouse="WH", batch_no=None, idx=i + 1,
                                      serial_and_batch_bundle=None)
                for i, c in enumerate(codes)]
        world.made["dn"] = FakeDoc(world, "Delivery Note", None, items=rows)
        return world.made["dn"]

    fake_module(monkeypatch, "erpnext.selling.doctype.sales_order.sales_order",
                make_delivery_note=make_delivery_note)


def _items(world):
    world.add("Item", "LOT-ITEM", has_batch_no=1, has_serial_no=0)
    world.add("Item", "SERIAL-ITEM", has_batch_no=0, has_serial_no=1)
    world.add("Item", "PLAIN-ITEM", has_batch_no=0, has_serial_no=0)


def _rights(world):
    world.allow("Sales Order", "read", SO)
    world.allow("Delivery Note", "create")
    world.allow("Bin", "read")  # TASKS-511 F2: the stock check asks it
    world.rights.add(("Delivery Note", "submit", DN))
    world.rights.add(("Delivery Note", "write", DN))


def _in_chat(fn, *a, **k):
    cg = _cg()
    with cg.chat_scope(AUTHOR, "CH-1", "bot", bot=None):
        cg.gate(True, "x", {}, "x", "")  # a confirmed command
        return fn(*a, **k)


@pytest.fixture()
def assign(w, monkeypatch):  # noqa: F811
    from raven_ai_agent.api import workflows

    m = MagicMock(return_value={"assigned": 1, "issues": []})
    monkeypatch.setattr(workflows, "_auto_assign_batches", m)
    _items(w)
    _rights(w)
    return m


def _actions(world, doctype="Delivery Note"):
    return [a for a, dt, *_ in world.writes if dt == doctype]


# ------------------------------------------------------ workflow executor ----

@pytest.mark.parametrize("codes,named", [
    (("LOT-ITEM",), "LOT-ITEM"),
    (("SERIAL-ITEM",), "SERIAL-ITEM"),
    (("PLAIN-ITEM", "LOT-ITEM"), "LOT-ITEM"),
    (("LOT-ITEM", "LOT-ITEM", "SERIAL-ITEM"), "LOT-ITEM, SERIAL-ITEM"),  # mutant F9.9
])
def test_executor_in_chat_leaves_a_draft_with_no_lot(w, monkeypatch, assign, codes, named):  # noqa: F811
    _dn_items(w, monkeypatch, *codes)
    out = _in_chat(_ex().create_delivery_note_from_sales_order, SO, confirm=True)
    assert out["message"] == _cg().DN_LOTS_IN_FORM.format(dn=DN, items=named)
    assert out["draft"] is True and out["name"] == DN
    assert _actions(w) == ["insert"]  # no save, no submit
    assert not assign.called
    assert all(r.batch_no is None and r.serial_and_batch_bundle is None for r in w.made["dn"].items)
    assert _actions(w, "Serial and Batch Bundle") == []
    assert w.db.commit.called  # mutant F9.10: the draft is kept, as the other path keeps its note


def test_executor_in_chat_plain_item_as_today_without_picking(w, monkeypatch, assign):  # noqa: F811
    _dn_items(w, monkeypatch, "PLAIN-ITEM")
    out = _in_chat(_ex().create_delivery_note_from_sales_order, SO, confirm=True)
    assert _actions(w) == ["insert", "submit"] and "Submitted" in out["message"]
    assert not assign.called


def test_executor_outside_chat_still_assigns_as_before(w, monkeypatch, assign):  # noqa: F811
    _dn_items(w, monkeypatch, "LOT-ITEM")
    _ex().create_delivery_note_from_sales_order(SO, confirm=True)
    assert assign.called
    assert _actions(w) == ["insert", "save", "submit"]


# ------------------------------------------------------- follow-up agent ----

def _fu_so(world):
    world.docs[("Sales Order", SO)].update(
        delivery_status="Not Delivered",
        items=[types.SimpleNamespace(item_code="X", warehouse="WH", qty=1, delivered_qty=0)])
    world.db.get_value.side_effect = lambda dt, name=None, field=None, *a, **k: (
        5 if dt == "Bin" else world._get_value(dt, name, field, *a, **k))


@pytest.mark.parametrize("code,draft", [("LOT-ITEM", True), ("PLAIN-ITEM", False)])
def test_followup_delivery_in_chat(w, monkeypatch, assign, code, draft):  # noqa: F811
    from raven_ai_agent.agents.sales_order_followup_agent import SalesOrderFollowupAgent

    _fu_so(w)
    _dn_items(w, monkeypatch, code)
    out = _in_chat(SalesOrderFollowupAgent(AUTHOR).create_delivery_note, SO)
    if draft:
        assert out["message"] == _cg().DN_LOTS_IN_FORM.format(dn=DN, items=code)
        assert _actions(w) == ["insert"]
    else:
        assert _actions(w) == ["insert", "submit"] and "created" in out["message"]


# -------------------------------------------------- orchestrator, step 6 ----

@pytest.mark.parametrize("code,draft", [("LOT-ITEM", True), ("PLAIN-ITEM", False)])
def test_orchestrator_step_6_in_chat(w, monkeypatch, assign, code, draft):  # noqa: F811
    from raven_ai_agent.agents.workflow_orchestrator import WorkflowOrchestrator

    _fu_so(w)
    _dn_items(w, monkeypatch, code)
    orch = WorkflowOrchestrator(AUTHOR)
    so = FakeDoc(w, "Sales Order", SO, **w.docs[("Sales Order", SO)])
    out = _in_chat(orch._step_6_delivery_note, so)
    if draft:
        assert out["success"] is False and out["dn_name"] == DN
        assert out["note"] == _cg().DN_LOTS_IN_FORM.format(dn=DN, items=code)
        assert _actions(w) == ["insert"]
        msg = orch._build_pipeline_response([out], {"so_name": SO})["message"]
        assert out["note"] in msg  # the whole sentence, not cut at 80
    else:
        assert out["success"] is True and _actions(w) == ["insert", "submit"]


# ------------------------------------------------- auto_assign_batches ----

def test_auto_assign_batches_is_not_called_on_a_chat_path():
    """Its only caller left is the executor's branch outside chat (and the
    queue worker, which nothing enqueues)."""
    src = (APP / "api" / "workflows.py").read_text()
    body = src.split("def create_delivery_note_from_sales_order", 1)[1].split("\n    def ", 1)[0]
    assert "if chat_guard.current() is None:\n                batch_result = _auto_assign_batches(dn)" in body


def test_the_bundle_insert_asks_the_callers_right(w, monkeypatch):  # noqa: F811
    from raven_ai_agent.api import smart_delivery

    fake_module(monkeypatch, "raven_ai_agent.api.cache_layer",
                get_item_meta=lambda code: {"has_batch_no": 1},
                get_available_batches=lambda code, wh: [{"batch_no": "B-1", "batch_qty": 10}])
    row = types.SimpleNamespace(item_code="LOT-ITEM", qty=2, warehouse="WH", batch_no=None, idx=1)
    dn = types.SimpleNamespace(doctype="Delivery Note", items=[row])
    out = smart_delivery.auto_assign_batches(dn)
    assert out["assigned"] == 1
    [(action, doctype, _name, kw)] = w.writes
    assert (action, doctype) == ("insert", "Serial and Batch Bundle") and kw == {}
    assert "ignore_permissions" not in (APP / "api" / "smart_delivery.py").read_text()
