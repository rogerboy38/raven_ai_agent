"""TASKS-501 F2: `create bom from tds` through the amb_w_tds pipeline (which,
run for real, inserts Items and inserts and submits BOMs with permissions
ignored on its side) needs, before any pipeline call, read on the named TDS
and create on Item, create and submit on BOM, create on BOM Creator; any one
missing answers the same sentence and the pipeline is not called. The plan
says the BOMs are submitted.

DB-free (tests/conftest.py, tests/t501_fakes.py); amb_w_tds is a stub.
"""

from unittest.mock import MagicMock

import pytest

from t501_fakes import AUTHOR, World

ALL = [("TDS Product Specification", "read", "TDS-1"), ("Item", "create", None),
       ("Item", "write", None), ("BOM", "create", None), ("BOM", "write", None),
       ("BOM", "submit", None)]  # TASKS-501 G1: write on Item and BOM, no BOM Creator


@pytest.fixture()
def w(monkeypatch):
    world = World(monkeypatch)
    import frappe

    world.pipeline = MagicMock(return_value={"success": True, "dry_run": True})
    monkeypatch.setattr(frappe, "get_attr", MagicMock(return_value=world.pipeline), raising=False)
    from raven_ai_agent.skills.bom_agent import skill

    monkeypatch.setattr(skill.family_mod, "resolve", lambda t: None)
    monkeypatch.setattr(skill.BOMAgentSkill, "_format_amb_result", lambda self, r: "RESULT")
    monkeypatch.setattr(skill.BOMAgentSkill, "_verify_created", lambda self, r, t: (True, "BC-1"))
    return world


def _grant(w, skip=None):
    for dt, pt, doc in ALL:
        if (dt, pt, doc) != skip:
            w.allow(dt, pt, doc)


def _chat(text):
    from raven_ai_agent.api import chat_guard
    from raven_ai_agent.skills.bom_agent.skill import BOMAgentSkill

    with chat_guard.chat_scope(AUTHOR, "CH-1", "r", bot=None):
        return BOMAgentSkill().handle(text)


@pytest.mark.parametrize("skip", ALL)
def test_any_missing_right_refuses_the_real_run_before_the_pipeline(w, skip):
    from raven_ai_agent.skills.bom_agent.skill import PIPELINE_REFUSAL

    _grant(w, skip)
    out = _chat("!create bom from tds TDS-1")
    assert out["response"] == "🚫 " + PIPELINE_REFUSAL and w.pipeline.call_count == 0


def test_the_dry_run_needs_read_on_the_named_tds(w):
    from raven_ai_agent.skills.bom_agent.skill import PIPELINE_REFUSAL

    _grant(w, ALL[0])
    assert _chat("create bom from tds TDS-1")["response"] == "🚫 " + PIPELINE_REFUSAL
    assert w.pipeline.call_count == 0


@pytest.mark.parametrize("skip", ALL[1:])
def test_a_dry_run_without_a_write_right_queues_nothing(w, skip):
    _grant(w, skip)
    out = _chat("create bom from tds TDS-1")
    assert w.pipeline.call_args.kwargs["dry_run"] is True and "confirm`" not in out["response"]
    assert not [k for k in w.cache.data if k.startswith("raven_chat_pending:")]


def test_a_request_naming_no_tds_asks_the_write_rights(w):
    _grant(w)
    _chat("!bom plan create 0307 spray dried powder")
    assert w.pipeline.call_args.kwargs["dry_run"] is False


def test_with_every_right_the_plan_says_submit_then_confirm_runs(w):
    from raven_ai_agent.skills.bom_agent.skill import PIPELINE_WRITES

    _grant(w)
    out = _chat("create bom from tds TDS-1")
    assert PIPELINE_WRITES in out["response"] and "SUBMITS" in PIPELINE_WRITES
    w.pipeline.assert_called_once_with(request_text="create bom from tds TDS-1", dry_run=True)
    _chat("!create bom from tds TDS-1")
    assert w.pipeline.call_args.kwargs == {"request_text": "create bom from tds TDS-1", "dry_run": False}
