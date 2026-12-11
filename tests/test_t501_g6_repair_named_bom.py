"""TASKS-501 G6: an unconfirmed `bom repair wo <WO> bom <BOM>` whose BOM is
not the candidate says so in its plan, in English and Spanish, instead of
silently planning the candidate. The stored command names the candidate, so
a confirmation acts only on what the plan showed.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network.
"""

from test_t501_a2_chat_bom import WO, _in_chat, _repair_world, _skill, w  # noqa: F401  (fixture)


def test_a_named_bom_that_is_not_the_candidate_is_said_in_the_plan(w):  # noqa: F811
    _repair_world(w, candidate="BOM-NEW")
    w.allow("Work Order", "write", WO)
    out = _in_chat(_skill().handle, f"bom repair wo {WO} bom BOM-OTHER")["response"]
    assert "You named BOM **BOM-OTHER**; it is not the candidate" in out
    assert "Indicó la LdM BOM-OTHER; no es la candidata" in out
    assert "set Work Order" in out and "BOM-NEW" in out and w.writes == []


def test_the_candidate_named_adds_no_note(w):  # noqa: F811
    _repair_world(w, candidate="BOM-NEW")
    w.allow("Work Order", "write", WO)
    out = _in_chat(_skill().handle, f"bom repair wo {WO} bom BOM-NEW")["response"]
    assert "You named BOM" not in out and "BOM-NEW" in out


def test_no_bom_named_adds_no_note(w):  # noqa: F811
    _repair_world(w, candidate="BOM-NEW")
    w.allow("Work Order", "write", WO)
    assert "You named BOM" not in _in_chat(_skill().handle, f"bom repair wo {WO}")["response"]
