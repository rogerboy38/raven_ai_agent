"""TASKS-541 (agent half): ruling 84's C1 I line when the Production confirmer is also the round's requester or the
latest editor (item 1); the warehouse `enable` record of a move made by UPDATE read as a move (item 4). DB-free, on
the t527 fakes."""

import pytest

from test_t527_branch0_audit import (  # noqa: F401  (w is the fixture)
    PLAN, PLANNER, PRODUCER, QUALITY, WORKFLOW, _lines, _plan, w,
)
from test_t528_branch0_rulings import _comment, _move, _version
from test_t532_step_role_label import STEPS as TWO_STEPS
from test_t534_branch0_fixes import _every_role
from test_t537_branch0 import _c2, _edit, _edit_states, _line
from test_t538_one_step import ONE, ONE_STEP, _run, _site

C1_ONE = ONE
REQUEST = (f"- C1 {PLAN}: la confirmación de Producción la dio la misma persona que pidió la confirmación: "
           f"el plan no tuvo dos personas")
EDIT = (f"- C1 {PLAN}: la confirmación de Producción la dio la misma persona que hizo el último cambio vigilado "
        f"del plan antes de confirmarlo: el plan no tuvo dos personas")
BOTH = (f"- C1 {PLAN}: la confirmación de Producción la dio la misma persona que pidió la confirmación e hizo el "
        f"último cambio vigilado del plan antes de confirmarlo: el plan no tuvo dos personas")
ADMIN = "Administrator"
EVERYONE = "todo.t541@example.invalid"


def _c1(w):
    return _lines(_run(w), "C1")


def _one_step(w, state="Confirmed", docstatus=0):
    _site(w, ONE_STEP)
    _plan(w, wf=state, docstatus=docstatus)


def _request(w, owner, when="2026-12-15 08:50:00"):
    _move(w, when, owner, "Draft", "Awaiting Production")


def _confirm(w, owner, when="2026-12-15 09:00:00"):
    _version(w, when, owner, changed=[["workflow_state", "Awaiting Production", "Confirmed"],
                                      ["amb_production_confirmed_by", "", owner]])


# =========================================================== item 1 · ruling 84 ====

def test_a_normal_plan_says_nothing_new(w):
    _one_step(w)
    _edit(w, PLANNER, "2026-12-15 08:40:00")  # the Planner edits in Draft, requests; Production confirms
    _request(w, PLANNER)
    _confirm(w, PRODUCER)
    assert _c1(w) == [C1_ONE]


def test_the_requester_who_confirmed_gets_the_line(w):
    _one_step(w)
    _request(w, PRODUCER)
    _confirm(w, PRODUCER)
    assert _c1(w) == [C1_ONE, REQUEST]


def test_the_latest_editor_who_confirmed_gets_the_line(w):
    _one_step(w)
    _request(w, PLANNER)
    _edit(w, PRODUCER, "2026-12-15 08:55:00")  # a watched change while Awaiting Production (a direct write)
    _confirm(w, PRODUCER)
    assert _c1(w) == [C1_ONE, EDIT]


def test_an_edit_in_draft_before_the_request_counts_as_the_latest_change(w):
    _one_step(w)
    _edit(w, PRODUCER, "2026-12-15 08:40:00")
    _request(w, PLANNER)
    _confirm(w, PRODUCER)
    assert _c1(w) == [C1_ONE, EDIT]


def test_only_the_latest_watched_change_counts(w):
    _one_step(w)
    _edit(w, PRODUCER, "2026-12-15 08:40:00")
    _edit(w, PLANNER, "2026-12-15 08:45:00", added=[["po_items", {"name": "row-po-9999"}]])
    _request(w, PLANNER)
    _confirm(w, PRODUCER)
    assert _c1(w) == [C1_ONE]


def test_a_change_to_no_watched_field_is_not_an_edit(w):
    _one_step(w)
    _request(w, PLANNER)
    _version(w, "2026-12-15 08:55:00", PRODUCER, changed=[["description_t541", "", "x"]])
    _confirm(w, PRODUCER)
    assert _c1(w) == [C1_ONE]


def test_requester_and_latest_editor_both(w):
    _one_step(w)
    _edit(w, PRODUCER, "2026-12-15 08:40:00")
    _request(w, PRODUCER)
    _confirm(w, PRODUCER)
    assert _c1(w) == [C1_ONE, BOTH]


def test_a_plan_with_an_earlier_round_counts_only_the_current_request(w):
    _one_step(w)
    _request(w, PRODUCER, "2026-12-14 08:50:00")  # round 1: requested by the later confirmer, sent back
    _move(w, "2026-12-14 09:00:00", PRODUCER, "Awaiting Production", "Draft")
    _request(w, PLANNER)  # round 2
    _confirm(w, PRODUCER)
    assert _c1(w) == [C1_ONE]


def test_the_current_rounds_request_counts_after_an_earlier_round(w):
    _one_step(w)
    _request(w, PLANNER, "2026-12-14 08:50:00")
    _move(w, "2026-12-14 09:00:00", PRODUCER, "Awaiting Production", "Draft")
    _request(w, PRODUCER)
    _confirm(w, PRODUCER)
    assert _c1(w) == [C1_ONE, REQUEST]


def test_an_edit_after_the_confirmation_is_c2s_not_c1s(w):
    _one_step(w)
    _request(w, PLANNER)
    _confirm(w, PRODUCER)
    _edit(w, PRODUCER)
    assert _c1(w) == [C1_ONE]


def test_a_submitted_plan_whose_confirmer_requested_gets_the_line(w):
    _one_step(w, "Submitted", 1)
    _request(w, PRODUCER)
    _confirm(w, PRODUCER)
    _move(w, "2026-12-15 10:10:00", PLANNER, "Confirmed", "Submitted")
    assert _c1(w) == [C1_ONE, REQUEST]


def test_a_confirmation_with_no_record_says_nothing_new(w):
    _one_step(w)
    w.docs[("Production Plan", PLAN)]["amb_production_confirmed_by"] = PRODUCER  # the confirmer field alone
    assert _c1(w) == [C1_ONE]


def test_a_waiting_plan_says_nothing_of_it(w):
    _one_step(w, "Awaiting Production")
    _request(w, PRODUCER)
    assert _c1(w) == [f"- C1 {PLAN}: falta la confirmación de Producción"]


def test_two_step_plans_read_production_s_confirmation(w):
    _site(w, TWO_STEPS)
    _plan(w, wf="Confirmed")
    _request(w, PRODUCER)
    _move(w, "2026-12-15 09:00:00", PRODUCER, "Awaiting Production", "Awaiting Quality")
    _move(w, "2026-12-15 10:00:00", QUALITY, "Awaiting Quality", "Confirmed")
    assert _c1(w)[1:] == [REQUEST]


def test_the_line_names_no_one(w):
    _one_step(w)
    _edit(w, PRODUCER, "2026-12-15 08:40:00")
    _request(w, PRODUCER)
    _confirm(w, PRODUCER)
    out = _run(w)
    for user in (PRODUCER, PLANNER):
        assert user not in out and user.split("@")[0] not in out


# ================================================== item 4 · enable's record ====

def _enable_move(w, when, old, new, old_by=None, new_by=None, owner=ADMIN):
    """The Version row rnd pp_workflow.record_move inserts (rnd 9c43aeb, TASKS-541 item 4): the save_version shape,
    a field listed only when it changed, marked by updater_reference (ENABLE_REFERENCE)."""
    changed = [["workflow_state", old or "", new or ""]] if (old or "") != (new or "") else []
    if (old_by or "") != (new_by or ""):
        changed.append(["amb_production_confirmed_by", old_by or "", new_by or ""])
    _version(w, when, owner, changed=changed, added=[], removed=[], row_changed=[], data_import=None,
             updater_reference={"doctype": "Workflow", "docname": WORKFLOW,
                                "label": "enable"})


def _promoted(w):
    """A two-step plan Production confirmed (Awaiting Quality), promoted to Confirmed by enable after ruling 81."""
    _one_step(w)
    _request(w, PLANNER)
    _move(w, "2026-12-15 09:00:00", PRODUCER, "Awaiting Production", "Awaiting Quality")
    _enable_move(w, "2026-12-15 09:30:00", "Awaiting Quality", "Confirmed")


def test_a_plan_promoted_by_enable_keeps_production_s_confirmation(w):
    _promoted(w)
    assert _c1(w) == [C1_ONE]  # enable's Administrator is no confirmer, requester or editor


def test_a_plan_promoted_by_enable_then_edited_is_labelled_by_confirmed_s_editing_roles(w):
    """VM3's stranded case: without the record the edit is placed in Awaiting Quality, which the one-step workflow
    has no editing roles for, and the label falls back to the first match ("Ventas") with no mark."""
    _promoted(w)
    _edit_states(w, only={"Confirmed": ["Planeacion"]}, states=("Draft", "Awaiting Production", "Confirmed"))
    w.user_roles[EVERYONE] = _every_role()
    _edit(w, EVERYONE)
    assert _c2(w) == [_line("Reserve Stock", "Planeación")]


def test_a_plan_promoted_by_enable_then_edited_without_the_role_is_marked(w):
    _promoted(w)
    _edit_states(w, only={"Confirmed": ["Planeacion"]}, states=("Draft", "Awaiting Production", "Confirmed"))
    w.user_roles[EVERYONE] = ["Sales User"]
    _edit(w, EVERYONE)
    assert _c2(w) == [_line("Reserve Stock", "Ventas (sin el rol de edición)")]


def test_enable_s_reset_to_draft_starts_a_new_round(w):
    _one_step(w, "Awaiting Production")
    _request(w, PLANNER, "2026-12-14 08:50:00")
    _confirm(w, PRODUCER, "2026-12-14 09:00:00")
    _enable_move(w, "2026-12-15 08:00:00", "Confirmed", "Draft", PRODUCER, None)  # disable, then enable
    _request(w, PRODUCER)
    out = _run(w)
    assert _lines(out, "C1") == [f"- C1 {PLAN}: falta la confirmación de Producción"]
    assert _lines(out, "C2") == []


@pytest.mark.parametrize("now", ["Confirmed", "Awaiting Production"])
def test_states_at_reads_enable_s_record_as_a_move(now):
    from raven_ai_agent.api.handlers.branch0_audit import _states_at

    datas = [{"changed": [["workflow_state", "Awaiting Production", "Awaiting Quality"]]},
             {"changed": [["workflow_state", "Awaiting Quality", "Confirmed"]],
              "updater_reference": {"doctype": "Workflow", "label": "enable"}},
             {"changed": [["reserve_stock", 0, 1]]}]
    assert _states_at(datas, "workflow_state", now) == ["Awaiting Production", "Awaiting Quality", "Confirmed"]


def test_enable_s_row_is_never_a_confirmation(w):
    """A move into Confirmed marked as enable's (not one enable makes; a guard): its owner confirmed nothing."""
    _one_step(w)
    _request(w, PLANNER)
    _enable_move(w, "2026-12-15 09:30:00", "Awaiting Production", "Confirmed")
    assert _c1(w) == [f"- C1 {PLAN}: confirmación sin registro en el flujo"]


def test_enable_s_row_is_never_a_request(w):
    _one_step(w)
    _enable_move(w, "2026-12-15 08:50:00", "Draft", "Awaiting Production", owner=PRODUCER)
    _confirm(w, PRODUCER)
    assert _c1(w) == [C1_ONE]


def test_enable_s_row_is_never_an_edit_for_c1_or_c2(w):
    """A watched field on enable's row (not one enable writes; a guard), before and after the confirmation, owned by
    the confirmer: neither the latest editor (C1) nor a change after the confirmation (C2)."""
    _one_step(w)
    _request(w, PLANNER)
    _version(w, "2026-12-15 08:55:00", PRODUCER, changed=[["reserve_stock", 0, 1]],
             updater_reference={"doctype": "Workflow", "docname": WORKFLOW, "label": "enable"})
    _confirm(w, PRODUCER)
    _version(w, "2026-12-15 11:30:00", PRODUCER, changed=[["reserve_stock", 1, 0]],
             updater_reference={"doctype": "Workflow", "docname": WORKFLOW, "label": "enable"})
    out = _run(w)
    assert _lines(out, "C1") == [C1_ONE]
    assert _lines(out, "C2") == []


def test_a_confirmer_only_reset_row_is_no_move(w):
    """enable on a Draft plan holding a confirmer: the row lists only the confirmer (rnd 9c43aeb); the next round
    reads as usual and a later edit is placed in Confirmed."""
    _one_step(w)
    _enable_move(w, "2026-12-15 08:00:00", "Draft", "Draft", PRODUCER, None)
    _request(w, PLANNER)
    _confirm(w, PRODUCER)
    _edit_states(w, only={"Confirmed": ["Planeacion"]}, states=("Draft", "Awaiting Production", "Confirmed"))
    w.user_roles[EVERYONE] = _every_role()
    _edit(w, EVERYONE)
    out = _run(w)
    assert _lines(out, "C1") == [C1_ONE]
    assert _lines(out, "C2") == [_line("Reserve Stock", "Planeación")]


# ================================== SF-c · enable's rows alone are no record of the steps ====

def test_track_changes_off_a_plan_promoted_by_enable_reads_its_comments(w):
    """Track Changes off: the steps left only "Workflow" Comments, and enable's promotion its Version row (rnd
    record_move writes it regardless). C1 still reads Production's confirmation from the Comments."""
    _one_step(w)
    _comment(w, "2026-12-15 08:50:00", PLANNER, "Awaiting Production")
    _comment(w, "2026-12-15 09:00:00", PRODUCER, "Awaiting Quality")
    _enable_move(w, "2026-12-15 09:30:00", "Awaiting Quality", "Confirmed")
    assert _c1(w) == [C1_ONE]


def test_track_changes_off_enable_s_reset_then_a_new_round_in_comments(w):
    _one_step(w)
    _comment(w, "2026-12-14 08:50:00", PRODUCER, "Awaiting Production")
    _comment(w, "2026-12-14 09:00:00", PRODUCER, "Confirmed")
    _enable_move(w, "2026-12-15 08:00:00", "Confirmed", "Draft", PRODUCER, None)  # disable, then enable
    _comment(w, "2026-12-15 08:50:00", PLANNER, "Awaiting Production")
    _comment(w, "2026-12-15 09:00:00", PRODUCER, "Confirmed")
    assert _c1(w) == [C1_ONE]  # round 1's requester (the confirmer) no longer counts


def test_track_changes_off_the_comment_path_keeps_ruling_84_s_line(w):
    _one_step(w)
    _enable_move(w, "2026-12-15 08:00:00", "", "Draft")  # enable filled an empty state
    _comment(w, "2026-12-15 08:50:00", PRODUCER, "Awaiting Production")
    _comment(w, "2026-12-15 09:00:00", PRODUCER, "Confirmed")
    assert _c1(w) == [C1_ONE, REQUEST]


def test_comments_are_still_not_read_when_versions_record_a_step(w):
    _one_step(w)
    _request(w, PLANNER)
    _confirm(w, PRODUCER)
    _comment(w, "2026-12-15 08:55:00", PRODUCER, "Awaiting Production")  # would make the confirmer the requester
    assert _c1(w) == [C1_ONE]


def test_a_comment_s_from_is_the_enable_row_before_it(w):
    """enable put the plan in Draft; a "Confirmed" Comment right after it is Draft -> Confirmed, no forward step
    (a first comment with nothing before it would count as one)."""
    _one_step(w)
    _enable_move(w, "2026-12-15 08:00:00", "", "Draft")
    _comment(w, "2026-12-15 09:00:00", PRODUCER, "Confirmed")
    assert _c1(w) == [f"- C1 {PLAN}: confirmación sin registro en el flujo"]


def test_a_comment_before_a_later_enable_row_takes_no_from_from_it(w):
    """Delta read A5: the only Comment (Production's step into Awaiting Quality) precedes enable's promotion in time;
    the merge is in time order, so its "from" is not the enable row that comes after it."""
    _one_step(w)
    _comment(w, "2026-12-15 09:00:00", PRODUCER, "Awaiting Quality")
    _enable_move(w, "2026-12-15 09:30:00", "Awaiting Quality", "Confirmed")
    assert _c1(w) == [C1_ONE]
