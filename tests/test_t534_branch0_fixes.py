"""TASKS-534 (agent half): C2 on Submit, ruling 76 (C1's label says when the
confirmer lacked the step's role), ruling 77 (W4 follows the plant record's
id), P5 on a consolidated plan. DB-free, on the t527 fakes."""

import ast
import importlib.util
import json
import re
from types import SimpleNamespace

import pytest

from test_t527_branch0_audit import (  # noqa: F401  (w is the fixture)
    GEL, MX, PLAN, PLANNER, PRODUCER, PT, QUALITY, RM, WO_GEL, _audit, _clean_plan, _group, _ids, _lines, _state,
    _wo_set, w,
)
from test_t528_branch0_rulings import CONFIRMED_BOTH, SO1, _confirmed, _move, _order, _plan, _version
from test_t532_step_role_label import _both, _c1, _transitions

NO_PLANT_ID = "el registro de planta no tiene id de planta / the plant record has no plant id"
UNREAD = "no legible para ti / not readable by you"


# ================================================================ 1 · C2 on Submit ====

def _submit(w, when="2026-12-15 10:10:00", extra=None):
    """The ONE Version Frappe writes for the workflow's Submit: the state and docstatus, plus ERPNext's own
    on_submit write (add_reference_to_raw_materials: mr_items.sub_assembly_item_reference), which Frappe's
    save_version sees because it runs after on_submit (document.py run_post_save_methods)."""
    data = {"changed": [["workflow_state", "Confirmed", "Submitted"], ["docstatus", 0, 1]] + (extra or []),
            "row_changed": [["mr_items", 1, "row-mr-9999", [["sub_assembly_item_reference", "", f"{PLAN}-sub-1"]]]]}
    _version(w, when, PLANNER, **data)
    w.docs[("Production Plan", PLAN)].update(workflow_state="Submitted", docstatus=1)


def test_c2_the_submit_with_erpnexts_own_write_is_not_a_change(w):
    _confirmed(w)
    _submit(w)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C2") == [] and "C2" not in _ids(out)


def test_c2_a_submit_without_the_state_field_counts_by_docstatus(w):
    """A Submit not made through the workflow (docstatus 0 -> 1 alone) is skipped as well."""
    _confirmed(w)
    _version(w, "2026-12-15 10:10:00", PLANNER, changed=[["docstatus", 0, 1]],
             row_changed=[["mr_items", 1, "row-mr-9999", [["sub_assembly_item_reference", "", f"{PLAN}-sub-1"]]]])
    w.docs[("Production Plan", PLAN)].update(docstatus=1)
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "C2") == []


def test_c2_an_edit_before_the_submit_is_still_reported(w):
    _confirmed(w)
    _version(w, "2026-12-15 10:05:00", PLANNER,
             row_changed=[["sub_assembly_items", 1, "row-9999", [["qty", 200, 9999]]]])
    _submit(w)
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "C2") == [
        f"- C2 {PLAN}: Sub Assembly Items cambiado el 2026-12-15 10:05 por Planeación, después de la confirmación "
        f"de Producción (2026-12-15 09:00)"]


def test_c2_a_change_after_the_submit_is_still_reported(w):
    """Only the Submit's own row is skipped, not everything after it (an Update After Submit of an
    allow_on_submit field of a watched table, e.g. Raw Materials' requested_qty, is a change)."""
    _confirmed(w)
    _submit(w)
    _version(w, "2026-12-15 12:00:00", PLANNER,
             row_changed=[["mr_items", 1, "row-mr-9999", [["requested_qty", 0, 9999]]]])
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "C2") == [
        f"- C2 {PLAN}: Raw Materials cambiado el 2026-12-15 12:00 por Planeación, después de la confirmación "
        f"de Producción (2026-12-15 09:00)"]


@pytest.mark.parametrize("changed", [[["workflow_state", "Draft", "Awaiting Production"]],
                                     [["docstatus", 1, 2]], [["docstatus", 0, 0]]])
def test_c2_other_moves_are_not_a_submit(w, changed):
    from raven_ai_agent.api.handlers.branch0_audit import _is_submit

    assert not _is_submit({"changed": changed}, "workflow_state")
    assert _is_submit({"changed": [["estado", "Confirmed", "Submitted"]]}, "estado")
    assert not _is_submit({"changed": [["estado", "Confirmed", "Submitted"]]}, "workflow_state")


# ================================================================ 2 · ruling 76 ====

def _every_role():
    from raven_ai_agent.api.handlers.branch0_audit import ROLE_LABELS

    roles = sorted({r for _label, names in ROLE_LABELS for r in names})
    return roles + ["System Manager", "Administrator", "All", "Guest"]


@pytest.mark.parametrize("who", ["Administrator", "todo.t534@example.invalid"])
def test_administrator_and_a_user_with_every_role_print_as_the_steps_role(w, who):
    """Frappe's get_roles("Administrator") is every role; first-match would print "Ventas"."""
    _order(w, SO1)
    _plan(w, wf="Confirmed")
    _move(w, "2026-12-15 08:50:00", PLANNER, "Draft", "Awaiting Production")
    _move(w, "2026-12-15 09:00:00", who, "Awaiting Production", "Awaiting Quality")
    _move(w, "2026-12-15 10:00:00", who, "Awaiting Quality", "Confirmed")
    _transitions(w)
    w.user_roles[who] = _every_role()
    assert _c1(w) == [CONFIRMED_BOTH]


def test_a_production_confirmer_without_the_steps_role_is_marked(w):
    _confirmed(w)
    _transitions(w)
    w.user_roles[PRODUCER] = ["Manufacturing User"]  # the step names Manufacturing Manager
    assert _c1(w) == [f"- C1 {PLAN}: confirmado en el flujo: Producción por Producción (sin el rol del paso); "
                      f"Calidad por Calidad"]


def test_a_quality_confirmer_without_the_steps_role_is_marked(w):
    _confirmed(w)
    _transitions(w)
    w.user_roles[QUALITY] = ["Quality Manager"]  # the step names Quality Engineer (ruling 75)
    assert _c1(w) == [_both("Calidad (sin el rol del paso)")]


def test_the_confirmer_field_fallback_is_marked_too(w):
    _order(w, SO1)
    _plan(w, wf="Confirmed")
    w.docs[("Production Plan", PLAN)]["amb_production_confirmed_by"] = PRODUCER
    _move(w, "2026-12-15 10:00:00", QUALITY, "Awaiting Quality", "Confirmed")
    _transitions(w)
    w.user_roles[PRODUCER] = ["Planeacion"]
    assert _c1(w) == [_both("Calidad", production="Planeación (sin el rol del paso)")]


def test_no_mark_when_no_step_role_was_read(w):
    """No transition read: nothing to say about the step's role (the label stays as before)."""
    _confirmed(w)
    w.tables["Workflow Transition"] = []
    w.user_roles[QUALITY] = ["Quality Manager"]
    assert _c1(w) == [CONFIRMED_BOTH] and "sin el rol" not in _audit(f"auditar rama 0 {PLAN}")


# ================================================================ 3 · ruling 77 ====

def _plant_id(w, value, plant="3 (Juice)"):
    w.docs[("Production Plant AMB", plant)]["production_plant_id"] = value


@pytest.mark.parametrize("value", ["3", "3 (Juice)", "12", "0"])
def test_w4_a_plant_record_with_a_digit_id_passes(w, value):
    _clean_plan(w)
    _plant_id(w, value)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "W4") == [] and _state(out)[0] == "R0.9"


@pytest.mark.parametrize("value", ["", None, "Juice", " 3", "  "])
def test_w4_a_plant_record_without_a_digit_id_is_the_no_plant_problem(w, value):
    _clean_plan(w)
    _plant_id(w, value)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "W4") == [f"- W4 {WO_GEL}: Production Plant AMB 3 (Juice): {NO_PLANT_ID}"]
    assert _lines(out, "W4")[0] in _group(out, "D (") and "(W4)" in _state(out)[1]


def test_w4_no_plant_id_with_an_item_without_plant_code_is_s(w):
    _clean_plan(w)
    _plant_id(w, "")
    w.docs[("Item", GEL)]["custom_plant_code1"] = None
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "W4") == [f"- W4 {WO_GEL}: Production Plant AMB 3 (Juice): {NO_PLANT_ID}"]
    assert _lines(out, "W4")[0] in _group(out, "S (")


def test_w4_the_orders_own_plant_code_does_not_rescue_an_empty_plant_id(w):
    """Ruling 77: W4 follows the plant record; the minter would fall through to the order's Plant Code, the
    owner ruled the empty id a problem anyway."""
    _clean_plan(w)
    _plant_id(w, "")
    _wo_set(w, WO_GEL, custom_plant_code="3")
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "W4") == [
        f"- W4 {WO_GEL}: Production Plant AMB 3 (Juice): {NO_PLANT_ID}"]


@pytest.mark.parametrize("how", ["no right", "no doctype right, missing"])
def test_w4_an_unreadable_plant_record_is_not_readable_for_you(w, how):
    """TASKS-537: a missing record is "no existe" only for an asker who may read the DocType (test_t537)."""
    _clean_plan(w)
    if how == "no right":
        w.rights.discard(("Production Plant AMB", "read", "3 (Juice)"))
    else:
        w.doctype_rights.discard(("Production Plant AMB", "read"))
        _wo_set(w, WO_GEL, production_plant_amb="9 (Inventada)")
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "W4") == [f"- W4 {WO_GEL}: Production Plant AMB: {UNREAD}"]
    assert NO_PLANT_ID not in out
    assert _state(out)[:2] == ("R0.7", "W4 no legible para ti: pedir la auditoría a quien pueda leer Production Plant AMB")


def test_w4_the_lots_own_plant_stays_out(w):
    """No lot exists at plan stage: a Batch AMB naming a plant does not change W4, and none is read."""
    _clean_plan(w)
    _plant_id(w, "")
    w.put("Batch AMB", "LOTE-9999", work_order_ref=WO_GEL, production_plant="3 (Juice)",
          production_plant_name="3 (Juice)", current_plant2="3 (Juice)", custom_plant_code="3")
    w.loaded.clear()
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "W4") == [f"- W4 {WO_GEL}: Production Plant AMB 3 (Juice): {NO_PLANT_ID}"]
    assert not any(dt == "Batch AMB" for dt, _n in w.loaded)


def _minter():
    """The lot minter's own code (amb_w_spc batch_amb on the suite's path, 23fc8135, whose
    get_plant_code_for_batch is the same text as c479aadf's): the method, and the mint's digit rule."""
    spec = importlib.util.find_spec("amb_w_spc")
    path = spec.submodule_search_locations[0] + "/sfc_manufacturing/doctype/batch_amb/batch_amb.py"
    src = open(path, encoding="utf-8").read()
    fn = next(n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.FunctionDef)
              and n.name == "get_plant_code_for_batch")
    method = ast.get_source_segment(src, fn)
    rule = 'plant_code = str(plant_code)\n_pm = re.match(r"\\d+", str(plant_code))\nplant_code = _pm.group() if _pm else "1"'
    assert '_pm = re.match(r"\\d+", str(plant_code))' in src and 'plant_code = _pm.group() if _pm else "1"' in src
    return method, rule


def _mint(plant_id, own=None):
    """What the minter makes for a lot of a Work Order whose Production Plant AMB has ``plant_id`` (the lot's
    own plant fields empty), through its own code with a stand-in frappe."""
    import textwrap

    method, rule = _minter()
    plant = SimpleNamespace(production_plant_id=plant_id)
    wo = SimpleNamespace(production_plant_amb="3 (Juice)", custom_plant_code=own)
    fake = SimpleNamespace(get_doc=lambda dt, name: {"Work Order": wo, "Production Plant AMB": plant}[dt],
                           log_error=lambda *a, **k: None)
    ns = {"frappe": fake}
    exec(textwrap.dedent(method), ns)
    lot = SimpleNamespace(sample_request_ref=None, work_order_ref="WO-9999", current_plant2=None,
                          custom_plant_code=None)
    out = {"plant_code": ns["get_plant_code_for_batch"](lot), "re": re}
    exec(rule, out)
    return out["plant_code"]


@pytest.mark.parametrize("value", ["3", "3 (Juice)", "12", "0", "", None, "Juice", " 3", "  ", 3, 0])
def test_w4_the_plant_record_rule_mirrors_the_minter(value):
    """Every branch copied: the id is used only when truthy, as str(); then leading digits, else Mix's "1"."""
    from raven_ai_agent.api.handlers.branch0_audit import _plant_digit

    minted = _mint(value)
    usable = bool(value) and re.match(r"\d+", str(value))
    assert _plant_digit(value) == (minted if usable else None), value
    if not usable:
        assert minted == "1", value  # what the minter would fall to: Mix's "1"


def test_w4_the_minter_falls_through_to_the_orders_plant_code_on_an_empty_id():
    """The one branch W4 does NOT copy (ruling 77): an empty id makes the minter use the order's Plant Code."""
    from raven_ai_agent.api.handlers.branch0_audit import _plant_digit

    assert _mint("", own="3") == "3" and _plant_digit("") is None
    assert _mint("Juice", own="3") == "1"  # a digitless id is returned as is, then the mint makes it "1"


# ================================================================ 4 · P5 consolidated ====

def _consolidated(w, combine=1, gel_qty=250, gel_required=200):
    """PT uses MX (0.5 per unit) and GEL (0.25) directly; MX uses GEL (2 per unit). For 200 PT ERPNext's
    get_sub_assembly_items makes MX 100, GEL 200 (through MX, first) and GEL 50 (direct); with Consolidate Sub
    Assembly Items combine_subassembly_items keeps one GEL row: Qty to Order 250, Required Qty 200 (the first)."""
    _clean_plan(w)
    w.docs[("BOM", "BOM-PT-ALOE-200X-001")].update(quantity=1, items=[
        SimpleNamespace(item_code=MX, bom_no="BOM-MX-ALOE-001", stock_qty=0.5, is_phantom_item=0),
        SimpleNamespace(item_code=GEL, bom_no="BOM-GEL-ALOE-001", stock_qty=0.25, is_phantom_item=0),
        SimpleNamespace(item_code=RM, bom_no="", stock_qty=1, is_phantom_item=0)])
    w.docs[("BOM", "BOM-MX-ALOE-001")].update(quantity=1, items=[
        SimpleNamespace(item_code=GEL, bom_no="BOM-GEL-ALOE-001", stock_qty=2, is_phantom_item=0),
        SimpleNamespace(item_code=RM, bom_no="", stock_qty=1, is_phantom_item=0)])
    w.docs[("BOM", "BOM-GEL-ALOE-001")].update(quantity=1)
    plan = w.docs[("Production Plan", PLAN)]
    plan["combine_sub_items"] = combine
    mx, gel = plan["sub_assembly_items"]
    mx.qty = mx.required_qty = 100
    gel.qty, gel.required_qty = gel_qty, gel_required
    for wo, qty in (("MFG-WO-2026-00102", 100), (WO_GEL, gel_qty)):
        _wo_set(w, wo, qty=qty)


def test_p5_a_consolidated_row_that_is_the_sum_of_its_parents_passes(w):
    _consolidated(w)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "P5") == [] and _state(out)[0] == "R0.9"


def test_p5_the_same_row_without_consolidation_fails(w):
    _consolidated(w, combine=0)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "P5") == [f"- P5 {PLAN}: sub-ensamble {GEL} (renglón 2): a ordenar 250, requerido 200"]
    assert _state(out)[:2] == ("R0.3", "corregir los renglones de sub-ensamble (P5)")


@pytest.mark.parametrize("qty", [260, 240])
def test_p5_a_consolidated_row_that_is_not_the_sum_fails(w, qty):
    _consolidated(w, gel_qty=qty)
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "P5") == [
        f"- P5 {PLAN}: sub-ensamble {GEL} (renglón 2): a ordenar {qty}, requerido 200"]


def test_p5_a_phantom_parent_line_is_not_counted(w):
    _consolidated(w)
    w.docs[("BOM", "BOM-PT-ALOE-200X-001")]["items"][1].is_phantom_item = 1
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "P5") == [
        f"- P5 {PLAN}: sub-ensamble {GEL} (renglón 2): a ordenar 250, requerido 200"]


def test_p5_another_bom_of_the_same_item_is_not_counted(w):
    _consolidated(w)
    w.put("BOM", "BOM-GEL-ALOE-002", item=GEL, is_active=1, docstatus=1, quantity=1, items=[])
    w.docs[("BOM", "BOM-PT-ALOE-200X-001")]["items"][1].bom_no = "BOM-GEL-ALOE-002"
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "P5") == [
        f"- P5 {PLAN}: sub-ensamble {GEL} (renglón 2): a ordenar 250, requerido 200"]


def test_p5_a_bom_quantity_other_than_one_divides(w):
    _consolidated(w)
    w.docs[("BOM", "BOM-MX-ALOE-001")].update(quantity=4, items=[
        SimpleNamespace(item_code=GEL, bom_no="BOM-GEL-ALOE-001", stock_qty=8, is_phantom_item=0)])
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "P5") == []


def test_p5_an_unreadable_parent_bom_is_not_readable_for_you(w):
    _consolidated(w)
    w.rights.discard(("BOM", "read", "BOM-MX-ALOE-001"))
    out = _audit(f"auditar rama 0 {PLAN}")
    assert f"- P5 {PLAN}: BOM: {UNREAD}" in _lines(out, "P5")
    assert "a ordenar" not in "\n".join(_lines(out, "P5"))


# ---- TASKS-534 fix (second read SF1): the need computed top down, as ERPNext's get_sub_assembly_items ----

def _tree(w, boms, planned, subs, pending=None, combine=1):
    """A plan of one Assembly Items row of PT (``planned``) on BOM "BPT" and the Sub Assembly rows ``subs``
    [(item, bom, qty, required)], over ``boms`` {bom: (quantity, [(item, child bom, stock_qty, phantom)])}."""
    _clean_plan(w)
    for name, (quantity, lines) in boms.items():
        w.put("BOM", name, item=name[1:], is_active=1, is_default=1, docstatus=1, quantity=quantity,
              items=[SimpleNamespace(item_code=c, bom_no=b, stock_qty=q, is_phantom_item=ph) for c, b, q, ph in lines])
    plan = w.docs[("Production Plan", PLAN)]
    plan["combine_sub_items"] = combine
    po = plan["po_items"][0]
    po.bom_no, po.planned_qty = "BPT", planned
    po.pending_qty = planned if pending is None else pending
    plan["sub_assembly_items"] = [
        SimpleNamespace(name=f"{PLAN}-sub-{i}", idx=i, production_item=c, bom_no=b, qty=q, required_qty=r,
                        type_of_manufacturing="In House", fg_warehouse="Mix Terminado - AMB")
        for i, (c, b, q, r) in enumerate(subs, 1)]


def _p5(w):
    return _lines(_audit(f"auditar rama 0 {PLAN}"), "P5")


# PT -> A (2) -> B (3) -> C (4)... the second read's 3-level tree: C and B also under PT, C under A, B's BOM qty 2
THREE = {"BPT": (1, [("A", "BA", 2, 0), ("C", "BC", 1, 0), ("B", "BB", 0.5, 0), ("RM", "", 1, 0)]),
         "BA": (1, [("B", "BB", 3, 0), ("C", "BC", 5, 0)]),
         "BB": (2, [("C", "BC", 8, 0)]),
         "BC": (1, [("RM", "", 1, 0)])}


def test_p5_the_three_level_tree_passes(w):
    """ERPNext 16.17.0's real functions on this tree (second read, rd/exp/p5_erpnext.py) give A 14, B 45.5
    (required 42), C 259 (required 168) for a plan of 7."""
    _tree(w, THREE, 7, [("A", "BA", 14, 14), ("B", "BB", 45.5, 42), ("C", "BC", 259, 168)])
    assert _p5(w) == []


def test_p5_the_three_level_tree_with_a_wrong_row_fails(w):
    _tree(w, THREE, 7, [("A", "BA", 14, 14), ("B", "BB", 45.5, 42), ("C", "BC", 258, 168)])
    assert _p5(w) == [f"- P5 {PLAN}: sub-ensamble C (renglón 3): a ordenar 258, requerido 168"]


PHANTOM = {"BPT": (1, [("P", "BP", 1, 1), ("C", "BC", 1, 0)]),
           "BP": (1, [("C", "BC", 2, 0)]),
           "BC": (1, [("RM", "", 1, 0)])}


def test_p5_a_need_through_a_phantom_is_counted(w):
    """(a) ERPNext makes no row for the phantom P but walks its BOM: C = 10 x 2 (through P) + 10 x 1 = 30."""
    _tree(w, PHANTOM, 10, [("C", "BC", 30, 20)])
    assert _p5(w) == []


def test_p5_an_unreadable_phantom_bom_is_not_readable_for_you(w):
    _tree(w, PHANTOM, 10, [("C", "BC", 30, 20)])
    w.rights.discard(("BOM", "read", "BP"))
    assert _p5(w) == [f"- P5 {PLAN}: BOM: {UNREAD}"]


ROUNDING = {"BPT": (3, [("B", "BB", 1, 0), ("C", "BC", 1, 0)]),
            "BB": (1, [("C", "BC", 1000, 0)]),
            "BC": (1, [("RM", "", 1, 0)])}


def test_p5_the_need_below_a_rounded_row_is_unrounded(w):
    """(b) B = 7/3 = 2.333 (rounded); ERPNext walks on 2.33333..., so C = 2333.333 + 2.333 = 2335.666, not
    2.333 x 1000 + 2.333 = 2335.333."""
    _tree(w, ROUNDING, 7, [("B", "BB", 2.333, 2.333), ("C", "BC", 2335.666, 2333.333)])
    assert _p5(w) == []


def test_p5_the_tolerance_is_half_a_unit_per_occurrence(w):
    _tree(w, ROUNDING, 7, [("B", "BB", 2.333, 2.333), ("C", "BC", 2335.668, 2333.333)])
    assert _p5(w) == [f"- P5 {PLAN}: sub-ensamble C (renglón 2): a ordenar 2335.67, requerido 2333.33"]


def test_p5_starts_from_planned_qty_not_pending_qty(w):
    """ERPNext production_plan.py:1078 passes row.planned_qty."""
    _tree(w, PHANTOM, 10, [("C", "BC", 30, 20)], pending=4)
    assert _p5(w) == []


def test_p5_a_track_semi_finished_goods_bom_makes_no_need(w):
    """production_plan.py:1061: such an Assembly BOM makes no sub-assembly rows."""
    _tree(w, PHANTOM, 10, [("C", "BC", 30, 20)])
    w.docs[("BOM", "BPT")]["track_semi_finished_goods"] = 1
    assert _p5(w) == [f"- P5 {PLAN}: sub-ensamble C (renglón 1): a ordenar 30, requerido 20"]


def test_p5_skip_available_sub_assembly_items_still_fails_named_not_fixed(w):
    """Pre-existing (second read P7): Consider Projected Qty lowers Qty to Order by the stock (and P3 flags the
    switch); the sum does not read stock, so such a row fails. Named, not fixed."""
    _tree(w, PHANTOM, 10, [("C", "BC", 25, 20)])
    w.docs[("Production Plan", PLAN)]["skip_available_sub_assembly_item"] = 1
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "P5") == [f"- P5 {PLAN}: sub-ensamble C (renglón 1): a ordenar 25, requerido 20"]
    assert _lines(out, "P3")
