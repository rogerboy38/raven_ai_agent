"""TASKS-532 (agent half): the Branch 0 audit after the warehouse app's ruling 73
reset, and with ruling 75's Quality Engineer.

Ruling 73: while the plan waits (Awaiting Production, Awaiting Quality,
Confirmed), a save that changes a watched row or switch sends the plan to
Draft and empties the confirmer, in that same save: ONE Version row by the
editor with workflow_state X -> Draft, amb_production_confirmed_by user -> ""
and the watched change. C1 must read "not confirmed (Draft)" and name no
confirmer; C2 must not report the reset edit itself. Ruling 75: the Quality
confirmation is given by Quality Engineer; C1 names the confirmer's role
label from the user's roles (no confirming role is hard-coded).

DB-free, on the TASKS-527/528 fakes."""

import pytest

from test_t527_branch0_audit import PLAN, PLANNER, PRODUCER, QUALITY, _audit, _ids, _lines, _state, w  # noqa: F401
from test_t528_branch0_rulings import CONFIRMED_BOTH, _confirmed, _move, _version

DRAFT_LINE = f"- C1 {PLAN}: el plan no está confirmado (estado Draft)"


def _reset(w, when, editor, frm, **watched):
    """The warehouse reset in the editor's own save (ruling 73): one Version row."""
    changed = [["workflow_state", frm, "Draft"]]
    if frm in ("Awaiting Quality", "Confirmed"):
        changed.append(["amb_production_confirmed_by", PRODUCER, ""])
    changed += watched.pop("changed", [])
    _version(w, when, editor, changed=changed, **watched)
    w.docs[("Production Plan", PLAN)].update(workflow_state="Draft", amb_production_confirmed_by="")


@pytest.mark.parametrize("frm,editor", [("Awaiting Production", PLANNER), ("Awaiting Quality", PLANNER),
                                        ("Confirmed", PLANNER), ("Confirmed", PRODUCER), ("Awaiting Quality", QUALITY)])
def test_a_reset_by_a_watched_edit_reads_not_confirmed_and_no_c2(w, frm, editor):
    _confirmed(w, frm)
    _reset(w, "2026-12-16 11:00:00", editor, frm, changed=[["reserve_stock", 0, 1]])
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [DRAFT_LINE]
    assert " por " not in "".join(_lines(out, "C1"))
    assert "C2" not in _ids(out) and "después de la confirmación" not in out
    assert _state(out)[0] == "R0.5"


@pytest.mark.parametrize("watched", [
    {"changed": [["for_warehouse", "Almacén A - AMB", "Almacén B - AMB"]]},
    {"row_changed": [["po_items", 1, "row-9999", [["planned_qty", 200, 300]]]]},
    {"added": [["sub_assembly_items", {"production_item": "PT-9999"}]]},
    {"removed": [["mr_items", {"idx": 1}]]},
    {"removed": [["sales_orders", {"idx": 1}]]},
])
def test_the_reset_edit_itself_is_no_c2_line_whatever_it_changed(w, watched):
    _confirmed(w, "Confirmed")
    _reset(w, "2026-12-16 11:00:00", PLANNER, "Confirmed", **dict(watched))
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [DRAFT_LINE] and "C2" not in _ids(out)


def test_after_a_reset_a_new_round_measures_c2_from_its_own_confirmation(w):
    """Reset, request, new Production confirmation: only a later edit is a C2 line, against the new time."""
    _confirmed(w, "Awaiting Quality")
    _reset(w, "2026-12-16 11:00:00", PLANNER, "Awaiting Quality", changed=[["reserve_stock", 0, 1]])
    _move(w, "2026-12-16 11:10:00", PLANNER, "Draft", "Awaiting Production")
    _move(w, "2026-12-16 11:20:00", PRODUCER, "Awaiting Production", "Awaiting Quality")
    w.docs[("Production Plan", PLAN)].update(workflow_state="Awaiting Quality", amb_production_confirmed_by=PRODUCER)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [f"- C1 {PLAN}: falta la confirmación de Calidad"] and "C2" not in _ids(out)
    # a later watched edit with the reset switched off (older app or switch off): C2 still reports it
    _version(w, "2026-12-16 11:30:00", PLANNER, changed=[["reserve_stock", 1, 0]])
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "C2") == [
        f"- C2 {PLAN}: Reserve Stock cambiado el 2026-12-16 11:30 por Planeación, después de la confirmación de "
        f"Producción (2026-12-16 11:20)"]


def test_a_confirmer_editing_by_rest_is_reset_the_same_way(w):
    """Point 2 of REPLY-528: the confirmer's own REST edit is one Version row by that user, with the reset."""
    _confirmed(w, "Confirmed")
    _reset(w, "2026-12-16 11:00:00", QUALITY, "Confirmed", changed=[["include_subcontracted_items", 0, 1]])
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [DRAFT_LINE] and "Calidad por" not in out and "C2" not in _ids(out)


# ------------------------------------------------------------ ruling 75 ----

def test_quality_engineer_gives_the_quality_confirmation_named_calidad(w):
    engineer = "engineer.t532@example.invalid"
    w.user_roles[engineer] = ["Quality Engineer"]
    _confirmed(w, "Awaiting Quality")
    _move(w, "2026-12-16 12:00:00", engineer, "Awaiting Quality", "Confirmed")
    w.docs[("Production Plan", PLAN)]["workflow_state"] = "Confirmed"
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [CONFIRMED_BOTH]
    assert engineer not in out


def test_no_confirming_role_is_hard_coded_in_the_audit():
    """C1's labels come from the user's roles (ROLE_LABELS), never from a fixed confirming role."""
    import inspect

    from raven_ai_agent.api.handlers import branch0_audit

    src = inspect.getsource(branch0_audit)
    assert src.count('"Quality Manager"') == 1  # only inside the Calidad label set
    calidad = [names for label, names in branch0_audit.ROLE_LABELS if label == "Calidad"]
    assert calidad and "Quality Engineer" in calidad[0]
