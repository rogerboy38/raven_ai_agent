"""TASKS-519 F3 (VM3 P3): the handler's work order uses the BOM its plan showed.

``create work order for <item>`` (api/handlers/manufacturing.py) shows
"BOM: <id>" in its plan and picked the BOM again on the confirm
(``_resolve_bom``: default active, any active, the template's). The
dispatcher now stores the BOM the plan showed; the replay uses exactly that
BOM and requires it still exists, is active and is submitted, else the
TASKS-517 sentence (PLANNED_GONE), nothing written, the plan used up. A
typed or unconfirmed command picks the BOM as before.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

import json

import pytest

from t501_fakes import AUTHOR
from test_t501_a4_chat_writes import _router, pending, w  # noqa: F401  (w is a fixture)

ITEM, BOM_A, BOM_B = "P-1", "BOM-P-1-001", "BOM-P-1-002"
TEXT = f"create work order for {ITEM} qty 5"


def _cg():
    from raven_ai_agent.api import chat_guard

    return chat_guard


def _world(world):
    world.add("Item", ITEM)
    world.allow("Item", "read", ITEM)
    for b in (BOM_A, BOM_B):
        world.add("BOM", b, is_active=1, docstatus=1, item=ITEM)
        world.allow("BOM", "read", b)
    world.allow("Work Order", "create")
    world.default = BOM_A
    world.picks = 0

    def get_value(dt, name=None, field=None, *a, **k):
        if dt == "BOM" and isinstance(name, dict):
            world.picks += 1
            return world.default
        return world._get_value(dt, name, field, *a, **k)
    world.db.get_value.side_effect = get_value


def _run(text=None):
    cg = _cg()
    with cg.chat_scope(AUTHOR, "CH-1", "bot", bot=None):
        if text is None:
            text, _p, reply = cg.entry(AUTHOR, "CH-1", "bot", "confirm")
            assert reply is None
        return _router(None).execute_workflow_command(text, channel_id="CH-1")


def _wo_boms():
    import frappe

    return [c.args[0]["bom_no"] for c in frappe.get_doc.call_args_list
            if c.args and isinstance(c.args[0], dict) and c.args[0].get("doctype") == "Work Order"]


def test_the_plan_stores_the_bom_it_showed(w):  # noqa: F811
    _world(w)
    out = _run(TEXT)
    assert out["requires_confirmation"] is True and f"BOM: {BOM_A}" in out["preview"]
    assert json.loads(pending(w)[0])["args"] == {"handler": "_handle_manufacturing_commands", "bom": BOM_A}


def test_the_confirm_uses_the_planned_bom_after_the_default_changed(w):  # noqa: F811
    _world(w)
    _run(TEXT)
    w.default, picks = BOM_B, w.picks
    _run()
    assert _wo_boms() == [BOM_A] and w.picks == picks
    assert [(a, d) for a, d, *_r in w.writes] == [("insert", "Work Order")]


@pytest.mark.parametrize("change", [
    {"docstatus": 2}, {"is_active": 0}, {"docstatus": 0}, "deleted",
])
def test_a_planned_bom_cancelled_deactivated_or_gone_is_refused(w, change):  # noqa: F811
    _world(w)
    _run(TEXT)
    if change == "deleted":
        w.existing.discard(("BOM", BOM_A))
        w.docs.pop(("BOM", BOM_A))
    else:
        w.docs[("BOM", BOM_A)].update(change)
    w.default = BOM_B
    out = _run()
    assert out == {"success": False, "error": _cg().PLANNED_GONE}
    assert _wo_boms() == [] and w.writes == [] and pending(w) == []


def test_a_typed_command_picks_the_bom_as_before(w):  # noqa: F811
    _world(w)
    w.default = BOM_B
    _run("!" + TEXT)
    assert _wo_boms() == [BOM_B] and w.picks >= 1


def test_an_unconfirmed_plan_picks_as_before(w):  # noqa: F811
    _world(w)
    w.default = BOM_B
    out = _run(TEXT)
    assert f"BOM: {BOM_B}" in out["preview"] and w.picks == 1


def test_a_plan_stored_before_this_release_without_a_bom_is_refused(w):  # noqa: F811
    """A plan queued on the old line (args without ``bom``) and confirmed
    after the install: refused, nothing written, the plan used up."""
    _world(w)
    cg = _cg()
    with cg.chat_scope(AUTHOR, "CH-1", "bot", bot=None):
        cg.store("handler", {"handler": "_handle_manufacturing_commands"}, TEXT)
    out = _run()
    assert out == {"success": False, "error": cg.PLANNED_GONE}
    assert _wo_boms() == [] and w.writes == [] and pending(w) == []
