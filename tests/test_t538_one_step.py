"""TASKS-538 item 7 (ruling 81): the Production Plan workflow keeps one confirmation, Production's. C1 reads the
steps from the workflow's own transitions; a two-step site behaves as before. DB-free, on the t527 fakes."""

import pytest

from test_t527_branch0_audit import (  # noqa: F401  (w is the fixture)
    PLAN, PLANNER, PRODUCER, QUALITY, SO1, WORKFLOW, _audit, _lines, _order, _plan, _state, w,
)
from test_t528_branch0_rulings import _move, _version
from test_t532_step_role_label import STEPS as TWO_STEPS, _transitions
from test_t537_branch0 import _edit_states

# ruling 81: Draft -> Awaiting Production -> Confirmed -> Submitted
ONE_STEP = (
    ("Draft", "Request Confirmation", "Awaiting Production", "Planeacion"),
    ("Awaiting Production", "Confirm Production", "Confirmed", "Manufacturing Manager"),
    ("Confirmed", "Submit", "Submitted", "Planeacion"),
    ("Awaiting Production", "Send Back", "Draft", "Manufacturing Manager"),
    ("Confirmed", "Send Back", "Draft", "Manufacturing Manager"),
)
ONE = f"- C1 {PLAN}: confirmado en el flujo: Producción por Producción"
TWO = f"- C1 {PLAN}: confirmado en el flujo: Producción por Producción; Calidad por Calidad"


def _site(w, steps):
    _order(w, SO1)
    _transitions(w, steps)  # also: PRODUCER holds Manufacturing Manager, QUALITY Quality Engineer


def _run(w):
    return _audit(f"auditar rama 0 {PLAN}")


def _no_quality(out):
    assert "Calidad" not in out and "Quality" not in out, out


# ------------------------------------------------------------- one step ----

def test_one_step_a_confirmed_plan_prints_one_confirmation(w):
    _site(w, ONE_STEP)
    _plan(w, wf="Confirmed")
    _move(w, "2026-12-15 08:50:00", PLANNER, "Draft", "Awaiting Production")
    _version(w, "2026-12-15 09:00:00", PRODUCER, changed=[["workflow_state", "Awaiting Production", "Confirmed"],
                                                          ["amb_production_confirmed_by", "", PRODUCER]])
    out = _run(w)
    assert _lines(out, "C1") == [ONE]
    _no_quality(out)


def test_one_step_a_submitted_plan_prints_one_confirmation(w):
    _site(w, ONE_STEP)
    _plan(w, wf="Submitted", docstatus=1)
    _move(w, "2026-12-15 08:50:00", PLANNER, "Draft", "Awaiting Production")
    _move(w, "2026-12-15 09:00:00", PRODUCER, "Awaiting Production", "Confirmed")
    _move(w, "2026-12-15 10:10:00", PLANNER, "Confirmed", "Submitted")
    out = _run(w)
    assert _lines(out, "C1") == [ONE]
    _no_quality(out)


def test_one_step_waiting_for_production_asks_only_production(w):
    _site(w, ONE_STEP)
    _plan(w, wf="Awaiting Production")
    _move(w, "2026-12-15 08:50:00", PLANNER, "Draft", "Awaiting Production")
    out = _run(w)
    assert _lines(out, "C1") == [f"- C1 {PLAN}: falta la confirmación de Producción"]
    assert _state(out)[1:] == ("confirmar el plan en su flujo (C1, estado Awaiting Production)", "Producción")
    _no_quality(out)


def test_one_step_a_draft_plan_is_sent_to_production_only(w):
    _site(w, ONE_STEP)
    _plan(w, wf="Draft")
    out = _run(w)
    assert _state(out)[1] == "enviar el plan a confirmación de Producción en su flujo (C1)"
    _no_quality(out)


@pytest.mark.parametrize("confirmer", [PRODUCER, ""])
def test_one_step_a_plan_moved_from_awaiting_quality_by_enable_prints_production(w, confirmer):
    """The warehouse's enable moves a plan from Awaiting Quality to Confirmed with no save (no Version row): its
    last recorded move is Awaiting Production -> Awaiting Quality, Production's confirmation when it was made.
    With or without the confirmer field."""
    _site(w, ONE_STEP)
    _plan(w, wf="Confirmed")
    _move(w, "2026-12-15 08:50:00", PLANNER, "Draft", "Awaiting Production")
    _move(w, "2026-12-15 09:00:00", PRODUCER, "Awaiting Production", "Awaiting Quality")
    w.docs[("Production Plan", PLAN)]["amb_production_confirmed_by"] = confirmer
    out = _run(w)
    assert _lines(out, "C1") == [ONE]
    _no_quality(out)


def test_one_step_a_plan_still_in_awaiting_quality_asks_for_enable_not_quality(w):
    _site(w, ONE_STEP)
    _plan(w, wf="Awaiting Quality")
    _move(w, "2026-12-15 08:50:00", PLANNER, "Draft", "Awaiting Production")
    _move(w, "2026-12-15 09:00:00", PRODUCER, "Awaiting Production", "Awaiting Quality")
    out = _run(w)
    assert _lines(out, "C1") == [
        f"- C1 {PLAN}: el plan está en un estado que su flujo ya no tiene (estado Awaiting Quality)"]
    assert _state(out)[1:] == ("volver a activar el flujo de confirmación del plan (enable) (C1)", "Sistemas")
    assert "falta la confirmación de Calidad" not in out and "Calidad por" not in out


def test_one_step_an_old_quality_confirmation_is_not_named(w):
    """A plan confirmed by both steps before ruling 81: only the step the workflow has now is named."""
    _site(w, ONE_STEP)
    _plan(w, wf="Confirmed")
    _move(w, "2026-12-15 08:50:00", PLANNER, "Draft", "Awaiting Production")
    _move(w, "2026-12-15 09:00:00", PRODUCER, "Awaiting Production", "Awaiting Quality")
    _move(w, "2026-12-15 10:00:00", QUALITY, "Awaiting Quality", "Confirmed")
    out = _run(w)
    assert _lines(out, "C1") == [ONE]
    _no_quality(out)


def test_one_step_c2_names_productions_confirmation(w):
    _site(w, ONE_STEP)
    _plan(w, wf="Confirmed")
    _move(w, "2026-12-15 08:50:00", PLANNER, "Draft", "Awaiting Production")
    _move(w, "2026-12-15 09:00:00", PRODUCER, "Awaiting Production", "Confirmed")
    _version(w, "2026-12-15 11:30:00", PLANNER, changed=[["reserve_stock", 0, 1]])
    out = _run(w)
    assert _lines(out, "C2") == [f"- C2 {PLAN}: Reserve Stock cambiado el 2026-12-15 11:30 por Planeación, después de "
                                 f"la confirmación de Producción (2026-12-15 09:00)"]


@pytest.mark.parametrize("who,roles,label", [
    ("todo.t538@example.invalid", None, "Planeación"),
    ("fabrica.t538@example.invalid", ["Manufacturing User"], "Producción"),
    ("vendedor.t538@example.invalid", ["Sales User"], "Ventas (sin el rol de edición)")])
def test_one_step_an_edit_saved_in_confirmed_is_labelled_by_confirmeds_editing_roles(w, who, roles, label):
    from test_t534_branch0_fixes import _every_role

    _site(w, ONE_STEP)
    _edit_states(w, states=("Draft", "Awaiting Production", "Confirmed", "Submitted", "Cancelled"))
    _plan(w, wf="Confirmed")
    _move(w, "2026-12-15 08:50:00", PLANNER, "Draft", "Awaiting Production")
    _move(w, "2026-12-15 09:00:00", PRODUCER, "Awaiting Production", "Confirmed")
    w.user_roles[who] = roles if roles is not None else _every_role()
    _version(w, "2026-12-15 11:30:00", who, changed=[["reserve_stock", 0, 1]])
    assert _lines(_run(w), "C2") == [f"- C2 {PLAN}: Reserve Stock cambiado el 2026-12-15 11:30 por {label}, después "
                                     f"de la confirmación de Producción (2026-12-15 09:00)"]


def test_one_step_an_edit_saved_in_awaiting_production_starts_no_c2(w):
    """One step: Awaiting Production is entered only from Draft (a new round), so an edit saved in it precedes the
    round's confirmation and C2 has nothing to compare it with; C1 asks for Production."""
    _site(w, ONE_STEP)
    _edit_states(w, states=("Draft", "Awaiting Production", "Confirmed", "Submitted", "Cancelled"))
    _plan(w, wf="Awaiting Production")
    _move(w, "2026-12-15 08:50:00", PLANNER, "Draft", "Awaiting Production")
    _move(w, "2026-12-15 09:00:00", PRODUCER, "Awaiting Production", "Confirmed")
    _move(w, "2026-12-15 09:30:00", PRODUCER, "Confirmed", "Draft")
    _move(w, "2026-12-15 09:40:00", PLANNER, "Draft", "Awaiting Production")
    _version(w, "2026-12-15 11:30:00", PLANNER, changed=[["reserve_stock", 0, 1]])
    out = _run(w)
    assert _lines(out, "C2") == [] and _lines(out, "C1") == [f"- C1 {PLAN}: falta la confirmación de Producción"]


def test_the_flow_read_from_the_transitions():
    from raven_ai_agent.api.handlers import branch0_audit as B

    def flow(rows):
        orig = B._all
        B._all = lambda *a, **k: [dict(state=s, next_state=n, allowed=r, idx=i) for i, (s, _a, n, r) in
                                  enumerate(rows, 1)]
        try:
            return B._Flow("wf")
        finally:
            B._all = orig

    one = flow(ONE_STEP)
    assert one.steps == ("Awaiting Production",)
    assert one.forward == {("Awaiting Production", "Confirmed"): "Awaiting Production",
                           ("Awaiting Production", "Awaiting Quality"): "Awaiting Production"}
    assert set(one.carries["Awaiting Production"]) == {"Awaiting Quality", "Confirmed", "Submitted"}
    assert one.roles == {"Awaiting Production": ["Manufacturing Manager"]}
    two = flow(TWO_STEPS)
    assert two.steps == ("Awaiting Production", "Awaiting Quality")
    assert two.forward == B.WF_FORWARD
    assert {k: set(v) for k, v in two.carries.items()} == {k: set(v) for k, v in B.WF_CARRIES.items()}
    none = flow(())
    assert (none.forward, none.carries, none.steps, none.roles) == (
        B.WF_FORWARD, B.WF_CARRIES, tuple(B.WF_AWAITING), {})


# ------------------------------------------------------------- two steps ----

def test_two_step_site_is_as_before(w):
    _site(w, TWO_STEPS)
    _plan(w, wf="Confirmed")
    _move(w, "2026-12-15 08:50:00", PLANNER, "Draft", "Awaiting Production")
    _move(w, "2026-12-15 09:00:00", PRODUCER, "Awaiting Production", "Awaiting Quality")
    _move(w, "2026-12-15 10:00:00", QUALITY, "Awaiting Quality", "Confirmed")
    assert _lines(_run(w), "C1") == [TWO]


def test_two_step_waiting_for_quality_asks_quality(w):
    _site(w, TWO_STEPS)
    _plan(w, wf="Awaiting Quality")
    _move(w, "2026-12-15 08:50:00", PLANNER, "Draft", "Awaiting Production")
    _move(w, "2026-12-15 09:00:00", PRODUCER, "Awaiting Production", "Awaiting Quality")
    out = _run(w)
    assert _lines(out, "C1") == [f"- C1 {PLAN}: falta la confirmación de Calidad"]
    assert _state(out)[2] == "Calidad"


def test_two_step_a_draft_plan_is_sent_to_both(w):
    _site(w, TWO_STEPS)
    _plan(w, wf="Draft")
    assert _state(_run(w))[1] == "enviar el plan a confirmación de Producción y Calidad en su flujo (C1)"


def test_two_step_a_production_only_record_at_confirmed_names_production_only(w):
    """Two steps: a plan in Confirmed with only Production's move names Production only (as before)."""
    _site(w, TWO_STEPS)
    _plan(w, wf="Confirmed")
    _move(w, "2026-12-15 08:50:00", PLANNER, "Draft", "Awaiting Production")
    _move(w, "2026-12-15 09:00:00", PRODUCER, "Awaiting Production", "Awaiting Quality")
    assert _lines(_run(w), "C1") == [ONE]
