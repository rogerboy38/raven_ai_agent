"""TASKS-532: C1 names each confirmation by the role the user took THAT step
in: the allowed role of the workflow's own transition for the step (read on
the table, no framework cache), when the user holds it; else the user's
first-match role label (as before). DB-free, on the t527 fakes."""

from test_t527_branch0_audit import PLAN, PLANNER, PRODUCER, QUALITY, WORKFLOW, _audit, _lines, w  # noqa: F401
from test_t528_branch0_rulings import CONFIRMED_BOTH, _confirmed, _order, _plan, _move, SO1

# the warehouse app's transitions (rnd_warehouse_management pp_workflow.TRANSITIONS at f55556c), in their order
STEPS = (
    ("Draft", "Request Confirmation", "Awaiting Production", "Planeacion"),
    ("Awaiting Production", "Confirm Production", "Awaiting Quality", "Manufacturing Manager"),
    ("Awaiting Quality", "Confirm Quality", "Confirmed", "Quality Engineer"),
    ("Confirmed", "Submit", "Submitted", "Planeacion"),
    ("Awaiting Production", "Send Back", "Draft", "Manufacturing Manager"),
    ("Awaiting Production", "Send Back", "Draft", "Quality Engineer"),
    ("Awaiting Quality", "Send Back", "Draft", "Manufacturing Manager"),
    ("Awaiting Quality", "Send Back", "Draft", "Quality Engineer"),
)


def _transitions(w, steps=STEPS, parent=WORKFLOW):
    """The workflow's transitions, and the two confirmers holding their step's role (tests override one)."""
    w.user_roles[PRODUCER] = ["Manufacturing Manager"]
    w.user_roles[QUALITY] = ["Quality Engineer"]
    w.tables["Workflow Transition"] = [
        {"parent": parent, "parenttype": "Workflow", "parentfield": "transitions", "idx": i,
         "state": s, "action": a, "next_state": n, "allowed": r}
        for i, (s, a, n, r) in enumerate(steps, 1)]


def _c1(w):
    return _lines(_audit(f"auditar rama 0 {PLAN}"), "C1")


def _both(quality, production="Producción"):
    return f"- C1 {PLAN}: confirmado en el flujo: Producción por {production}; Calidad por {quality}"


# --------------------------------------------------------- the step's role ----

def test_quality_engineer_who_also_holds_manufacturing_user_confirms_as_calidad(w):
    _confirmed(w)
    _transitions(w)
    w.user_roles[QUALITY] = ["Manufacturing User", "Quality Engineer"]
    assert _c1(w) == [CONFIRMED_BOTH]  # first-match would say "Calidad por Producción"


def test_manufacturing_manager_who_also_holds_quality_engineer_confirms_as_produccion(w):
    _confirmed(w)
    _transitions(w)
    w.user_roles[PRODUCER] = ["Quality Engineer", "Manufacturing Manager"]
    w.user_roles[QUALITY] = ["Quality Engineer"]
    assert _c1(w) == [CONFIRMED_BOTH]


def test_manufacturing_manager_who_also_plans_confirms_as_produccion(w):
    """First-match puts Planeación before Producción: the step's role decides."""
    _confirmed(w)
    _transitions(w)
    w.user_roles[PRODUCER] = ["Planeacion", "Quality Engineer", "Manufacturing Manager"]
    w.user_roles[QUALITY] = ["Quality Engineer"]
    assert _c1(w) == [CONFIRMED_BOTH]  # first-match would say "Producción por Planeación"


def test_the_confirmer_field_fallback_uses_the_production_step_role(w):
    """No Version names the Production confirmer: the warehouse field does, labelled by the step's role."""
    _order(w, SO1)
    _plan(w, wf="Confirmed")
    w.docs[("Production Plan", PLAN)]["amb_production_confirmed_by"] = PRODUCER
    _move(w, "2026-12-15 10:00:00", QUALITY, "Awaiting Quality", "Confirmed")
    _transitions(w)
    w.user_roles[PRODUCER] = ["Planeacion", "Manufacturing Manager"]
    w.user_roles[QUALITY] = ["Manufacturing User", "Quality Engineer"]
    assert _c1(w) == [CONFIRMED_BOTH]


# ------------------------------------------------------------- fallback ----

def test_a_user_without_the_step_role_keeps_the_first_match_label(w):
    _confirmed(w)
    _transitions(w)
    w.user_roles[QUALITY] = ["Manufacturing User", "Quality Manager"]  # not the step's Quality Engineer
    assert _c1(w) == [_both("Producción (sin el rol del paso)")]  # TASKS-534 ruling 76: the line says so


def test_no_transitions_read_keeps_the_first_match_label(w):
    _confirmed(w)
    w.tables["Workflow Transition"] = []
    w.user_roles[QUALITY] = ["Manufacturing User", "Quality Engineer"]
    assert _c1(w) == [_both("Producción")]


def test_transitions_of_another_workflow_are_not_read(w):
    _confirmed(w)
    _transitions(w, parent="Otro Flujo Inventado")
    w.user_roles[QUALITY] = ["Manufacturing User", "Quality Engineer"]
    assert _c1(w) == [_both("Producción")]


def test_a_step_role_with_no_label_keeps_the_first_match_label(w):
    steps = tuple((s, a, n, "Aprobador Inventado" if a == "Confirm Quality" else r) for s, a, n, r in STEPS)
    _confirmed(w)
    _transitions(w, steps)
    w.user_roles[QUALITY] = ["Manufacturing User", "Aprobador Inventado"]
    assert _c1(w) == [_both("Producción")]


def test_send_back_rows_do_not_name_the_step(w):
    """Only the forward transition's role counts, not a Send Back from the same state. TASKS-538: rewritten, the
    flow now comes from the transitions, so removing Confirm Quality removes the Quality step itself; here the
    Quality confirmer holds only a Send Back role of Awaiting Quality (Manufacturing Manager)."""
    _confirmed(w)
    _transitions(w)
    w.user_roles[QUALITY] = ["Manufacturing Manager"]
    assert _c1(w) == [_both("Producción (sin el rol del paso)")]


# ------------------------------------------------------------ the read ----

def test_transitions_are_read_on_the_table_with_no_cache_write(w):
    _confirmed(w)
    _transitions(w)
    w.user_roles[QUALITY] = ["Manufacturing User", "Quality Engineer"]
    assert _c1(w) == [CONFIRMED_BOTH]
    assert w.writes == [] and not any(k.startswith("workflow") for k in w.cache.data)
    reads = [f for dt, f in w.get_all_calls if dt == "Workflow Transition"]
    assert reads == [{"parent": WORKFLOW, "parenttype": "Workflow"}]  # TASKS-538: the workflow's transitions, once
    assert PLANNER not in str(reads)
