"""TASKS-502 A7.2: the stock ledger read by chat answers what was asked
(item, period, warehouse), with the author's read rights, or says which
filter it cannot honour and lists nothing. The other read handlers of
api/handlers/manufacturing.py apply the item / order the message names.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network.
"""

import datetime as dt

import pytest

from t501_fakes import World

TODAY = dt.date(2026, 12, 11)


@pytest.fixture()
def w(monkeypatch):
    world = World(monkeypatch)
    world.allow("Stock Ledger Entry", "read")
    world.add("Item", "0302", has_variants=0)
    world.allow("Item", "read", "0302")
    world.calls = []

    def get_list(doctype, **kw):
        world.calls.append((doctype, kw))
        if doctype == "Item":
            return [{"name": "0302-A"}, {"name": "0302-B"}]
        return [{"item_code": "0302", "warehouse": "WH-2", "posting_date": "2026-12-02", "actual_qty": 5,
                 "qty_after_transaction": 9, "voucher_type": "Stock Entry", "voucher_no": "SE-1"},
                {"item_code": "0302", "warehouse": "WH-1", "posting_date": "2026-12-01", "actual_qty": -2,
                 "qty_after_transaction": 4, "voucher_type": "Delivery Note", "voucher_no": "DN-1"}]

    world.frappe.get_list.side_effect = get_list
    return world


def _l():
    from raven_ai_agent.api import stock_ledger_chat

    return stock_ledger_chat


def _sle_filters(w):
    return [kw for d, kw in w.calls if d == "Stock Ledger Entry"]


def test_item_and_this_month_are_applied_and_grouped_by_warehouse(w):
    out = _l().stock_ledger("show stock ledger item 0302 this month", today=TODAY)
    (kw,) = _sle_filters(w)
    assert ["item_code", "in", ["0302"]] in kw["filters"]
    assert ["posting_date", "between", ["2026-12-01", "2026-12-11"]] in kw["filters"]
    assert not any(f[0] == "warehouse" for f in kw["filters"])
    assert kw["limit_page_length"] == _l().ROW_CAP + 1
    assert out["exact"] is True and out["message"].index("**WH-1**") < out["message"].index("**WH-2**")
    assert "every warehouse you may read" in out["message"]
    # each line shows its own row (not the last row read)
    assert "DN-1" in out["message"].split("**WH-2**")[0] and "SE-1" in out["message"].split("**WH-2**")[1]
    assert "SE-1" not in out["message"].split("**WH-2**")[0]


@pytest.mark.parametrize("text,frm,to", [
    ("stock ledger item 0302 today", "2026-12-11", "2026-12-11"),
    ("stock ledger item 0302 hoy", "2026-12-11", "2026-12-11"),
    ("stock ledger item 0302 esta semana", "2026-12-07", "2026-12-11"),
    ("stock ledger item 0302 last month", "2026-11-01", "2026-11-30"),
    ("stock ledger item 0302 ayer", "2026-12-10", "2026-12-10"),
    ("stock ledger item 0302 from 2026-03-01 to 2026-03-31", "2026-03-01", "2026-03-31"),
])
def test_periods(w, text, frm, to):
    _l().stock_ledger(text, today=TODAY)
    (kw,) = _sle_filters(w)
    assert ["posting_date", "between", [frm, to]] in kw["filters"]


@pytest.mark.parametrize("text", ["stock ledger item 0302 in march", "stock ledger item 0302 since 11/2026",
                                  "stock ledger item 0302 from 2026-04-01 to 2026-03-01", "stock ledger item 0302 Q3"])
def test_a_period_it_cannot_read_lists_nothing(w, text):
    out = _l().stock_ledger(text, today=TODAY)
    assert out["success"] is False and "cannot read that period" in out["error"] and _sle_filters(w) == []


def test_no_item_lists_nothing(w):
    out = _l().stock_ledger("show stock ledger this month", today=TODAY)
    assert out["error"] == _l().NO_ITEM and _sle_filters(w) == []


def test_a_template_lists_its_variants_and_says_so(w):
    w.docs[("Item", "0302")]["has_variants"] = 1
    out = _l().stock_ledger("stock ledger item 0302", today=TODAY)
    (kw,) = _sle_filters(w)
    assert ["item_code", "in", ["0302-A", "0302-B"]] in kw["filters"]
    assert "template" in out["message"] and "2 variant" in out["message"]
    assert not any(f[0] == "posting_date" for f in kw["filters"]) and "none named" in out["message"]


def test_a_named_warehouse_is_checked_and_applied(w):
    from raven_ai_agent.api import chat_guard

    with pytest.raises(chat_guard.ChatRefused):
        _l().stock_ledger("stock ledger item 0302 warehouse Stores - X this month", today=TODAY)
    w.allow("Warehouse", "read", "Stores - X")
    _l().stock_ledger("stock ledger item 0302 warehouse Stores - X this month", today=TODAY)
    (kw,) = _sle_filters(w)
    assert ["warehouse", "=", "Stores - X"] in kw["filters"]


@pytest.mark.parametrize("missing", [("Stock Ledger Entry", "read", None), ("Item", "read", "0302")])
def test_read_rights(w, missing):
    from raven_ai_agent.api import chat_guard

    if missing[2] is None:
        w.doctype_rights.discard(missing[:2])
    else:
        w.rights.discard(missing)
    with pytest.raises(chat_guard.ChatRefused):
        _l().stock_ledger("stock ledger item 0302 this month", today=TODAY)
    assert _sle_filters(w) == []


def test_the_handler_routes_ledger_requests_and_answers_a_refusal(w):
    from raven_ai_agent.api import chat_guard
    from raven_ai_agent.api.handlers.manufacturing import ManufacturingMixin

    w.doctype_rights.discard(("Stock Ledger Entry", "read"))
    out = ManufacturingMixin()._handle_manufacturing_commands("show stock ledger item 0302", "show stock ledger item 0302")
    assert out == {"success": False, "error": chat_guard.sentence("Stock Ledger Entry", "read")}


def test_no_built_in_warehouse_default_left():
    from pathlib import Path

    src = (Path(__file__).resolve().parent.parent / "raven_ai_agent/api/handlers/manufacturing.py").read_text()
    seg = src[src.index("# Stock Ledger (TASKS-502 A7.2)"):src.index("# List Batches")]
    assert "FG to Sell" not in seg


@pytest.mark.parametrize("text,doctype,key,value", [
    ("show work orders for SO-00752", "Work Order", "sales_order", ["like", "SO-00752%"]),
    ("show work orders item 0302", "Work Order", "production_item", "0302"),
    ("list batch for 0302", "Batch", "item", "0302"),
    ("bom cost for 0302", "BOM", "item", "0302"),
])
def test_other_read_handlers_apply_the_named_filter(w, text, doctype, key, value):
    from raven_ai_agent.api.handlers.manufacturing import ManufacturingMixin

    w.frappe.get_list.side_effect = lambda dt_, **kw: w.calls.append((dt_, kw)) or []
    ManufacturingMixin()._handle_manufacturing_commands(text, text.lower())
    kws = [kw for d, kw in w.calls if d == doctype]
    assert kws and kws[0]["filters"][key] == value
