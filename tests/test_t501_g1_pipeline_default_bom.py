"""TASKS-501 G1: the amb_w_tds pipeline's set_default_bom clears is_default on
every BOM of the item and sets Item.default_bom, so a real run needs write on
Item and on BOM as well (on the doctype: the items are resolved inside the
pipeline). The pipeline makes no BOM Creator, so create on BOM Creator is not
asked on this path. The plan says the item's default BOM changes.

DB-free (tests/conftest.py, tests/t501_fakes.py); amb_w_tds is a stub.
"""

from unittest.mock import MagicMock

import pytest

from t501_fakes import AUTHOR, World

F2_RIGHTS = [("TDS Product Specification", "read", "TDS-1"), ("BOM Creator", "create", None),
             ("Item", "create", None), ("BOM", "create", None), ("BOM", "submit", None)]
G1_RIGHTS = [("TDS Product Specification", "read", "TDS-1"), ("Item", "create", None),
             ("Item", "write", None), ("BOM", "create", None), ("BOM", "write", None),
             ("BOM", "submit", None)]


@pytest.fixture()
def w(monkeypatch):
    world = World(monkeypatch)
    import frappe

    world.pipeline = MagicMock(return_value={"success": True})
    monkeypatch.setattr(frappe, "get_attr", MagicMock(return_value=world.pipeline), raising=False)
    from raven_ai_agent.skills.bom_agent import skill

    monkeypatch.setattr(skill.family_mod, "resolve", lambda t: None)
    monkeypatch.setattr(skill.BOMAgentSkill, "_format_amb_result", lambda self, r: "RESULT")
    monkeypatch.setattr(skill.BOMAgentSkill, "_verify_created", lambda self, r, t: (True, "BC-1"))
    return world


def _chat(text):
    from raven_ai_agent.api import chat_guard
    from raven_ai_agent.skills.bom_agent.skill import BOMAgentSkill

    with chat_guard.chat_scope(AUTHOR, "CH-1", "r", bot=None):
        return BOMAgentSkill().handle(text)


def test_the_five_f2_rights_without_item_write_do_not_run_the_pipeline(w):
    # TASKS-511 F5 (ruled): the real run is not done by chat, whatever the rights
    from raven_ai_agent.skills.bom_agent.skill import PIPELINE_NOT_BY_CHAT

    for r in F2_RIGHTS:
        w.allow(*r)
    assert _chat("!create bom from tds TDS-1")["response"] == "🚫 " + PIPELINE_NOT_BY_CHAT
    assert w.pipeline.call_count == 0


@pytest.mark.parametrize("skip", [("Item", "write", None), ("BOM", "write", None)])
def test_without_write_on_item_or_bom_the_real_run_is_refused(w, skip):
    for r in G1_RIGHTS:
        if r != skip:
            w.allow(*r)
    _chat("!create bom from tds TDS-1")
    assert w.pipeline.call_count == 0


def test_no_bom_creator_right_is_needed_for_the_pipeline(w):
    # TASKS-511 F5 (ruled): the dry run is the only pipeline call from chat,
    # and it asks no BOM Creator right
    for r in G1_RIGHTS:
        w.allow(*r)
    _chat("!create bom from tds TDS-1")
    assert w.pipeline.call_count == 0
    _chat("create bom from tds TDS-1")
    assert w.pipeline.call_args.kwargs == {"request_text": "create bom from tds TDS-1", "dry_run": True}


def test_the_plan_says_the_default_bom_changes_in_both_languages(w):
    # TASKS-511 F5 (ruled): the dry run says, in both languages, that the
    # real run (which creates and submits BOMs) is done in the certificates
    # app; the refusal for a missing right still names write
    from raven_ai_agent.skills.bom_agent.skill import PIPELINE_NOT_BY_CHAT, PIPELINE_REFUSAL

    for r in G1_RIGHTS:
        w.allow(*r)
    out = _chat("create bom from tds TDS-1")["response"]
    assert PIPELINE_NOT_BY_CHAT in out
    assert "submits BOMs" in PIPELINE_NOT_BY_CHAT and "valida" in PIPELINE_NOT_BY_CHAT
    # TASKS-511 F5: the refusal a chat user can see names only the dry run's
    # need (TDS read), no write right, in both languages
    en, es = PIPELINE_REFUSAL.split(" / ")
    assert "TDS" in en and "TDS" in es
    for word in ("write", "create", "submit", "Item", "BOM Creator"):
        assert word not in PIPELINE_REFUSAL
    for word in ("modificar", "crear", "validar", "Item"):
        assert word not in es
