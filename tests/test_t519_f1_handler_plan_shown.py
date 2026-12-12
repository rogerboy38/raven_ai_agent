"""TASKS-519 F1 (VM3 P1): a handler's plan reaches the user as a plan.

The 27 ``requires_confirmation`` previews of ``api/handlers/*.py`` carry no
``success`` key, so ``RaymondLucyAgent._workflow_reply`` rendered them as
"❌ Error: None" (the plan was stored all the same). A result with
``requires_confirmation`` (and no error) is now a plan: the reply holds the
preview and the confirm hint the dispatcher appended, as for the agents' own
plans. A real error still renders as an error.

One typed command per handler file (bom, manufacturing, quality, quotation,
sales), from the router to the reply text.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

import json

import pytest

from t501_fakes import AUTHOR
from test_t501_a4_chat_writes import _router, pending, w  # noqa: F401  (w is a fixture)


def _cg():
    from raven_ai_agent.api import chat_guard

    return chat_guard


def _reply(result):
    from raven_ai_agent.api.agent import RaymondLucyAgent

    return RaymondLucyAgent._workflow_reply(result)


def _typed(world, text):
    cg = _cg()
    with cg.chat_scope(AUTHOR, "CH-1", "bot", bot=None):
        return _router(world).execute_workflow_command(text, channel_id="CH-1")


def _bom(world, monkeypatch):
    world.add("BOM", "BOM-T519", docstatus=1, item="P-1")
    world.allow("BOM", "read", "BOM-T519")
    world.allow("BOM", "cancel", "BOM-T519")
    return "cancel BOM-T519", "CANCEL BOM BOM-T519"


def _manufacturing(world, monkeypatch):
    wo = "MFG-WO-03726"
    world.add("Work Order", wo, docstatus=0, status="Draft", production_item="P-1", qty=1, sales_order=None)
    world.allow("Work Order", "read", wo)
    world.allow("Work Order", "submit", wo)
    return f"start production {wo}", wo


def _quality(world, monkeypatch):
    world.allow("Non Conformance", "create")
    return "create nc Invented subject", "Create Non-Conformance"


def _quotation(world, monkeypatch):
    world.allow("Supplier", "create")
    return "create supplier Invented Supplier", "Plan: create Supplier 'Invented Supplier'"


def _sales(world, monkeypatch):
    from raven_ai_agent.api import ai_settings

    monkeypatch.setattr(ai_settings, "crm_off_sentence", lambda: None)
    world.add("Customer", "CUST-A")
    world.allow("Opportunity", "create")
    world.db.get_value.side_effect = lambda dt, name=None, field=None, *a, **k: (
        "CUST-A" if dt == "Customer" and isinstance(name, dict) else world._get_value(dt, name, field, *a, **k))
    return "create opportunity for Invented", "CREATE OPPORTUNITY"


HANDLERS = {"bom": _bom, "manufacturing": _manufacturing, "quality": _quality,
            "quotation": _quotation, "sales": _sales}


@pytest.mark.parametrize("handler", sorted(HANDLERS))
def test_a_handler_plan_is_shown_as_a_plan(w, monkeypatch, handler):  # noqa: F811
    text, plan_text = HANDLERS[handler](w, monkeypatch)
    result = _typed(w, text)
    assert result.get("requires_confirmation") is True, result
    assert len(pending(w)) == 1 and json.loads(pending(w)[0])["canonical"] == text
    reply = _reply(result)
    hint = _cg().CONFIRM_HINT.format(minutes=_cg().PENDING_TTL // 60)
    assert reply["success"] is True
    assert plan_text in reply["response"] and hint in reply["response"]
    assert "Error" not in reply["response"] and "❌" not in reply["response"]
    assert "[AUTONOMY: LEVEL 2]" in reply["response"]
    assert w.writes == []


@pytest.mark.parametrize("result", [
    {"success": False, "error": "it failed"},
    {"error": "it failed"},
    {"requires_confirmation": True, "error": "it failed", "preview": "p"},
    {"requires_confirmation": True, "success": False, "preview": "p", "error": "it failed"},
])
def test_a_handler_error_still_renders_as_an_error(result):
    reply = _reply(result)
    assert reply["success"] is False and "❌ Error: it failed" in reply["response"]


@pytest.mark.parametrize("result", [{}, {"message": "m"}, {"requires_confirmation": False, "preview": "p"},
                                    {"requires_confirmation": True, "success": False, "preview": "p"}])
def test_neither_a_success_nor_a_plan_renders_as_an_error(result):
    reply = _reply(result)
    assert reply["success"] is False and "❌ Error:" in reply["response"]


def test_a_success_renders_as_before():
    reply = _reply({"success": True, "message": "done"})
    assert reply["success"] is True and reply["response"].endswith("done")


def test_every_handler_preview_has_plan_text():
    """The 27 previews each carry a ``preview`` (none to touch)."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "raven_ai_agent" / "api" / "handlers"
    counts = {}
    for f in ("bom", "manufacturing", "quality_management", "quotation", "sales"):
        src = (root / f"{f}.py").read_text()
        blocks = re.findall(r'"requires_confirmation": True,?\s*"preview":', src)
        counts[f] = (src.count('"requires_confirmation": True'), len(blocks))
    assert counts == {"bom": (3, 3), "manufacturing": (8, 8), "quality_management": (5, 5),
                      "quotation": (2, 2), "sales": (9, 9)}
