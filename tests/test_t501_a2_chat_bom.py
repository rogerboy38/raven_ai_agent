"""TASKS-501 A2 (VM3 major 2, minor 3; Node B points 12): the chat BOM
commands of the bom-agent skill.

- ``bom repair wo``: write on the Work Order, read on the candidate BOM, then
  the plan and the one confirmation; the change goes through ``save()`` (a
  Version row), never ``db.set_value``.
- ``validate bom``, ``serial status``, ``simulate blend`` check read on what
  they show (missing and refused alike); ``validate bom`` uses the checked
  agent; ``simulate blend`` never calls the method that saves the formula.
- the fallback that creates a BOM Creator writes only behind the confirmation.
- ``create_bom_for_batch`` checks what its body finds (the Item, an existing
  BOM Creator, an active BOM).

DB-free (tests/conftest.py, tests/t501_fakes.py); no network.
"""

from unittest.mock import MagicMock

import pytest

from t501_fakes import AUTHOR, World

WO = "MFG-WO-00501"


@pytest.fixture()
def w(monkeypatch):
    world = World(monkeypatch)
    import frappe

    monkeypatch.setattr(frappe, "get_attr", MagicMock(side_effect=ImportError("no pipeline")), raising=False)
    return world


def _skill():
    from raven_ai_agent.skills.bom_agent.skill import BOMAgentSkill

    return BOMAgentSkill()


def _in_chat(fn, *a):
    from raven_ai_agent.api import chat_guard

    with chat_guard.chat_scope(AUTHOR, "CH-1", "iot_sensor_bot", bot=None):
        return fn(*a)


def _s(ptype, doctype):
    from raven_ai_agent.api import chat_guard

    return chat_guard._SENTENCES[ptype].format(doctype=doctype)


# ------------------------------------------------------------- repair ----

def _repair_world(w, candidate="BOM-OK", candidate_readable=True):
    w.add("Work Order", WO, docstatus=0, status="Draft", bom_no="BOM-GONE", production_item="P-1", qty=5)
    w.db.get_value.side_effect = lambda dt, filters=None, field=None, *a, **k: candidate if dt == "BOM" else None
    if candidate_readable:
        w.allow("BOM", "read", candidate)


@pytest.mark.parametrize("missing", [False, True])
def test_repair_without_write_on_the_work_order_is_refused_alike(w, missing):
    _repair_world(w)
    if missing:
        w.existing.discard(("Work Order", WO))
    out = _in_chat(_skill().handle, f"!bom repair wo {WO}")
    assert out["response"] == "🚫 " + _s("write", "Work Order")
    assert w.loaded == [] and w.writes == []


def test_repair_plans_then_saves_only_when_confirmed(w):
    from raven_ai_agent.api import chat_guard

    _repair_world(w)
    w.allow("Work Order", "write", WO)
    out = _in_chat(_skill().handle, f"bom repair wo {WO}")
    assert "BOM-OK" in out["response"] and "confirm" in out["response"]
    assert w.writes == []
    entry = chat_guard.take(AUTHOR, "CH-1", "iot_sensor_bot")
    assert entry["canonical"] == f"bom repair wo {WO} bom BOM-OK"  # TASKS-501 F12
    out = _in_chat(_skill().handle, "!" + entry["canonical"])
    assert "EXECUTED" in out["response"]
    assert w.writes == [("save", "Work Order", WO, {})]
    assert w.db.set_value.call_count == 0


def test_repair_never_offers_an_unreadable_candidate(w):
    _repair_world(w, candidate_readable=False)
    w.allow("Work Order", "write", WO)
    out = _in_chat(_skill().handle, f"!bom repair wo {WO}")
    assert "BOM-OK" not in out["response"] and w.writes == []


@pytest.mark.parametrize("text", [
    f"!please bom repair wo {WO} now", f"what does bom repair wo {WO} do?",
])
def test_repair_acts_only_on_the_whole_command(w, text):
    _repair_world(w)
    w.allow("Work Order", "write", WO)
    out = _in_chat(_skill().handle, text)
    assert w.writes == [] and "Usage" in out["response"]


# ------------------------------------------------------------ reads -----

@pytest.mark.parametrize("missing", [False, True])
def test_validate_bom_checks_read_alike(w, missing):
    if not missing:
        w.add("BOM", "BOM-H1", items=[])
    out = _skill().handle("validate bom BOM-H1")
    assert out["response"] == "🚫 " + _s("read", "BOM")
    assert w.loaded == []


def test_validate_bom_creator_uses_the_checked_agent(w, monkeypatch):
    from raven_ai_agent.agents import bom_creator_agent as bc

    w.allow("BOM Creator", "read", "BOM-C1")
    checked = MagicMock()
    checked.return_value.validate_bom_creator.return_value = {"success": True, "message": "ok"}
    monkeypatch.setattr(bc, "_CheckedBOMCreatorAgent", checked)
    monkeypatch.setattr(bc, "BOMCreatorAgent", MagicMock(side_effect=AssertionError("unchecked")))
    out = _skill().handle("validate bom BOM-C1")
    assert "BOM Creator BOM-C1" in out["response"]
    checked.return_value.validate_bom_creator.assert_called_once_with("BOM-C1")


@pytest.mark.parametrize("missing", [False, True])
def test_serial_status_checks_read_alike(w, missing):
    if not missing:
        w.add("Serial No", "SN-1", item_code="I", batch_no="B", warehouse="W", status="Active")
    out = _skill().handle("serial status SN-1")
    assert out["response"] == "🚫 " + _s("read", "Serial No")
    assert "Active" not in out["response"]


def test_serial_status_shows_a_readable_serial(w):
    w.add("Serial No", "SN-1", item_code="I-1", batch_no="B-1", warehouse="W-1", status="Active")
    w.allow("Serial No", "read", "SN-1")
    out = _skill().handle("serial status SN-1")
    assert "I-1" in out["response"] and "B-1" in out["response"]


@pytest.mark.parametrize("text", ["simulate blend FMIX-1", "what about FMIX-1"])
def test_a_formula_in_chat_saves_nothing(w, text):
    w.add("BOM Formula", "FMIX-1")
    w.db.exists.side_effect = lambda dt, name=None, *a, **k: True if dt == "DocType" else None
    out = _skill().handle(text)
    assert out["response"] == "🚫 " + _s("read", "BOM Formula")
    w.allow("BOM Formula", "read", "FMIX-1")
    out = _skill().handle(text)
    assert "Nothing was saved" in out["response"] and "read-only" not in out["response"]
    assert w.loaded == [] and w.writes == []


# ----------------------------------------------------------- fallback ----

def test_fallback_writes_only_behind_the_confirmation(w, monkeypatch):
    from raven_ai_agent.agents import bom_creator_agent as bc

    agent = MagicMock()
    agent.return_value.create_bom_from_tds.return_value = {"success": True, "bom_creator_name": "BC-1"}
    monkeypatch.setattr(bc, "_CheckedBOMCreatorAgent", agent)
    w.allow("BOM Creator", "create")
    w.allow("TDS Product Specification", "read", "TDS-1")
    out = _in_chat(_skill().handle, "create bom from tds TDS-1")
    assert agent.return_value.create_bom_from_tds.call_count == 0
    assert "confirm" in out["response"]
    out = _in_chat(_skill().handle, "!create bom from tds TDS-1")
    agent.return_value.create_bom_from_tds.assert_called_once_with("TDS-1")


def test_fallback_outside_chat_without_the_prefix_is_a_dry_run(w, monkeypatch):
    from raven_ai_agent.agents import bom_creator_agent as bc

    agent = MagicMock()
    monkeypatch.setattr(bc, "_CheckedBOMCreatorAgent", agent)
    w.allow("BOM Creator", "create")
    w.allow("TDS Product Specification", "read", "TDS-1")
    out = _skill().handle("create bom from tds TDS-1")
    assert agent.call_count == 0 and "Dry run" in out["response"]


def test_fallback_needs_create(w, monkeypatch):
    from raven_ai_agent.agents import bom_creator_agent as bc

    agent = MagicMock()
    monkeypatch.setattr(bc, "_CheckedBOMCreatorAgent", agent)
    out = _in_chat(_skill().handle, "!create bom from tds TDS-1")
    assert out["response"] == "🚫 " + _s("create", "BOM Creator") and agent.call_count == 0


# ------------------------------------------------ create_bom_for_batch ----

@pytest.mark.parametrize("found", ["item", "creator", "bom"])
def test_create_bom_for_batch_checks_what_its_body_finds(w, monkeypatch, found):
    import frappe

    from raven_ai_agent.agents import bom_creator_agent as bc

    monkeypatch.setattr(frappe, "PermissionError", frappe.PermissionError, raising=False)
    w.add("Batch AMB", "LOT-1", item_to_manufacture="ITEM-1", planned_qty=10)
    w.allow("Batch AMB", "read", "LOT-1")
    w.add("Item", "ITEM-1", stock_uom="Kg", item_name="X")
    if found != "item":
        w.allow("Item", "read", "ITEM-1")

    def get_value(dt, filters=None, field=None, *a, **k):
        if dt == "BOM Creator" and found == "creator":
            return type("R", (), {"name": "BC-HIDDEN", "item_code": "ITEM-1"})()
        if dt == "BOM" and found == "bom":
            return "BOM-HIDDEN"
        return None

    w.db.get_value.side_effect = get_value
    w.existing.update({("BOM Creator", "BC-HIDDEN"), ("BOM", "BOM-HIDDEN")})
    with pytest.raises(frappe.PermissionError) as e:
        bc._CheckedBOMCreatorAgent().create_bom_for_batch("LOT-1")
    assert "HIDDEN" not in str(e.value)
    assert w.writes == []


# ------------------------------------- mutation follow-ups (TASKS-501 A2) ----

def test_fallback_needs_read_on_the_named_tds(w, monkeypatch):
    from raven_ai_agent.agents import bom_creator_agent as bc

    agent = MagicMock()
    monkeypatch.setattr(bc, "_CheckedBOMCreatorAgent", agent)
    w.allow("BOM Creator", "create")
    out = _in_chat(_skill().handle, "!create bom from tds TDS-1")
    assert out["response"] == "🚫 " + _s("read", "TDS Product Specification") and agent.call_count == 0


def test_bom_inspect_needs_read(w, monkeypatch):
    from raven_ai_agent.api import bom_fixer

    details = MagicMock(return_value={"success": True, "message": "secret rows"})
    monkeypatch.setattr(bom_fixer, "get_bom_details", details, raising=False)
    out = _in_chat(_skill().handle, "bom inspect BOM-0302-001")
    assert "secret rows" not in out["response"] and details.call_count == 0


# ------------------------------------------------------ TASKS-501 F12 ----

def test_repair_confirm_acts_only_on_the_bom_its_plan_named(w):
    _repair_world(w, candidate="BOM-NEW")
    w.allow("Work Order", "write", WO)
    out = _in_chat(_skill().handle, f"!bom repair wo {WO} bom BOM-OK")
    assert "nothing changed" in out["response"] and "no se cambió nada" in out["response"]
    assert w.writes == []
