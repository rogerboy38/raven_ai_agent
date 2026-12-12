"""TASKS-511 F2 (second read, SF-1): stock quantities in chat answers ask
Bin read.

Nine chat-reachable sites read ``Bin.actual_qty`` raw and showed it with no
Bin read check ("Need X, Available Y" for a Sales Order reader). Now they read
through ``chat_guard.stock_qty``: without Bin read the answer shows
``STOCK_NOT_READABLE`` in place of the quantity (no number, no ✅/❌ verdict),
the rest unchanged. Where the quantity decides a write (the Material Request
from a Sales Order, the Delivery Note shortage check in the follow-up agent
and in the orchestrator's step 6), the command asks NO new right (Hugh's
ruling, SF-A): it runs its stock check as before, and without Bin read it
shows no figure: a shortage refusal names the short item and warehouse, and
the Material Request preview names each item with the sentence in place of
the quantity (the document keeps its quantities). With Bin read, as before.
D3: the follow-up `status` / `diagnose` inventory line shows the sentence,
not a verdict, when the stock is not readable.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

import types

import pytest

from t501_fakes import AUTHOR, FakeDoc
from test_t501_a1_workflow_executor import w  # noqa: F401  (w is a fixture)
from test_t501_a4_chat_writes import _router
from test_t511_f9_chat_dn_no_lots import _in_chat

WO = "MFG-WO-03726"
SO = "SO-00226"
QTY = 7.25  # a stock quantity no answer prints by chance


def _cg():
    from raven_ai_agent.api import chat_guard

    return chat_guard


def _world(world, bin_read, qty=QTY):
    world.add("Work Order", WO, docstatus=1, wip_warehouse="WIP", required_items=[
        types.SimpleNamespace(item_code="RM-1", required_qty=5, source_warehouse="WH")])
    world.add("Sales Order", SO, docstatus=1, delivery_status="Not Delivered", customer="C-1",
              delivery_date=None, status="To Deliver", grand_total=1, per_delivered=0, per_billed=0,
              items=[types.SimpleNamespace(item_code="FG-1", item_name="FG", warehouse="WH", qty=5,
                                           delivered_qty=0)])
    world.allow("Work Order", "read", WO)
    world.allow("Sales Order", "read", SO)
    world.allow("Delivery Note", "create")
    world.allow("Material Request", "create")
    if bin_read:
        world.allow("Bin", "read")
    world.db.get_value.side_effect = lambda dt, name=None, field=None, *a, **k: (
        qty if dt == "Bin" else world._get_value(dt, name, field, *a, **k))


def _handler(world, text):
    r = _router(world)
    return _in_chat(r._dispatch_handlers, text, text.lower(), False)


def _mfg_check(world):
    from raven_ai_agent.agents.manufacturing_agent import ManufacturingAgent

    return _in_chat(ManufacturingAgent(AUTHOR).check_materials_availability, WO)


def _fu(method):
    def call(world):
        from raven_ai_agent.agents import sales_order_followup_agent as fu

        world.monkeypatch.setattr(fu, "resolve_document_name_safe", lambda dt, n: n, raising=False)
        return _in_chat(getattr(fu.SalesOrderFollowupAgent(AUTHOR), method), SO)
    return call


READS = {
    "reserve stock (handler)": lambda world: _handler(world, f"reserve stock {WO}"),
    "material status (handler)": lambda world: _handler(world, f"material status {WO}"),
    "check inventory (handler)": lambda world: _handler(world, f"check inventory {SO}"),
    "check materials (manufacturing agent)": _mfg_check,
    "so status (follow-up)": _fu("get_so_status"),
    "check inventory (follow-up)": _fu("check_inventory"),
}


@pytest.fixture()
def mp(w, monkeypatch):  # noqa: F811
    w.monkeypatch = monkeypatch
    return w


@pytest.mark.parametrize("site", sorted(READS))
def test_without_bin_read_the_quantity_is_not_shown(mp, site):
    _world(mp, bin_read=False)
    out = str(READS[site](mp))
    assert _cg().STOCK_NOT_READABLE in out
    assert str(QTY) not in out and "Available 0" not in out and "Have 0" not in out
    assert "✅" not in out


@pytest.mark.parametrize("site", sorted(READS))
def test_with_bin_read_the_quantity_is_shown(mp, site):
    _world(mp, bin_read=True)
    out = str(READS[site](mp))
    shown = "✅ RM-1: 5" if site.startswith("reserve") else str(QTY)  # enough stock: the need is listed
    assert shown in out and _cg().STOCK_NOT_READABLE not in out


def test_check_inventory_answer_without_bin_read(mp):
    """The failing input: Sales Order read, no Bin read."""
    _world(mp, bin_read=False)
    out = _handler(mp, f"check inventory {SO}")
    assert out["success"] is True
    assert f"FG-1: Need 5, Available {_cg().STOCK_NOT_READABLE}" in out["message"]
    assert "Some items need to be purchased" not in out["message"]


def test_material_check_summary_claims_no_shortage_without_bin_read(mp):
    _world(mp, bin_read=False)
    out = _mfg_check(mp)
    assert out["all_available"] is False and "Some materials are short" not in out["message"]


def test_follow_up_check_inventory_recommends_nothing_without_bin_read(mp):
    _world(mp, bin_read=False)
    out = _fu("check_inventory")(mp)
    assert out["all_available"] is False and "Material Request" not in out["recommendation"]


def _fu_dn(world):
    from raven_ai_agent.agents.sales_order_followup_agent import SalesOrderFollowupAgent

    return _in_chat(SalesOrderFollowupAgent(AUTHOR).create_delivery_note, SO)


def _orch_dn(world):
    from raven_ai_agent.agents.workflow_orchestrator import WorkflowOrchestrator

    so = FakeDoc(world, "Sales Order", SO, **world.docs[("Sales Order", SO)])
    return _in_chat(WorkflowOrchestrator(AUTHOR)._step_6_delivery_note, so)


WRITES = {
    "material request (handler)": lambda world: _handler(world, f"create material request {SO}"),
    "delivery note (follow-up)": _fu_dn,
    "delivery note (orchestrator step 6)": _orch_dn,
}


SHORT = 2.75  # less than the order's 5


@pytest.mark.parametrize("site", sorted(WRITES))
@pytest.mark.parametrize("bin_read", [False, True])
def test_a_write_asks_no_new_right(mp, site, bin_read):
    _world(mp, bin_read=bin_read, qty=SHORT)
    out = str(WRITES[site](mp))
    assert _cg().sentence("Bin", "read") not in out
    assert any(dt == "Bin" for (dt, *_r), _k in mp.db.get_value.call_args_list)  # the check runs


NO_FIGURE_SITES = ["delivery note (follow-up)", "delivery note (orchestrator step 6)", "material request (handler)"]


@pytest.mark.parametrize("site", NO_FIGURE_SITES)
def test_a_shortage_without_bin_read_names_the_item_and_no_figure(mp, site):
    _world(mp, bin_read=False, qty=SHORT)
    out = WRITES[site](mp)
    if site.startswith("material request"):
        text = out["preview"]
        assert out["requires_confirmation"] is True and "FG-1" in text
        assert "2.25" not in text and "FG-1: quantity from stock " + _cg().STOCK_NOT_READABLE in text
    else:
        text = out["error"]
        assert out["success"] is False and "FG-1" in text and "WH" in text
    assert _cg().STOCK_NOT_READABLE in text
    assert str(SHORT) not in text and "need" not in text and "have" not in text
    assert mp.writes == []


@pytest.mark.parametrize("site", ["delivery note (follow-up)", "delivery note (orchestrator step 6)"])
def test_a_shortage_with_bin_read_shows_the_figures(mp, site):
    _world(mp, bin_read=True, qty=SHORT)
    text = WRITES[site](mp)["error"]
    assert f"have {SHORT}" in text and "need 5" in text and _cg().STOCK_NOT_READABLE not in text


def test_the_material_request_preview_with_bin_read_shows_the_quantity_to_request(mp):
    _world(mp, bin_read=True, qty=SHORT)
    out = _handler(mp, f"create material request {SO}")
    assert out["requires_confirmation"] is True
    assert "FG-1: 2.25" in out["preview"] and _cg().STOCK_NOT_READABLE not in out["preview"]
    assert mp.writes == []


def test_the_material_request_document_keeps_its_quantities(mp):
    """The confirmed write is unchanged: the document holds the order's
    quantity minus the stock, without and with Bin read alike."""
    rows = {}
    for bin_read in (False, True):
        _world(mp, bin_read=bin_read, qty=SHORT)
        mp.allow("Material Request", "create")
        r = _router(mp)
        _in_chat(r._dispatch_handlers, f"create material request {SO}", f"create material request {SO}", True)
        import frappe

        docs = [c.args[0] for c in frappe.get_doc.call_args_list
                if c.args and isinstance(c.args[0], dict) and c.args[0].get("doctype") == "Material Request"]
        assert [(d[0], d[1]) for d in mp.writes] == [("insert", "Material Request")]
        rows[bin_read] = [(i["item_code"], i["qty"]) for i in docs[-1]["items"]]
        mp.writes.clear()
    assert rows[False] == rows[True] == [("FG-1", 5 - SHORT)]


def _status_line(world, text):
    from raven_ai_agent.agents import sales_order_followup_agent as fu

    world.monkeypatch.setattr(fu, "resolve_document_name_safe", lambda dt, n: n, raising=False)
    out = _in_chat(fu.SalesOrderFollowupAgent(AUTHOR).process_command, text)
    [line] = [x for x in str(out).splitlines() if "Inventory:" in x]
    return line.strip()


@pytest.mark.parametrize("text", [f"status {SO}", f"diagnose {SO}"])
@pytest.mark.parametrize("bin_read,qty,verdict", [
    (False, QTY, "Inventory: not readable by you / sin permiso de lectura"),
    (False, SHORT, "Inventory: not readable by you / sin permiso de lectura"),
    (True, QTY, "Inventory: ✅ Sufficient"),
    (True, SHORT, "Inventory: ❌ Insufficient"),
])
def test_the_status_inventory_line(mp, text, bin_read, qty, verdict):
    """D3: no false "Insufficient" when the stock is not readable."""
    _world(mp, bin_read=bin_read, qty=qty)
    assert _status_line(mp, text) == verdict


def test_the_item_rows_carry_no_quantity_and_no_verdict_without_bin_read(mp):
    """The structured rows the answers carry (kills S9, S11, S15)."""
    _world(mp, bin_read=False)
    nr = _cg().STOCK_NOT_READABLE
    [mfg] = _mfg_check(mp)["items"]
    [inv] = _fu("check_inventory")(mp)["items"]
    [status] = _fu("get_so_status")(mp)["inventory_details"]
    assert mfg["available_qty"] == nr and inv["available_qty"] == nr
    assert status["available_qty"] == nr and status["sufficient"] is False
