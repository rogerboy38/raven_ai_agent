"""TASKS-528 (agent half): Hugh's rulings on REPLY-527 for the Branch 0 audit.

C1 pre-workflow note, O2 templates only, O5 empty packing plan = I, W4 only when
both plant fields are empty, no autonomy prefix on any route, C2 (rows or switches
changed after a confirmation). Round 2: W4 by the minter's digit, C2 without
history, the current round's forward transitions, SF1-SF3, W6 in Spanish.
DB-free, on the TASKS-527 fakes."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from t501_fakes import AUTHOR
from test_t527_branch0_audit import (  # noqa: F401  (w is the fixture)
    GEL, MX, PLAN, PRODUCER, PT, QUALITY, SO1, WO_GEL, WO_MX, WO_PT, PLANNER, _audit, _cg, _clean_plan, _group,
    _ids, _lines, _no_provider, _order, _plan, _state, _submitted_plan, _wo_set, V1Chat, w,
)

NOT_FOUND = "No encuentro un pedido de venta ni un plan de producción llamado"


def _move(w, when, owner, old, new, field="workflow_state"):
    """The ONE Version row Frappe's save_version writes per apply_workflow step (Track Changes on), in the shapes
    measured on rnd ba2ad5f: Confirm Production also sets amb_production_confirmed_by ""->user, Send Back empties
    it (user->""), Submit also changes docstatus 0->1. An empty Link is "" (cstr)."""
    changed = [[field, old, new]]
    if field == "workflow_state" and (old, new) == ("Awaiting Production", "Awaiting Quality"):
        changed.append(["amb_production_confirmed_by", "", owner])
    elif field == "workflow_state" and new == "Draft" and old in ("Awaiting Quality", "Confirmed"):
        changed.append(["amb_production_confirmed_by", PRODUCER, ""])
    elif field == "workflow_state" and new == "Submitted":
        changed.append(["docstatus", 0, 1])
    _version(w, when, owner, changed=changed)


def _confirmed(w, state="Confirmed", docstatus=0):
    """Round 1: Request, Confirm Production, Confirm Quality (and Submit when the plan is Submitted)."""
    _order(w, SO1)
    _plan(w, docstatus=docstatus, wf=state)
    _move(w, "2026-12-15 08:50:00", PLANNER, "Draft", "Awaiting Production")
    _move(w, "2026-12-15 09:00:00", PRODUCER, "Awaiting Production", "Awaiting Quality")
    _move(w, "2026-12-15 10:00:00", QUALITY, "Awaiting Quality", "Confirmed")
    if state == "Submitted":
        _move(w, "2026-12-15 10:10:00", PLANNER, "Confirmed", "Submitted")


def _version(w, when, owner, **data):
    w.row("Version", ref_doctype="Production Plan", docname=PLAN, owner=owner, creation=when, data=json.dumps(data))


def _comment(w, when, owner, content):
    w.row("Comment", reference_doctype="Production Plan", reference_name=PLAN, comment_type="Workflow",
          owner=owner, content=content, creation=when)


CONFIRMED_BOTH = f"- C1 {PLAN}: confirmado en el flujo: Producción por Producción; Calidad por Calidad"
UNRECORDED = f"- C1 {PLAN}: confirmación sin registro en el flujo"
PRE_NOTE = f"- C1 {PLAN}: sin confirmación registrada (plan enviado antes del flujo de confirmación)"


# ------------------------------------------------------------ C1 ----

@pytest.mark.parametrize("state", ["Submitted", ""])
def test_c1_a_plan_submitted_before_the_workflow_passes_with_a_note(w, state):
    _order(w, SO1)
    _plan(w, docstatus=1, wf=state)
    w.docs[("Production Plan", PLAN)].update(creation="2026-11-20 10:00:00", modified="2026-11-20 10:00:00")
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [PRE_NOTE]
    assert _lines(out, "C1")[0] in _group(out, "I (") and _state(out)[0] == "R0.6"


def test_c1_an_old_plan_modified_after_the_workflow_is_still_pre_workflow(w):
    """Round 2b: ERPNext's set_status (Work Orders, Material Request, close, reopen) moves modified past the
    workflow's creation; the plan's creation decides."""
    _order(w, SO1)
    _plan(w, docstatus=1, wf="Submitted")
    w.docs[("Production Plan", PLAN)].update(creation="2026-11-20 10:00:00", modified="2026-12-15 08:00:00")
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [PRE_NOTE] and _state(out)[0] == "R0.6"


def test_c1_a_plan_created_after_the_workflow_submitted_without_records_is_p(w):
    _order(w, SO1)
    _plan(w, docstatus=1, wf="Submitted")
    w.docs[("Production Plan", PLAN)].update(creation="2026-12-10 08:00:00", modified="2026-11-20 10:00:00")
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [UNRECORDED] and _state(out)[0] == "R0.5"


def test_c1_creation_equal_to_the_workflow_creation_is_before_it(w):
    _order(w, SO1)
    _plan(w, docstatus=1, wf="")
    w.docs[("Production Plan", PLAN)]["creation"] = "2026-12-01 08:00:00"
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "C1") == [PRE_NOTE]


@pytest.mark.parametrize("state,docstatus", [("Submitted", 1), ("", 1), ("Confirmed", 0), ("Confirmed", 1)])
def test_c1_done_after_the_workflow_existed_without_a_record_is_p(w, state, docstatus):
    """SF1: written after Workflow.creation and no forward-transition record."""
    _order(w, SO1)
    _plan(w, docstatus=docstatus, wf=state)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [UNRECORDED]
    assert _lines(out, "C1")[0] in _group(out, "P (") and _state(out)[0] == "R0.5"
    assert "sin confirmación registrada" not in out


def test_c1_a_plan_with_no_creation_is_not_taken_as_pre_workflow(w):
    _order(w, SO1)
    _plan(w, docstatus=1, wf="Submitted")
    w.docs[("Production Plan", PLAN)]["creation"] = None
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "C1") == [UNRECORDED]


def test_c1_a_cancelled_plan_with_an_empty_state_is_not_confirmed(w):
    """The reader's M03."""
    _order(w, SO1)
    _plan(w, docstatus=2, wf="")
    w.docs[("Production Plan", PLAN)]["creation"] = "2026-11-20 10:00:00"
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [f"- C1 {PLAN}: el plan no está confirmado (estado -)"]
    assert _state(out)[0] == "R0.5"


def test_c1_a_submitted_plan_with_records_names_them_not_the_note(w):
    _confirmed(w, "Submitted", docstatus=1)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [CONFIRMED_BOTH]
    assert _state(out)[0] == "R0.6"


def test_c1_versions_check_the_old_and_the_new_value(w):
    _order(w, SO1)
    _plan(w, wf="Confirmed")
    _move(w, "2026-12-15 09:00:00", PRODUCER, "Draft", "Awaiting Quality")  # not from Awaiting Production
    _move(w, "2026-12-15 10:00:00", QUALITY, "Awaiting Quality", "Confirmed")
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "C1") == [f"- C1 {PLAN}: confirmado en el flujo: Calidad por "
                                                              f"Calidad"]


def test_c1_a_send_back_from_quality_names_no_confirmer(w):
    """The reader's E2: Awaiting Quality -> Draft is not a confirmation."""
    _order(w, SO1)
    _plan(w, docstatus=1, wf="Submitted")
    _move(w, "2026-12-15 09:00:00", QUALITY, "Awaiting Quality", "Draft")
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [UNRECORDED]
    assert "Calidad por" not in out


def test_c1_a_move_out_of_awaiting_quality_not_into_confirmed_is_no_confirmation(w):
    """The new value is checked too: Awaiting Quality -> Submitted (a state edited outside the workflow, which
    passes through Confirmed) confirms nothing. (Not a move into Draft or Awaiting Production: those start a
    round, round 2c, and would hide the check.)"""
    _order(w, SO1)
    _plan(w, docstatus=1, wf="Submitted")
    _version(w, "2026-12-15 09:00:00", QUALITY, changed=[["workflow_state", "Awaiting Quality", "Submitted"]])
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [UNRECORDED] and "Calidad por" not in out


def test_c1_only_the_current_round_counts(w):
    """The reader's M14: round 1 confirmed both, Quality sent back, round 2 has Production only."""
    _confirmed(w, "Awaiting Quality")
    _move(w, "2026-12-15 11:00:00", QUALITY, "Confirmed", "Draft")
    _move(w, "2026-12-15 11:10:00", PLANNER, "Draft", "Awaiting Production")
    _move(w, "2026-12-15 11:20:00", QUALITY, "Awaiting Production", "Awaiting Quality")
    _version(w, "2026-12-15 11:15:00", PLANNER, changed=[["reserve_stock", 0, 1]])  # before round 2's confirmation
    _version(w, "2026-12-15 11:30:00", PLANNER, changed=[["for_warehouse", "a", "b"]])
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [f"- C1 {PLAN}: falta la confirmación de Calidad"]
    assert _lines(out, "C2") == [f"- C2 {PLAN}: For Warehouse cambiado el 2026-12-15 11:30 por Planeación, después "
                                 f"de la confirmación de Producción (2026-12-15 11:20)"]


def test_c1_a_reset_by_sql_leaves_no_record_the_new_request_starts_the_round(w):
    """Round 2c, the reader's Y1: round 1 confirmed; the warehouse enable resets the plan to Draft by SQL (no
    Version, no Comment); a new request (Draft -> Awaiting Production); the Planner edits."""
    _confirmed(w, "Awaiting Production")
    _move(w, "2026-12-16 08:00:00", PLANNER, "Draft", "Awaiting Production")
    _version(w, "2026-12-16 08:30:00", PLANNER, changed=[["reserve_stock", 0, 1]])
    out = _audit(f"auditar rama 0 {PLAN}")
    assert "C2" not in _ids(out) and "después de la confirmación" not in out
    assert _lines(out, "C1") == [f"- C1 {PLAN}: falta la confirmación de Producción"]


def test_c1_a_reset_by_sql_on_the_comment_path_too(w):
    _order(w, SO1)
    _plan(w, wf="Awaiting Production")
    _comment(w, "2026-12-15 08:50:00", PLANNER, "En espera de Producción")
    _comment(w, "2026-12-15 09:00:00", PRODUCER, "En espera de Calidad")
    _comment(w, "2026-12-15 10:00:00", QUALITY, "Confirmado")
    _comment(w, "2026-12-16 08:00:00", PLANNER, "Awaiting Production")  # after the SQL reset: no Draft comment
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [f"- C1 {PLAN}: falta la confirmación de Producción"]
    assert "por Producción" not in out and "C2" not in _ids(out)


def test_c1_c2_the_site_sequence_after_a_reset_with_no_record(w):
    """Round 2d, the real-site run: round 1 Production confirmed -> SQL reset to Draft (no record) -> a Planner
    edit in Draft -> request -> a new Production confirmation -> an edit. Only the last edit is a C2 line, against
    the NEW confirmation time."""
    _order(w, SO1)
    _plan(w, wf="Awaiting Quality")
    _move(w, "2026-12-15 08:50:00", PLANNER, "Draft", "Awaiting Production")
    _move(w, "2026-12-15 09:00:00", PRODUCER, "Awaiting Production", "Awaiting Quality")
    w.docs[("Production Plan", PLAN)].update(workflow_state="Draft", amb_production_confirmed_by="")  # SQL reset
    _version(w, "2026-12-16 08:00:00", PLANNER, removed=[["po_items", {"idx": 1}]])  # edit in Draft
    out = _audit(f"auditar rama 0 {PLAN}")
    assert "C2" not in _ids(out) and "Producción por" not in out
    assert _lines(out, "C1") == [f"- C1 {PLAN}: el plan no está confirmado (estado Draft)"]

    _move(w, "2026-12-16 08:10:00", PLANNER, "Draft", "Awaiting Production")  # the new request
    w.docs[("Production Plan", PLAN)]["workflow_state"] = "Awaiting Production"
    out = _audit(f"auditar rama 0 {PLAN}")
    assert "C2" not in _ids(out) and _lines(out, "C1") == [f"- C1 {PLAN}: falta la confirmación de Producción"]

    _move(w, "2026-12-16 09:00:00", PRODUCER, "Awaiting Production", "Awaiting Quality")  # new confirmation
    w.docs[("Production Plan", PLAN)].update(workflow_state="Awaiting Quality", amb_production_confirmed_by=PRODUCER)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert "C2" not in _ids(out) and _lines(out, "C1") == [f"- C1 {PLAN}: falta la confirmación de Calidad"]

    _version(w, "2026-12-16 09:30:00", PLANNER, changed=[["for_warehouse", "a", "b"]])
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "C2") == [
        f"- C2 {PLAN}: For Warehouse cambiado el 2026-12-16 09:30 por Planeación, después de la confirmación de "
        f"Producción (2026-12-16 09:00)"]


@pytest.mark.parametrize("state", ["Draft", "Awaiting Production"])
def test_c1_c2_no_current_confirmation_while_draft_or_awaiting_production(w, state):
    """A reset with no record of any kind: the records say Confirmed, the plan says otherwise."""
    _confirmed(w, state)
    w.docs[("Production Plan", PLAN)]["amb_production_confirmed_by"] = PRODUCER  # even a stale confirmer field
    _version(w, "2026-12-16 08:00:00", PLANNER, changed=[["reserve_stock", 0, 1]])
    out = _audit(f"auditar rama 0 {PLAN}")
    assert "C2" not in _ids(out) and " por " not in "".join(_lines(out, "C1"))


def test_c1_awaiting_quality_keeps_production_drops_quality(w):
    """Production's confirmation is carried by Awaiting Quality; Quality's is not."""
    _confirmed(w, "Awaiting Quality")  # records say Confirmed; the plan sits in Awaiting Quality (no record)
    _version(w, "2026-12-16 08:00:00", PLANNER, changed=[["reserve_stock", 0, 1]])
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [f"- C1 {PLAN}: falta la confirmación de Calidad"]
    assert _lines(out, "C2") == [f"- C2 {PLAN}: Reserve Stock cambiado el 2026-12-16 08:00 por Planeación, después "
                                 f"de la confirmación de Producción (2026-12-15 09:00)"]


def test_c1_c2_the_round_still_matters_when_the_state_carries_a_confirmation(w):
    """The state check does not replace the round: after a reset with no record and a new request, the plan sits
    in Awaiting Quality but this round's Production confirmation left a comment in a language the audit does not
    read. Round 1's confirmer must not stand in for it (C1 names no one, C2 has no baseline)."""
    _order(w, SO1)
    _plan(w, wf="Awaiting Quality")
    _comment(w, "2026-12-15 08:50:00", PLANNER, "Awaiting Production")
    _comment(w, "2026-12-15 09:00:00", PRODUCER, "Awaiting Quality")  # round 1
    # the warehouse enable's SQL reset: no record; then the new request
    _comment(w, "2026-12-16 08:00:00", PLANNER, "Awaiting Production")
    _comment(w, "2026-12-16 08:10:00", PRODUCER, "En attente de Qualité")  # not a name the audit reads
    _version(w, "2026-12-16 08:30:00", PLANNER, changed=[["reserve_stock", 0, 1]])
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [f"- C1 {PLAN}: falta la confirmación de Calidad"]
    assert "C2" not in _ids(out) and "después de la confirmación" not in out


def test_c2_a_quality_confirmation_the_state_no_longer_carries_is_no_baseline(w):
    """The plan sits in Awaiting Quality (reset with no record): a Quality confirmation on record is not current."""
    _order(w, SO1)
    _plan(w, wf="Awaiting Quality")
    _move(w, "2026-12-15 10:00:00", QUALITY, "Awaiting Quality", "Confirmed")
    _version(w, "2026-12-15 10:30:00", PLANNER, changed=[["reserve_stock", 0, 1]])
    out = _audit(f"auditar rama 0 {PLAN}")
    assert "C2" not in _ids(out) and "Calidad por" not in out


def test_c1_spanish_comment_names_are_read_as_transitions(w):
    """A07 (the reader's Y2): the Spanish next-state names, and "Draft" untranslated, are transitions: a send-back
    in comments starts a new round, and the round's Spanish confirmations name their roles."""
    _order(w, SO1)
    _plan(w, docstatus=1, wf="Submitted")
    _comment(w, "2026-12-15 08:00:00", PLANNER, "En espera de Producción")
    _comment(w, "2026-12-15 08:10:00", PRODUCER, "En espera de Calidad")
    _comment(w, "2026-12-15 08:20:00", QUALITY, "Draft")  # send-back: round 1 dropped
    _comment(w, "2026-12-15 08:50:00", PLANNER, "En espera de Producción")
    _comment(w, "2026-12-15 09:00:00", PRODUCER, "En espera de Calidad")
    _comment(w, "2026-12-15 10:00:00", QUALITY, "Confirmado")
    _comment(w, "2026-12-15 10:10:00", PLANNER, "Submitted")
    w.track_changes["Production Plan"] = 0
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [CONFIRMED_BOTH]
    assert _lines(out, "C2") == [f"- C2 {PLAN}: no verificable: el plan de producción no guarda historial de cambios "
                                 f"/ not checkable: the production plan keeps no change history"]


def test_c1_the_newest_forward_transition_of_the_round_names_the_role(w):
    _confirmed(w)
    _move(w, "2026-12-15 10:30:00", PLANNER, "Awaiting Quality", "Confirmed")  # a later one in the same round
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "C1") == [
        f"- C1 {PLAN}: confirmado en el flujo: Producción por Producción; Calidad por Planeación"]


@pytest.mark.parametrize("names", [("Awaiting Production", "Awaiting Quality", "Confirmed"),
                                   ("En espera de Producción", "En espera de Calidad", "Confirmado")])
def test_c1_workflow_comments_in_english_or_spanish(w, names):
    _order(w, SO1)
    _plan(w, docstatus=1, wf="Submitted")
    _comment(w, "2026-12-15 08:50:00", PLANNER, names[0])
    _comment(w, "2026-12-15 09:00:00", PRODUCER, names[1])
    _comment(w, "2026-12-15 10:00:00", QUALITY, names[2])
    _comment(w, "2026-12-15 10:10:00", PLANNER, "Submitted")  # Draft and Submitted stay English
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "C1") == [CONFIRMED_BOTH]


def test_c1_comments_after_a_send_back_start_a_new_round(w):
    _order(w, SO1)
    _plan(w, wf="Awaiting Quality")
    _comment(w, "2026-12-15 09:00:00", PRODUCER, "En espera de Calidad")
    _comment(w, "2026-12-15 09:10:00", QUALITY, "Draft")
    _comment(w, "2026-12-15 09:20:00", PLANNER, "Awaiting Production")
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [f"- C1 {PLAN}: falta la confirmación de Calidad"]
    assert "C2" not in _ids(out)  # no confirmation in the current round: nothing to compare against


def test_c1_comments_are_not_read_when_versions_record_the_state(w):
    _confirmed(w)
    _comment(w, "2026-12-15 10:30:00", PLANNER, "Draft")  # read, it would start a new round
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "C1") == [CONFIRMED_BOTH]


def test_c1_the_warehouse_confirmer_field_names_production(w):
    _order(w, SO1)
    _plan(w, wf="Awaiting Quality")
    w.docs[("Production Plan", PLAN)]["amb_production_confirmed_by"] = PRODUCER
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [f"- C1 {PLAN}: falta la confirmación de Calidad"]
    w.docs[("Production Plan", PLAN)]["workflow_state"] = "Confirmed"
    _move(w, "2026-12-15 10:00:00", QUALITY, "Awaiting Quality", "Confirmed")
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [CONFIRMED_BOTH]
    assert PRODUCER not in out
    assert "C2" not in _ids(out)


def test_c1_the_measured_version_shapes_submit_included_say_no_c2(w):
    """The whole real sequence (Request, Confirm Production with the confirmer field, Confirm Quality, Submit with
    docstatus): both confirmers named, and the confirmer field and docstatus entries are no C2 change."""
    _confirmed(w, "Submitted", docstatus=1)
    w.docs[("Production Plan", PLAN)]["amb_production_confirmed_by"] = PRODUCER
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [CONFIRMED_BOTH]
    assert "C2" not in _ids(out) and PRODUCER not in out


def test_c1_an_empty_confirmer_field_is_empty(w):
    """After a send-back the Link is "" (cstr): it names no one."""
    _order(w, SO1)
    _plan(w, wf="Awaiting Quality")
    w.docs[("Production Plan", PLAN)]["amb_production_confirmed_by"] = ""
    _move(w, "2026-12-15 09:00:00", PRODUCER, "Awaiting Production", "Awaiting Quality")
    _move(w, "2026-12-15 09:30:00", QUALITY, "Awaiting Quality", "Draft")
    _move(w, "2026-12-15 09:40:00", PLANNER, "Draft", "Awaiting Production")
    w.docs[("Production Plan", PLAN)]["workflow_state"] = "Awaiting Production"
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [f"- C1 {PLAN}: falta la confirmación de Producción"]
    assert "Producción por" not in out


def test_c1_completed_workflow_actions_name_no_one(w):
    _order(w, SO1)
    _plan(w, docstatus=1, wf="Submitted")
    w.row("Workflow Action", reference_doctype="Production Plan", reference_name=PLAN, status="Completed",
          workflow_state="Awaiting Production", completed_by=PRODUCER, completed_by_role="Manufacturing User",
          modified="2026-12-15 09:00:00")
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "C1") == [UNRECORDED]


# ------------------------------------------------------------ O2 / O5 ----

def test_o2_a_plain_item_passes(w):
    _order(w, SO1)
    w.docs[("Item", PT)].update(variant_of=None, has_variants=0)
    _plan(w)
    assert "O2" not in _ids(_audit(f"auditar rama 0 {PLAN}"))


def test_o2_a_template_fails(w):
    _order(w, SO1)
    w.docs[("Item", PT)].update(variant_of=None, has_variants=1)
    _plan(w)
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "O2") == [
        f"- O2 {SO1}: el artículo {PT} es una plantilla, no una variante"]


def test_o5_an_empty_packing_plan_is_information(w):
    _order(w, SO1, pack=False)
    _plan(w)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "O5") == [f"- O5 {SO1}: sin renglones de plan de empaque"]
    assert _lines(out, "O5")[0] in _group(out, "I (")


def test_o5_a_kilo_mismatch_stays_s(w):
    _order(w, SO1)
    w.docs[("Sales Order", SO1)]["custom_pack_plan"][0].group_net_kg = 150
    _plan(w)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "O5") and _lines(out, "O5")[0] in _group(out, "S (")


# ------------------------------------------------------------ W4 ----

@pytest.mark.parametrize("own,digit", [("3", "3"), ("3 (Juice)", "3"), ("12", "12")])
def test_w4_the_orders_plant_code_with_a_digit_is_an_information_line(w, own, digit):
    _submitted_plan(w)
    _wo_set(w, WO_GEL, custom_plant_code=own)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "W4") == [f"- W4 {WO_GEL}: Production Plant AMB vacía: el número de lote tomará el dígito "
                                 f"{digit} del Plant Code de la orden (custom_plant_code)"]
    assert _lines(out, "W4")[0] in _group(out, "I (")
    assert "(W4)" not in _state(out)[1]


@pytest.mark.parametrize("own", ["Dry", "Mix", "Juice", "  ", "", None, " 3"])
def test_w4_a_word_or_blank_plant_code_is_still_the_defect(w, own):
    """Hugh's ruling: the minter takes only leading digits (else "1", Mix's); " 3" has none either."""
    _submitted_plan(w)
    _wo_set(w, WO_GEL, custom_plant_code=own)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "W4") == [f"- W4 {WO_GEL}: Production Plant AMB vacía: su número de lote tomaría el dígito de Mix"]
    assert _lines(out, "W4")[0] in _group(out, "D (") and "(W4)" in _state(out)[1]


def test_w4_mirrors_the_lot_minter():
    """The agent's digit equals the minter's rule (batch_amb set_batch_naming: leading digits, else "1") for every
    value the minter would not turn into Mix's "1"."""
    import re

    from raven_ai_agent.api.handlers.branch0_audit import _mint_digit

    for value in ("3", "3 (Juice)", "12", "Dry", "Mix", "  ", "", " 3", "1", "0"):
        m = re.match(r"\d+", str(value))
        minted = m.group() if m else "1"
        assert _mint_digit(value) == (minted if m else None), value


# ------------------------------------------------------------ no autonomy prefix ----

def _routes_texts(w, monkeypatch, text):
    from raven_ai_agent.api import agent as agent_mod
    from raven_ai_agent.api import agent_role, ai_settings
    from raven_ai_agent.api.agent import RaymondLucyAgent
    from raven_ai_agent.api.agent_v2 import RaymondLucyAgentV2
    from raven_ai_agent.api.command_router import CommandRouterMixin

    _no_provider(monkeypatch)
    monkeypatch.setattr(agent_role, "require_agent_role", lambda: None)
    monkeypatch.setattr(ai_settings, "api_switched_off", lambda: None)
    out = {"process_message": agent_mod.process_message(text)["response"]}
    with _cg().chat_scope(AUTHOR, "api", "api"):
        agent = SimpleNamespace(execute_workflow_command=MagicMock(side_effect=AssertionError("router")))
        out["v1_process_query"] = RaymondLucyAgent.process_query(agent, text)["response"]
        v2 = SimpleNamespace(skill_router=MagicMock(), user=AUTHOR)
        out["v2_process_query"] = RaymondLucyAgentV2.process_query(v2, text)["response"]
        routed = CommandRouterMixin.execute_workflow_command(SimpleNamespace(user=AUTHOR), text)
        out["router"] = routed["message"]
        # the router's result through the V1 and V2 workflow wrappers (where the prefix is added)
        out["v1_workflow_reply"] = RaymondLucyAgent._workflow_reply(routed)["response"]
        out["v2_workflow_format"] = RaymondLucyAgentV2._format_workflow_result(
            SimpleNamespace(_provider_name=lambda: "none"), routed)["response"]
    chat = V1Chat(w, monkeypatch, v2=False)
    out["hook_ai"] = chat.say(f"@ai {text}")
    out["hook_bot"] = chat.say(f"@sales_order_bot {text}")
    return out


@pytest.mark.parametrize("kind", ["plan", "unknown"])
def test_no_autonomy_prefix_on_any_route(w, monkeypatch, kind):
    _clean_plan(w)
    text = f"auditar rama 0 {PLAN}" if kind == "plan" else "auditar rama 0 NO-EXISTE-9999"
    for route, reply in _routes_texts(w, monkeypatch, text).items():
        assert "AUTONOMY" not in reply and "CONFIDENCE" not in reply, route
        assert reply.startswith("Rama 0 " if kind == "plan" else NOT_FOUND), (route, reply[:60])


def test_the_prefix_stays_for_other_workflow_results():
    from raven_ai_agent.api.agent import RaymondLucyAgent

    assert RaymondLucyAgent._workflow_reply({"success": True, "message": "ok"})["response"].startswith(
        "[AUTONOMY: LEVEL 1]")


@pytest.mark.parametrize("result", [{"success": True, "message": "Rama 0 del plan, texto de otro handler"},
                                    {"success": True, "message": "ok", "branch0_audit": "yes"},
                                    {"success": True, "message": "ok", "branch0_audit": 1}])
def test_only_the_audit_mark_itself_drops_the_prefix(result):
    """The reader's M09 (a success whose text looks like the audit) and M08 (a truthy mark that is not True)."""
    from raven_ai_agent.api import reply_labels

    assert reply_labels.prefix(result).startswith("[AUTONOMY: LEVEL")


# ------------------------------------------------------------ C2 ----

def test_c2_rows_changed_after_a_confirmation_labels_time_role_no_values(w):
    _confirmed(w)
    _version(w, "2026-12-15 08:00:00", PLANNER, changed=[["reserve_stock", 0, 1]])  # before: not reported
    _version(w, "2026-12-15 11:30:00", PLANNER,
             changed=[["reserve_stock", 0, 1], ["workflow_state", "Awaiting Quality", "Confirmed"]],
             row_changed=[["sub_assembly_items", 1, "row-9999", [["qty", 200, 9999]]]],
             added=[["mr_items", {"item_code": "MP-SECRETO-9999", "quantity": 9999}]])
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C2") == [f"- C2 {PLAN}: Reserve Stock, Sub Assembly Items, Raw Materials cambiado el "
                                 f"2026-12-15 11:30 por Planeación, después de la confirmación de Producción "
                                 f"(2026-12-15 09:00)"]
    assert _lines(out, "C2")[0] in _group(out, "P (")
    assert "9999" not in out and "MP-SECRETO" not in out and PLANNER not in out
    assert _state(out)[0] == "R0.6"  # C2 is not a gate


@pytest.mark.parametrize("table,label", [("po_items", "Assembly Items"), ("sub_assembly_items", "Sub Assembly Items"),
                                         ("mr_items", "Raw Materials"), ("sales_orders", "Sales Orders"),
                                         ("material_requests", "Material Requests")])
def test_c2_each_table(w, table, label):
    _confirmed(w)
    _version(w, "2026-12-15 12:00:00", PRODUCER, removed=[[table, {"idx": 1}]])
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "C2") == [
        f"- C2 {PLAN}: {label} cambiado el 2026-12-15 12:00 por Producción, después de la confirmación de Producción "
        f"(2026-12-15 09:00)"]


def test_c2_after_only_the_production_confirmation(w):
    _order(w, SO1)
    _plan(w, wf="Awaiting Quality")
    _move(w, "2026-12-15 09:00:00", PRODUCER, "Awaiting Production", "Awaiting Quality")
    _version(w, "2026-12-15 09:30:00", PLANNER, changed=[["for_warehouse", "a", "b"]])
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "C2") == [
        f"- C2 {PLAN}: For Warehouse cambiado el 2026-12-15 09:30 por Planeación, después de la confirmación de "
        f"Producción (2026-12-15 09:00)"]


@pytest.mark.parametrize("field,label", [("include_non_stock_items", "Include Non Stock Items"),
                                         ("include_subcontracted_items", "Include Subcontracted Items"),
                                         ("combine_items", "Consolidate Sales Order Items"),
                                         ("combine_sub_items", "Consolidate Sub Assembly Items"),
                                         ("sub_assembly_warehouse", "Sub Assembly Warehouse")])
def test_c2_watches_the_other_switches(w, field, label):
    """SF2."""
    _confirmed(w)
    _version(w, "2026-12-15 12:00:00", PLANNER, changed=[[field, 0, 1]])
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "C2") == [
        f"- C2 {PLAN}: {label} cambiado el 2026-12-15 12:00 por Planeación, después de la confirmación de "
        f"Producción (2026-12-15 09:00)"]


def test_c2_a_change_at_exactly_the_confirmation_time_does_not_count(w):
    """The reader's M10: a change with the confirmation's own time was saved with it (the same save), so only a
    later one counts."""
    _confirmed(w)
    _version(w, "2026-12-15 09:00:00", PLANNER, changed=[["reserve_stock", 0, 1]])
    assert "C2" not in _ids(_audit(f"auditar rama 0 {PLAN}"))
    _version(w, "2026-12-15 09:00:01", PLANNER, changed=[["reserve_stock", 1, 0]])
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "C2")


def test_c2_a_confirmation_with_no_time_is_no_baseline(w):
    """The reader's M16: a confirmation with no time names its role (C1) but is not compared against (C2)."""
    _order(w, SO1)
    _plan(w, wf="Confirmed")
    _move(w, None, PRODUCER, "Awaiting Production", "Awaiting Quality")
    _move(w, None, QUALITY, "Awaiting Quality", "Confirmed")
    _version(w, "2026-12-15 12:00:00", PLANNER, changed=[["reserve_stock", 0, 1]])
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [CONFIRMED_BOTH]
    assert "C2" not in _ids(out)


def test_c2_a_send_back_then_an_edit_is_not_after_a_confirmation(w):
    """The reader's E1: Production sends back, the Planner edits and asks again."""
    _order(w, SO1)
    _plan(w, wf="Awaiting Production")
    w.row("Workflow Action", reference_doctype="Production Plan", reference_name=PLAN, status="Completed",
          workflow_state="Awaiting Production", completed_by=PRODUCER, completed_by_role="Manufacturing User",
          modified="2026-12-15 09:00:00")
    _move(w, "2026-12-15 09:00:00", PRODUCER, "Awaiting Production", "Draft")
    _version(w, "2026-12-15 09:30:00", PLANNER, changed=[["reserve_stock", 1, 0]])
    _move(w, "2026-12-15 09:40:00", PLANNER, "Draft", "Awaiting Production")
    out = _audit(f"auditar rama 0 {PLAN}")
    assert "después de la confirmación" not in out and "C2" not in _ids(out)
    assert _lines(out, "C1") == [f"- C1 {PLAN}: falta la confirmación de Producción"]


def test_c2_without_track_changes_is_not_checkable(w):
    """B2: Production Plan keeps no Versions: C2 says so, once a confirmation exists."""
    w.track_changes["Production Plan"] = 0
    _order(w, SO1)
    _plan(w, wf="Confirmed")
    _comment(w, "2026-12-15 09:00:00", PRODUCER, "En espera de Calidad")
    _comment(w, "2026-12-15 10:00:00", QUALITY, "Confirmado")
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C2") == [f"- C2 {PLAN}: no verificable: el plan de producción no guarda historial de cambios "
                                 f"/ not checkable: the production plan keeps no change history"]
    assert _lines(out, "C2")[0] in _group(out, "P (") and _state(out)[0] == "R0.6"


def test_c2_without_track_changes_and_no_confirmation_or_workflow_is_silent(w):
    w.track_changes["Production Plan"] = 0
    _order(w, SO1)
    _plan(w, wf="Awaiting Production")
    assert "C2" not in _ids(_audit(f"auditar rama 0 {PLAN}"))
    w.tables["Workflow"] = []
    assert "C2" not in _ids(_audit(f"auditar rama 0 {PLAN}"))


def test_c2_other_fields_and_the_state_change_say_nothing(w):
    _confirmed(w)
    _version(w, "2026-12-15 11:00:00", PLANNER,
             changed=[["workflow_state", "Awaiting Quality", "Confirmed"], ["description", "a", "b"]])
    assert "C2" not in _ids(_audit(f"auditar rama 0 {PLAN}"))


def test_c2_without_a_confirmation_or_a_workflow_says_nothing(w):
    _order(w, SO1)
    _plan(w, wf="Draft")
    _version(w, "2026-12-15 11:00:00", PLANNER, changed=[["reserve_stock", 0, 1]])
    assert "C2" not in _ids(_audit(f"auditar rama 0 {PLAN}"))
    w.tables["Workflow"] = []
    assert "C2" not in _ids(_audit(f"auditar rama 0 {PLAN}"))


# ------------------------------------------------------------ W6 reason in Spanish ----

def _no_row_matcher(monkeypatch, with_lang, calls):
    from t501_fakes import fake_module

    if with_lang:
        def match_row(rows, plant_code, item_code, item_group, lang=None):
            calls.append(lang)
            return None, ("ninguna fila es de la planta Mix" if lang == "es" else "no row of it is for plant Mix")
    else:
        def match_row(rows, plant_code, item_code, item_group):  # a warehouse head before TASKS-528
            calls.append("old")
            return None, "no row of it is for plant Mix"
    fake_module(monkeypatch, "rnd_warehouse_management.rnd_warehouse_management.plan_defaults", match_row=match_row)


def test_w6_asks_the_matcher_for_its_reason_in_spanish(w, monkeypatch):
    calls = []
    _no_row_matcher(monkeypatch, True, calls)
    _submitted_plan(w)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert calls and set(calls) == {"es"}
    assert _lines(out, "W6") and all(ln.endswith("ninguna fila es de la planta Mix") for ln in _lines(out, "W6"))


def test_w6_an_older_matcher_without_lang_gives_its_own_reason(w, monkeypatch):
    calls = []
    _no_row_matcher(monkeypatch, False, calls)
    _submitted_plan(w)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert calls and set(calls) == {"old"}
    assert _lines(out, "W6") and all(ln.endswith("no row of it is for plant Mix") for ln in _lines(out, "W6"))
    assert "no se pudo elegir" not in out
