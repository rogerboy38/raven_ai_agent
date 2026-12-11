"""TASKS-501 F9: `complete workflow <QTN>` asks every step's right before
step 1, the Work Orders it creates and the BOMs they read included: without
Work Order create or BOM read nothing runs (no Quotation submit, no Sales
Order made first).

DB-free (tests/conftest.py, tests/t501_fakes.py); no network.
"""

import pytest

from t501_fakes import AUTHOR, World

QTN = "SAL-QTN-2026-00042"
ALL = [("Quotation", "read", QTN), ("Quotation", "submit", QTN), ("Sales Order", "create", None),
       ("Sales Order", "submit", None), ("Work Order", "create", None), ("BOM", "read", None),
       ("Delivery Note", "create", None), ("Delivery Note", "submit", None), ("Sales Invoice", "create", None)]


@pytest.fixture()
def w(monkeypatch):
    world = World(monkeypatch)
    from raven_ai_agent.api import workflows

    world.ran = []
    monkeypatch.setattr(workflows, "complete_workflow_to_invoice",
                        lambda q, dry_run=False: world.ran.append((q, dry_run)) or {"success": True, "message": "ok"})
    return world


def _route(text):
    from raven_ai_agent.api import chat_guard
    from raven_ai_agent.api.command_router import CommandRouterMixin

    r = CommandRouterMixin()
    r.user = AUTHOR
    r._dispatch_handlers = lambda *a, **k: None
    with chat_guard.chat_scope(AUTHOR, "CH-1", "r"):
        return r.execute_workflow_command(text)


def _grant(w, skip=None):
    for dt, pt, doc in ALL:
        if (dt, pt, doc) != skip:
            w.allow(dt, pt, doc)


@pytest.mark.parametrize("skip", [("Work Order", "create", None), ("BOM", "read", None)])
def test_without_work_order_create_or_bom_read_nothing_runs(w, skip):
    from raven_ai_agent.api import chat_guard

    _grant(w, skip)
    out = _route(f"!complete workflow {QTN}")
    assert out == {"success": False, "error": chat_guard.sentence(skip[0], skip[1])} and w.ran == []


def test_with_every_right_it_runs_once_confirmed(w):
    _grant(w)
    _route(f"!complete workflow {QTN}")
    assert w.ran == [(QTN, False)]
