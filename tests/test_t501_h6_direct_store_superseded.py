"""TASKS-501 H6: the three callers that store a plan directly answer
SUPERSEDED instead of the confirm hint when the plan was not kept (the
author's message was superseded, G4/H5). The three callers are the BOM
pipeline dry run, the migration fixer (migrate stage, fix folio) and the
legacy handler store in command_router. When the plan is kept, they
answer as before.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

from unittest.mock import MagicMock

import pytest

from t501_fakes import AUTHOR, World

WO = "MFG-WO-03726"


@pytest.fixture()
def w(monkeypatch):
    return World(monkeypatch)


def _cg():
    from raven_ai_agent.api import chat_guard

    return chat_guard


def _run(w, superseded, fn, *a, **k):
    """Run ``fn`` in the author's scope for message M1; the author's latest
    note is M2 (superseded) or M1."""
    _cg().note_message(AUTHOR, "CH-1", "M2" if superseded else "M1")
    with _cg().chat_scope(AUTHOR, "CH-1", "r", message="M1"):
        return fn(*a, **k)


def _pending(w):
    return [k for k in w.cache.data if k.startswith("raven_chat_pending:")]


def _hint():
    return _cg().CONFIRM_HINT.format(minutes=_cg().PENDING_TTL // 60)


# -------------------------------------------------------- bom pipeline ----

@pytest.fixture()
def bom(w, monkeypatch):
    import frappe

    monkeypatch.setattr(frappe, "get_attr", MagicMock(return_value=MagicMock(return_value={})), raising=False)
    from raven_ai_agent.skills.bom_agent import skill

    monkeypatch.setattr(skill.family_mod, "resolve", lambda t: None)
    monkeypatch.setattr(skill.BOMAgentSkill, "_format_amb_result", lambda self, r: "RESULT")
    for r in [("TDS Product Specification", "read", "TDS-1"), ("Item", "create", None), ("Item", "write", None),
              ("BOM", "create", None), ("BOM", "write", None), ("BOM", "submit", None)]:
        w.allow(*r)
    return skill.BOMAgentSkill()


@pytest.mark.parametrize("superseded", [True, False])
def test_the_bom_pipeline_dry_run(w, bom, superseded):
    # TASKS-511 F5 (ruled): the pipeline dry run stores no plan, so neither
    # the confirm hint nor SUPERSEDED is said, and nothing is pending
    out = _run(w, superseded, bom.handle, "create bom from tds TDS-1")["response"]
    assert _cg().SUPERSEDED not in out and _hint() not in out
    assert _pending(w) == []


# ------------------------------------------------------ migration fixer ----

@pytest.fixture()
def mig(w, monkeypatch):
    from raven_ai_agent.skills.migration_fixer import executor, skill as mf

    fixer = MagicMock()
    fixer.fix_quotation.return_value = {"changes": [{"field": "f", "old": 1, "new": 2}]}
    monkeypatch.setattr(mf, "MigrationFixer", MagicMock(return_value=fixer))
    monkeypatch.setattr(executor, "execute_stage", lambda *a, **k: "STAGE DRY RUN")
    w.roles.append("System Manager")
    return mf.MigrationFixerSkill()


@pytest.mark.parametrize("superseded", [True, False])
def test_migrate_stage(w, mig, superseded):
    out = _run(w, superseded, mig._folio_command, "migrate folio 752 stage so", 752)["response"]
    assert (_cg().SUPERSEDED in out) is superseded and bool(_pending(w)) is not superseded


@pytest.mark.parametrize("superseded", [True, False])
def test_fix_folio(w, mig, superseded):
    out = _run(w, superseded, mig.handle, "fix folio 00752")["response"]
    assert (_cg().SUPERSEDED in out) is superseded
    assert ("Reply `confirm`" in out) is not superseded and bool(_pending(w)) is not superseded


# ------------------------------------------------ command_router handler ----

@pytest.mark.parametrize("superseded", [True, False])
def test_the_handler_store(w, superseded):
    from test_t501_a4_chat_writes import _router

    w.add("Work Order", WO, docstatus=0, status="Draft", production_item="P-1", qty=1, sales_order=None)
    w.allow("Work Order", "read", WO)
    w.allow("Work Order", "submit", WO)
    r = _router(w)
    out = _run(w, superseded, r._dispatch_handlers, f"start production {WO}", f"start production {WO}", False)
    assert out["requires_confirmation"] and w.writes == []
    assert (_cg().SUPERSEDED in out["preview"]) is superseded and (_hint() in out["preview"]) is not superseded
