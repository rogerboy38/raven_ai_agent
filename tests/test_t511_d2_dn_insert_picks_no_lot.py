"""TASKS-511 D2 (site run, F9): ERPNext's insert must not pick a lot either.

``make_delivery_note`` leaves ``batch_no`` empty but sets the rows'
``use_serial_batch_fields`` from Stock Settings; then the insert's validate
(``set_missing_item_details`` -> ``get_item_details`` -> ``update_stock``)
fills ``batch_no`` by Stock Settings ``pick_serial_and_batch_based_on`` when
``auto_create_serial_and_batch_bundle_for_outward`` is on and the row uses
the serial/batch fields. In chat, before the insert, the rows of lot items
now get no lot, no serial number, no bundle and ``use_serial_batch_fields``
0, so that validate picks none. Should anything still put one there, it is
cleared and the draft saved once with the author's write right.

``PickingDN`` stands for ERPNext: its insert fills ``batch_no`` on the rows
that use the serial/batch fields (``always=True``: on every lot row).

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

import types

import pytest

from t501_fakes import AUTHOR, FakeDoc, fake_module
from test_t501_a1_workflow_executor import SO, _ex, w  # noqa: F401  (w is a fixture)
from test_t511_f9_chat_dn_no_lots import DN, _actions, _fu_so, _in_chat, _items, _rights, assign  # noqa: F401


class PickingDN(FakeDoc):
    def insert(self, *a, **kw):
        out = super().insert(*a, **kw)
        for row in self.items:
            lot_item = row.item_code in ("LOT-ITEM", "SERIAL-ITEM")
            if lot_item and (row.use_serial_batch_fields or self._world.pick_always):
                setattr(row, self._world.pick_field, self._world.pick_value)
        return out


def _dn(world, monkeypatch, *codes, always=False, field="batch_no", value="B-FIFO-1", preset=None):
    world.pick_always, world.pick_field, world.pick_value = always, field, value

    def make_delivery_note(name):
        rows = [types.SimpleNamespace(**{**dict(item_code=c, qty=1, warehouse="WH", batch_no=None, serial_no=None,
                                                serial_and_batch_bundle=None, use_serial_batch_fields=1,
                                                idx=i + 1), **(preset or {})})
                for i, c in enumerate(codes)]
        world.made["dn"] = PickingDN(world, "Delivery Note", None, items=rows)
        return world.made["dn"]

    fake_module(monkeypatch, "erpnext.selling.doctype.sales_order.sales_order",
                make_delivery_note=make_delivery_note)


def _lot_rows_clean(world):
    rows = [r for r in world.made["dn"].items if r.item_code != "PLAIN-ITEM"]
    return all(r.batch_no is None and r.serial_no is None and r.serial_and_batch_bundle is None
               and r.use_serial_batch_fields == 0 for r in rows)


def _plain_untouched(world):
    return all(r.use_serial_batch_fields == 1 for r in world.made["dn"].items if r.item_code == "PLAIN-ITEM")


def _executor(world):
    return _in_chat(_ex().create_delivery_note_from_sales_order, SO, confirm=True)


def _followup(world):
    from raven_ai_agent.agents.sales_order_followup_agent import SalesOrderFollowupAgent

    _fu_so(world)
    return _in_chat(SalesOrderFollowupAgent(AUTHOR).create_delivery_note, SO)


def _orchestrator(world):
    from raven_ai_agent.agents.workflow_orchestrator import WorkflowOrchestrator

    _fu_so(world)
    so = FakeDoc(world, "Sales Order", SO, **world.docs[("Sales Order", SO)])
    return _in_chat(WorkflowOrchestrator(AUTHOR)._step_6_delivery_note, so)


PATHS = {"executor": _executor, "followup": _followup, "orchestrator": _orchestrator}


@pytest.mark.parametrize("path", sorted(PATHS))
def test_the_insert_picks_no_lot_on_lot_rows(w, monkeypatch, assign, path):  # noqa: F811
    _dn(w, monkeypatch, "PLAIN-ITEM", "LOT-ITEM", "SERIAL-ITEM")
    PATHS[path](w)
    assert _actions(w) == ["insert"]  # no save needed, no submit
    assert _lot_rows_clean(w) and _plain_untouched(w)


@pytest.mark.parametrize("path", sorted(PATHS))
def test_a_lot_put_on_anyway_is_cleared_and_the_draft_saved_once(w, monkeypatch, assign, path):  # noqa: F811
    _dn(w, monkeypatch, "LOT-ITEM", always=True)
    PATHS[path](w)
    assert _actions(w) == ["insert", "save"]
    assert _lot_rows_clean(w)


@pytest.mark.parametrize("field", ["serial_no", "serial_and_batch_bundle"])
@pytest.mark.parametrize("path", sorted(PATHS))
def test_a_serial_or_bundle_from_the_mapping_is_cleared_before_insert(w, monkeypatch, assign, path, field):  # noqa: F811
    _dn(w, monkeypatch, "LOT-ITEM", preset={field: "PRESET-1"})
    PATHS[path](w)
    assert _actions(w) == ["insert"] and _lot_rows_clean(w)


@pytest.mark.parametrize("field", ["serial_no", "serial_and_batch_bundle"])
def test_a_serial_or_bundle_put_on_by_the_insert_is_cleared(w, monkeypatch, assign, field):  # noqa: F811
    _dn(w, monkeypatch, "SERIAL-ITEM", always=True, field=field, value="X-1")
    _executor(w)
    assert _actions(w) == ["insert", "save"] and _lot_rows_clean(w)


def test_without_the_write_right_the_cleanup_is_refused_not_skipped(w, monkeypatch, assign):  # noqa: F811
    _dn(w, monkeypatch, "LOT-ITEM", always=True)
    w.rights.discard(("Delivery Note", "write", DN))
    out = _executor(w)
    assert _actions(w) == ["insert"]
    assert "permission" in str(out).lower()


def test_plain_items_keep_their_fields_and_are_submitted(w, monkeypatch, assign):  # noqa: F811
    _dn(w, monkeypatch, "PLAIN-ITEM")
    _executor(w)
    assert _actions(w) == ["insert", "submit"] and _plain_untouched(w)


def test_outside_chat_nothing_is_stripped(w, monkeypatch, assign):  # noqa: F811
    _dn(w, monkeypatch, "LOT-ITEM")
    _ex().create_delivery_note_from_sales_order(SO, confirm=True)
    row = w.made["dn"].items[0]
    assert row.use_serial_batch_fields == 1 and row.batch_no == "B-FIFO-1"
