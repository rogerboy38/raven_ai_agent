"""TASKS-511 F5 (ruled): the certificates pipeline (amb_w_tds) in chat.

- `create bom from tds` runs from chat as a DRY RUN only; no plan is stored.
- A real run (`!`, or a `confirm` after the dry run) is refused with one
  bilingual sentence sending the person to the certificates app's form,
  before any right is asked and before the pipeline is called.
- The fallback (certificates app missing) makes at most a draft BOM Creator
  from a named TDS: never a submit, never a create-for-batch.

DB-free (tests/conftest.py, tests/t501_fakes.py); amb_w_tds is a stub.
"""

from unittest.mock import MagicMock

import pytest

from t501_fakes import AUTHOR, World


@pytest.fixture()
def w(monkeypatch):
    world = World(monkeypatch)
    import frappe

    world.pipeline = MagicMock(return_value={"success": True, "message": "would create"})
    monkeypatch.setattr(frappe, "get_attr", MagicMock(return_value=world.pipeline), raising=False)
    from raven_ai_agent.skills.bom_agent import skill

    monkeypatch.setattr(skill.family_mod, "resolve", lambda t: None)
    world.allow("TDS Product Specification", "read", "TDS-1")
    return world


def _chat(text):
    from raven_ai_agent.api import chat_guard
    from raven_ai_agent.skills.bom_agent.skill import BOMAgentSkill

    with chat_guard.chat_scope(AUTHOR, "CH-1", "r", bot=None):
        return BOMAgentSkill().handle(text)


def _sentence():
    from raven_ai_agent.skills.bom_agent.skill import PIPELINE_NOT_BY_CHAT

    return PIPELINE_NOT_BY_CHAT


def test_the_sentence_is_bilingual_and_names_no_document():
    s = _sentence()
    en, es = s.split(" / ")
    assert "certificates app" in en and "app de certificados" in es
    assert "TDS-1" not in s and "http" not in s


@pytest.mark.parametrize("text", ["!create bom from tds TDS-1", "!crear bom desde tds TDS-1"])
def test_a_real_run_is_refused_before_rights_and_pipeline(w, text):
    out = _chat(text)
    assert out["response"] == "🚫 " + _sentence()
    assert w.pipeline.call_count == 0 and w.checks == [] and w.writes == []


def test_the_dry_run_reads_the_tds_and_stores_no_plan(w):
    out = _chat("create bom from tds TDS-1")
    w.pipeline.assert_called_once_with(request_text="create bom from tds TDS-1", dry_run=True)
    assert _sentence() in out["response"] and "Dry run" in out["response"]
    assert "`@ai !" not in out["response"]
    assert not [k for k in w.cache.data if k.startswith("raven_chat_pending:")]


def test_a_confirm_after_the_dry_run_runs_nothing(w):
    from raven_ai_agent.api import chat_guard

    _chat("create bom from tds TDS-1")
    message, pending, reply = chat_guard.entry(AUTHOR, "CH-1", "r", "confirm")
    assert pending is None and reply == chat_guard.NOTHING_TO_CONFIRM
    assert all(c.kwargs["dry_run"] is True for c in w.pipeline.call_args_list)


@pytest.mark.parametrize("text", ["create bom from tds", "crear bom desde tds", "create bom tds?",
                                  "create bom with the tds"])
def test_a_dry_run_naming_no_tds_is_not_run(w, text):
    """TASKS-511 F5 (second read): no TDS named asked no read (``all([])``)."""
    from raven_ai_agent.skills.bom_agent.skill import DRY_RUN_NEEDS_TDS

    out = _chat(text)
    assert out["response"] == DRY_RUN_NEEDS_TDS
    assert w.pipeline.call_count == 0 and w.writes == []


def test_the_needs_tds_sentence_is_bilingual():
    from raven_ai_agent.skills.bom_agent.skill import DRY_RUN_NEEDS_TDS

    en, es = DRY_RUN_NEEDS_TDS.split(" / ")
    assert "Name the TDS" in en and "Indique la TDS" in es


# ------------------------------------------------------------- fallback ----

class Spy:
    calls = []

    def __init__(self, *a, **k):
        pass

    def create_bom_from_tds(self, name):
        Spy.calls.append(("create_bom_from_tds", name))
        return {"success": True, "message": "draft made", "bom_creator_name": "BC-1"}

    def __getattr__(self, name):  # submit_bom_creator, create_bom_for_batch, handle_bom_request …
        raise AssertionError(f"fallback reached {name}")


@pytest.fixture()
def fb(w, monkeypatch):
    import frappe
    from raven_ai_agent.agents import bom_creator_agent as bc

    monkeypatch.setattr(frappe, "get_attr", MagicMock(side_effect=ImportError("no certificates app")),
                        raising=False)
    monkeypatch.setattr(bc, "_CheckedBOMCreatorAgent", Spy)
    Spy.calls = []
    w.allow("BOM Creator", "create")
    return w


def test_the_fallback_plan_says_draft_and_waits(fb):
    out = _chat("create bom from tds TDS-1")
    assert "draft BOM Creator" in out["response"] and "borrador" in out["response"]
    assert Spy.calls == []


def test_the_confirmed_fallback_makes_only_a_draft_bom_creator(fb):
    out = _chat("!create bom from tds TDS-1")
    assert Spy.calls == [("create_bom_from_tds", "TDS-1")] and "BC-1" in out["response"]


@pytest.mark.parametrize("text", ["!bom plan submit bom creator BC-9", "!bom plan for batch LOTE-9",
                                  "!create bom for batch LOTE-9 tds"])
def test_the_fallback_never_submits_or_creates_for_a_batch(fb, text):
    from raven_ai_agent.skills.bom_agent.skill import FALLBACK_NEEDS_TDS

    out = _chat(text)
    assert Spy.calls == [] and out["response"] == FALLBACK_NEEDS_TDS


# ------------------------------------------- surviving mutants (TASKS-511) --

def test_the_sentence_says_nothing_was_created_in_both_languages():
    """Mutant F5-m8: the Spanish half drops "No se creó nada"."""
    en, es = _sentence().split(" / ")
    assert en.rstrip().endswith("Nothing was created.")
    assert es.rstrip().endswith("No se creó nada.")


def test_the_fallback_refuses_an_unreadable_tds_before_the_plan(fb):
    """Mutant F5-m7: without the TDS read check the plan would be stored
    first (the checked agent refuses only on confirm)."""
    from raven_ai_agent.api import chat_guard

    fb.existing.add(("TDS Product Specification", "TDS-HIDDEN"))
    out = _chat("create bom from tds TDS-HIDDEN")
    assert chat_guard.sentence("TDS Product Specification", "read") in out["response"]
    assert "draft BOM Creator" not in out["response"] and Spy.calls == []
    assert not [k for k in fb.cache.data if k.startswith("raven_chat_pending:")]
