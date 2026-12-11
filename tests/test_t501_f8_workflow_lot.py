"""TASKS-501 F8: `@workflow run <SO>` on a lot-tracked item: the lot is
checked at the plan, before step 1 (no Work Order made, no stock moved
before the refusal). The run grammar takes an optional `lot <L>`; the lot
must be an existing lot of the item the author may read, and the two
manufacture steps finish into it.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network.
"""

from types import SimpleNamespace

import pytest

from t501_fakes import AUTHOR, World

SO = "SO-00888"
ITEM = "0302-T"


@pytest.fixture()
def w(monkeypatch):
    world = World(monkeypatch)
    world.add("Sales Order", SO, items=[SimpleNamespace(item_code=ITEM, qty=5)], docstatus=0)
    world.add("Item", ITEM, has_batch_no=1)
    world.allow("Sales Order", "read", SO)
    for dt, pt in [("Work Order", "create"), ("Work Order", "submit"), ("Stock Entry", "create"),
                   ("Stock Entry", "submit"), ("Sales Order", "submit"), ("Delivery Note", "create"),
                   ("Delivery Note", "submit"), ("Sales Invoice", "create"), ("Sales Invoice", "submit"),
                   ("Payment Entry", "create")]:
        world.allow(dt, pt)
    from raven_ai_agent.agents import workflow_orchestrator as wo

    monkeypatch.setattr(wo, "resolve_document_name_safe", lambda dt, n: n)
    world.steps = []
    for n in (1, 2):
        name = {1: "_step_1_create_mfg_wo", 2: "_step_2_manufacture"}[n]
        monkeypatch.setattr(wo.WorkflowOrchestrator, name,
                            lambda self, *a, _n=n, **k: world.steps.append((_n, k)) or {"success": False, "step": _n})
    return world


def _chat(text):
    from raven_ai_agent.api import chat_guard
    from raven_ai_agent.agents.workflow_orchestrator import WorkflowOrchestrator

    with chat_guard.chat_scope(AUTHOR, "CH-1", "r", bot=None):
        return WorkflowOrchestrator(AUTHOR).process_command(text)


@pytest.mark.parametrize("text", [f"run {SO}", f"!run {SO}", f"dry run {SO}"])
def test_no_lot_on_a_lot_tracked_item_is_refused_at_the_plan(w, text):
    from raven_ai_agent.api import chat_guard

    assert chat_guard.LOT_NEEDED in _chat(text) and w.steps == []
    assert not [k for k in w.cache.data if k.startswith("raven_chat_pending:")]


def test_a_lot_of_another_item_is_refused(w):
    from raven_ai_agent.api import chat_guard

    w.add("Batch", "L-9", item="OTHER")
    w.allow("Batch", "read", "L-9")
    assert chat_guard.LOT_OTHER_ITEM in _chat(f"!run {SO} lot L-9") and w.steps == []


def test_the_named_lot_goes_to_the_manufacture_step(w, monkeypatch):
    from raven_ai_agent.agents import workflow_orchestrator as wo

    w.add("Batch", "L-1", item=ITEM)
    w.allow("Batch", "read", "L-1")
    monkeypatch.setattr(wo.WorkflowOrchestrator, "_step_1_create_mfg_wo",
                        lambda self, *a, **k: w.steps.append((1, k)) or {"success": True, "wo_name": "WO-1"})
    out = _chat(f"run {SO} lot L-1")
    assert "Plan" in out and w.steps == []
    _chat(f"!run {SO} lot L-1")
    assert (2, {"lot": "L-1"}) in w.steps


def test_skipping_both_manufacture_steps_needs_no_lot(w):
    out = _chat(f"run {SO} skip 2,5")
    assert "Plan" in out


def test_outside_chat_the_cycle_is_unchanged(w):
    from raven_ai_agent.agents.workflow_orchestrator import WorkflowOrchestrator

    WorkflowOrchestrator(AUTHOR).run_full_cycle(SO)
    assert w.steps and w.steps[0][0] == 1
