"""TASKS-537 (agent half): C2's editor label and the W6 drift map by the workflow's editing roles (item 1), W4
and a missing plant record (item 3), Project and Company watched (item 4, ruling 79), P6 on a phantom BOM (item 5).
DB-free, on the t527 fakes."""

import json
from types import SimpleNamespace

import pytest

from test_t527_branch0_audit import (  # noqa: F401  (w is the fixture)
    PLAN, PLANNER, WO_GEL, WO_MX, WORKFLOW, _audit, _clean_plan, _group, _lines, _wo_set, w,
)
from test_t528_branch0_rulings import _confirmed, _version
from test_t534_branch0_fixes import _every_role, _submit

ADMIN = "Administrator"
EVERYONE = "todo.t537@example.invalid"
SELLER = "vendedor.t537@example.invalid"
NO_EDIT = "(sin el rol de edición)"
STATES = ("Draft", "Awaiting Production", "Awaiting Quality", "Confirmed", "Submitted", "Cancelled")


def _edit_states(w, editors=("Planeacion", "Manufacturing User"), parent=WORKFLOW, states=STATES, only=None):
    """The workflow's Workflow Document State rows: rnd pp_workflow.spec_states (EDITORS on every state), or
    ``only`` {state: roles}. ``idx`` zero-padded: the fake orders by the text, the database by the number."""
    rows = [] if parent == WORKFLOW else list(w.tables.get("Workflow Document State", []))
    if parent == WORKFLOW:
        w.tables["Workflow Document State"] = rows
    i = 0
    for st in states:
        for role in (only or {}).get(st, editors):
            i += 1
            rows.append({"parent": parent, "parenttype": "Workflow", "parentfield": "states", "idx": f"{i:03d}", "state": st,
                         "allow_edit": role})
    w.tables["Workflow Document State"] = rows


def _c2(w):
    return _lines(_audit(f"auditar rama 0 {PLAN}"), "C2")


def _edit(w, owner, when="2026-12-15 11:30:00", **data):
    _version(w, when, owner, **(data or {"changed": [["reserve_stock", 0, 1]]}))


def _line(what, who, when="2026-12-15 11:30"):
    return (f"- C2 {PLAN}: {what} cambiado el {when} por {who}, después de la confirmación de Producción "
            f"(2026-12-15 09:00)")


# ===================================================== 1 · the C2 editor ====

@pytest.mark.parametrize("who", [ADMIN, EVERYONE])
def test_c2_administrator_and_an_all_roles_editor_print_as_an_editing_role(w, who):
    _confirmed(w)
    _edit_states(w)
    w.user_roles[who] = _every_role()
    _edit(w, who)
    assert _c2(w) == [_line("Reserve Stock", "Planeación")]  # first-match would print "Ventas"


@pytest.mark.parametrize("who", [ADMIN, EVERYONE])
def test_c2_an_update_after_submit_by_an_all_roles_user_is_not_ventas(w, who):
    """VM3's case: an Update After Submit (Raw Materials requested_qty, allow_on_submit) after the Submit."""
    _confirmed(w)
    _edit_states(w)
    _submit(w)
    w.user_roles[who] = _every_role()
    _edit(w, who, "2026-12-15 12:00:00", row_changed=[["mr_items", 1, "row-mr-9999", [["requested_qty", 0, 9999]]]])
    assert _c2(w) == [_line("Raw Materials", "Planeación", "2026-12-15 12:00")]


def test_c2_an_editor_without_an_editing_role_is_marked(w):
    _confirmed(w)
    _edit_states(w)
    w.user_roles[SELLER] = ["Sales User"]
    _edit(w, SELLER)
    assert _c2(w) == [_line("Reserve Stock", f"Ventas {NO_EDIT}")]


def test_c2_an_editor_with_the_editing_role_is_named_by_it(w):
    _confirmed(w)
    _edit_states(w)
    w.user_roles[SELLER] = ["Sales User", "Manufacturing User"]
    _edit(w, SELLER)
    assert _c2(w) == [_line("Reserve Stock", "Producción")]


def test_c2_no_editing_roles_read_keeps_the_label_without_a_mark(w):
    _confirmed(w)
    w.tables["Workflow Document State"] = []
    w.user_roles[SELLER] = ["Sales User"]
    _edit(w, SELLER)
    assert _c2(w) == [_line("Reserve Stock", "Ventas")]


def test_c2_the_state_is_the_one_the_edit_was_saved_in():
    """The warehouse reset saves the edit and Confirmed -> Draft in one row: its state is Confirmed."""
    from raven_ai_agent.api.handlers.branch0_audit import _states_at

    datas = [{"changed": [["workflow_state", "Awaiting Quality", "Confirmed"]]},
             {"changed": [["reserve_stock", 0, 1], ["workflow_state", "Confirmed", "Draft"]]},
             {"changed": [["reserve_stock", 1, 0]]}]
    assert _states_at(datas, "workflow_state", "Draft") == ["Awaiting Quality", "Confirmed", "Draft"]
    assert _states_at([{"changed": [["reserve_stock", 0, 1]]}], "workflow_state", "Confirmed") == ["Confirmed"]
    before = [{"changed": [["fg_warehouse", "a", "b"]]}, {"changed": [["workflow_state", "Draft", "Scheduled"]]}]
    assert _states_at(before, "workflow_state", "Scheduled") == ["Draft", "Draft"]


def test_c2_an_edit_in_a_state_is_labelled_by_that_states_roles(w):
    _confirmed(w)  # the plan is Confirmed (moved at 10:00)
    _edit_states(w, only={"Confirmed": ["Manufacturing User"], "Awaiting Quality": ["Planeacion"]})
    w.user_roles[SELLER] = ["Planeacion", "Manufacturing User"]
    _edit(w, SELLER)
    assert _c2(w) == [_line("Reserve Stock", "Producción")]  # Confirmed's role, not Awaiting Quality's


def test_c2_editing_roles_are_read_on_the_table_with_no_cache_write(w):
    _confirmed(w)
    _edit_states(w)
    _edit(w, PLANNER)
    _c2(w)
    assert w.writes == [] and not any(k.startswith("workflow") for k in w.cache.data)
    reads = [f for dt, f in w.get_all_calls if dt == "Workflow Document State"]
    assert {"parent": WORKFLOW, "parenttype": "Workflow", "state": "Confirmed"} in reads


def _wo_workflow(w):
    w.tables["Workflow"].append({"name": "Work Order Scheduling", "document_type": "Work Order", "is_active": 1,
                                 "workflow_state_field": "workflow_state", "creation": "2026-12-01 08:00:00"})
    _edit_states(w, parent="Work Order Scheduling", only={
        "Draft": ["Manufacturing User", "Planeacion", "Manufacturing Manager"],
        "Scheduled": ["Planeacion", "Manufacturing Manager"], "Cancelled": ["Planeacion"]},
        states=("Draft", "Scheduled", "Cancelled"))


@pytest.mark.parametrize("who", [ADMIN, EVERYONE])
def test_w6_drift_map_names_an_all_roles_editor_by_the_work_order_editing_role(w, who):
    _clean_plan(w)
    _wo_workflow(w)
    w.user_roles[who] = _every_role()
    _wo_set(w, WO_MX, fg_warehouse="Producto Terminado - AMB")
    w.row("Version", ref_doctype="Work Order", docname=WO_MX, owner=who, creation="2026-12-15 10:31:07",
          data=json.dumps({"changed": [["fg_warehouse", "b", "Producto Terminado - AMB"]]}))
    w6 = _lines(_audit(f"auditar rama 0 {PLAN}"), "W6")
    assert "cambio a mano: Target Warehouse, 2026-12-15 10:31, Planeación" in w6[0] and "Ventas" not in w6[0]


def test_w6_drift_map_marks_an_editor_without_the_states_editing_role(w):
    _clean_plan(w)
    _wo_workflow(w)
    w.user_roles[SELLER] = ["Sales User", "Manufacturing User"]  # Manufacturing User edits Draft only
    _wo_set(w, WO_MX, fg_warehouse="Producto Terminado - AMB")
    w.row("Version", ref_doctype="Work Order", docname=WO_MX, owner=SELLER, creation="2026-12-15 10:31:07",
          data=json.dumps({"changed": [["fg_warehouse", "b", "Producto Terminado - AMB"]]}))
    w6 = _lines(_audit(f"auditar rama 0 {PLAN}"), "W6")
    assert f"cambio a mano: Target Warehouse, 2026-12-15 10:31, Ventas {NO_EDIT}" in w6[0]


# ===================================================== 3 · W4, a missing plant record ====

NO_RECORD = "el registro de planta no existe / the plant record does not exist"
UNREAD = "no legible para ti / not readable by you"


def test_w4_a_missing_plant_record_to_a_doctype_reader_says_it_does_not_exist(w):
    _clean_plan(w)
    _wo_set(w, WO_GEL, production_plant_amb="9 (Inventada)")
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "W4") == [f"- W4 {WO_GEL}: Production Plant AMB 9 (Inventada): {NO_RECORD}"]
    assert UNREAD not in "\n".join(_lines(out, "W4"))


def test_w4_an_existing_record_the_asker_cannot_read_stays_not_readable(w):
    _clean_plan(w)
    w.rights.discard(("Production Plant AMB", "read", "3 (Juice)"))
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "W4") == [f"- W4 {WO_GEL}: Production Plant AMB: {UNREAD}"]


@pytest.mark.parametrize("plant", ["3 (Juice)", "9 (Inventada)"])
def test_w4_an_asker_without_the_doctype_read_learns_nothing_of_existence(w, plant):
    """Existing or missing, the same line, and no existence lookup on Production Plant AMB at all."""
    _clean_plan(w)
    w.doctype_rights.discard(("Production Plant AMB", "read"))
    w.rights.discard(("Production Plant AMB", "read", "3 (Juice)"))
    _wo_set(w, WO_GEL, production_plant_amb=plant)
    w.db.exists.reset_mock()
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "W4") == [f"- W4 {WO_GEL}: Production Plant AMB: {UNREAD}"]
    assert not [c for c in w.db.exists.call_args_list if c.args[:1] == ("Production Plant AMB",)]


def test_w4_a_missing_record_with_an_item_without_plant_code_is_s(w):
    _clean_plan(w)
    _wo_set(w, WO_GEL, production_plant_amb="9 (Inventada)")
    w.docs[("Item", "GEL-ALOE-1X")]["custom_plant_code1"] = None
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "W4") == [f"- W4 {WO_GEL}: Production Plant AMB 9 (Inventada): {NO_RECORD}"]
    assert _lines(out, "W4")[0] in _group(out, "S (")


# ===================================================== 4 · ruling 79 ====

@pytest.mark.parametrize("field,label", [("project", "Project"), ("company", "Company"),
                                         ("get_items_from", "Get Items From")])
def test_c2_reports_project_and_company(w, field, label):
    _confirmed(w)
    _edit(w, PLANNER, changed=[[field, "PROJ-9999-A", "PROJ-9999-B"]])
    assert _c2(w) == [_line(label, "Planeación")]
    assert "PROJ-9999" not in _audit(f"auditar rama 0 {PLAN}")


def test_the_copy_watches_project_and_company():
    from raven_ai_agent.api.handlers import branch0_audit

    assert branch0_audit.C2_SWITCHES["project"] == "Project" and branch0_audit.C2_SWITCHES["company"] == "Company"
    assert branch0_audit.C2_SWITCHES["get_items_from"] == "Get Items From"  # SF1 owner ruling (was unwatched)


# ===================================================== 5 · P6 and a phantom ====

def _phantom_tree(w, rows=("A", "B", "C")):
    """VM3's shape: C directly under PT, through A (one sub-assembly), through A -> B (two), and through the
    phantom P. ERPNext makes rows A, B, C (never P)."""
    _clean_plan(w)
    for code, bom in (("A", "BA"), ("B", "BB"), ("C", "BC"), ("P", "BP")):
        w.put("Item", code, default_bom=bom, item_group="Gel")
    w.put("BOM", "BPT", item="PT", is_active=1, is_default=1, docstatus=1, quantity=1, items=[
        SimpleNamespace(item_code="C", bom_no="BC", stock_qty=1, is_phantom_item=0),
        SimpleNamespace(item_code="A", bom_no="BA", stock_qty=1, is_phantom_item=0),
        SimpleNamespace(item_code="P", bom_no="BP", stock_qty=1, is_phantom_item=1)])
    w.put("BOM", "BA", item="A", is_active=1, docstatus=1, quantity=1, items=[
        SimpleNamespace(item_code="C", bom_no="BC", stock_qty=1, is_phantom_item=0),
        SimpleNamespace(item_code="B", bom_no="BB", stock_qty=1, is_phantom_item=0)])
    w.put("BOM", "BB", item="B", is_active=1, docstatus=1, quantity=1, items=[
        SimpleNamespace(item_code="C", bom_no="BC", stock_qty=1, is_phantom_item=0)])
    w.put("BOM", "BP", item="P", is_active=1, docstatus=1, quantity=1, items=[
        SimpleNamespace(item_code="C", bom_no="BC", stock_qty=1, is_phantom_item=0)])
    w.put("BOM", "BC", item="C", is_active=1, docstatus=1, quantity=1, items=[])
    plan = w.docs[("Production Plan", PLAN)]
    plan["po_items"][0].bom_no = "BPT"
    plan["sub_assembly_items"] = [
        SimpleNamespace(name=f"{PLAN}-sub-{i}", idx=i, production_item=c, bom_no=f"B{c}", qty=1, required_qty=1,
                        type_of_manufacturing="In House", fg_warehouse="Mix Terminado - AMB")
        for i, c in enumerate(rows, 1)]


def _p6(w):
    return _lines(_audit(f"auditar rama 0 {PLAN}"), "P6")


def test_p6_a_phantom_needs_no_row_but_its_components_do(w):
    _phantom_tree(w)
    assert _p6(w) == []


def test_p6_a_component_only_under_a_phantom_is_still_expected(w):
    _phantom_tree(w, rows=("A", "B"))
    w.docs[("BOM", "BPT")]["items"].pop(0)  # C no longer direct; still through A, B and the phantom
    assert _p6(w) == [f"- P6 {PLAN}: cadena incompleta, sin renglón: C"]


def test_p6_the_phantoms_own_bom_is_walked(w):
    """Only the phantom leads to D: D is expected although no row-making BOM names it."""
    _phantom_tree(w)
    w.put("Item", "D", default_bom="BD", item_group="Gel")
    w.put("BOM", "BD", item="D", is_active=1, docstatus=1, quantity=1, items=[])
    w.docs[("BOM", "BP")]["items"].append(SimpleNamespace(item_code="D", bom_no="BD", stock_qty=1,
                                                         is_phantom_item=0))
    assert _p6(w) == [f"- P6 {PLAN}: cadena incompleta, sin renglón: D"]


def test_p6_an_unreadable_phantom_bom_is_not_readable(w):
    _phantom_tree(w)
    w.rights.discard(("BOM", "read", "BP"))
    assert _p6(w) == [f"- P6 {PLAN}: BOM: {UNREAD}"]


# ---- second read: an asker limited inside the DocType (User Permissions, if_owner) learns nothing either ----

PLANT = "Production Plant AMB"


def _limited(w, keep):
    """The asker's permission-aware list of plants (frappe.get_list as the asker) shows only ``keep`` of the
    table: what Frappe's User Permissions or an if_owner read do. Other DocTypes list as before."""
    from t501_fakes import AUTHOR

    whole = w._get_all
    calls = []

    def get_list(doctype, *a, **k):
        if doctype == PLANT:
            calls.append(k.get("user"))
            rows = whole(doctype, *a, **k)
            if k.get("ignore_permissions"):  # as Frappe: no permission applies, every record is listed
                return rows
            return [r for r in rows if keep(r)]
        return whole(doctype, *a, **k)

    w.frappe.get_list.side_effect = get_list
    return calls, AUTHOR


@pytest.mark.parametrize("plant", ["3 (Juice)", "9 (Inventada)"])
def test_w4_an_asker_limited_by_user_permissions_learns_nothing_of_existence(w, plant):
    _clean_plan(w)
    calls, author = _limited(w, lambda name: name == "1 (Mix)")  # a User Permission on plant 1 (Mix)
    w.rights.discard((PLANT, "read", "3 (Juice)"))
    _wo_set(w, WO_GEL, production_plant_amb=plant)
    w.db.exists.reset_mock()
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "W4") == [f"- W4 {WO_GEL}: Production Plant AMB: {UNREAD}"]
    assert calls == [author]  # listed as the asker, once
    plant_lists = [c for c in w.frappe.get_list.call_args_list if c.args[:1] == (PLANT,)]
    assert len(plant_lists) == 1 and not plant_lists[0].kwargs.get("ignore_permissions")  # delta read V3
    assert not [c for c in w.db.exists.call_args_list if c.args[:1] == (PLANT,)]


@pytest.mark.parametrize("plant", ["3 (Juice)", "9 (Inventada)"])
def test_w4_an_if_owner_asker_learns_nothing_of_existence(w, plant):
    from t501_fakes import AUTHOR

    _clean_plan(w)
    for row in w.tables[PLANT]:
        row["owner"] = AUTHOR if row["name"] == "1 (Mix)" else "otro.t537@example.invalid"
    _limited(w, lambda name: any(r["name"] == name and r.get("owner") == AUTHOR for r in w.tables[PLANT]))
    w.rights.discard((PLANT, "read", "3 (Juice)"))
    _wo_set(w, WO_GEL, production_plant_amb=plant)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "W4") == [f"- W4 {WO_GEL}: Production Plant AMB: {UNREAD}"]


def test_w4_a_full_reader_still_learns_a_record_does_not_exist(w):
    _clean_plan(w)
    calls, author = _limited(w, lambda name: True)
    _wo_set(w, WO_GEL, production_plant_amb="9 (Inventada)")
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "W4") == [
        f"- W4 {WO_GEL}: Production Plant AMB 9 (Inventada): {NO_RECORD}"]
    assert calls == [author]


@pytest.mark.parametrize("fails", ["exists", "get_list", "count"])
def test_w4_a_failing_lookup_is_not_readable_never_missing(w, fails):
    """Second read A1: a lookup that fails counts as "the record may exist": "no legible", never "no existe"."""
    _clean_plan(w)
    _wo_set(w, WO_GEL, production_plant_amb="9 (Inventada)")
    if fails == "exists":
        real = w.db.exists.side_effect

        def exists(dt, *a, **k):
            if dt == PLANT:
                raise RuntimeError("lookup failed")
            return real(dt, *a, **k)
        w.db.exists.side_effect = exists
    elif fails == "get_list":
        _limited(w, lambda name: (_ for _ in ()).throw(RuntimeError("list failed")))
    else:
        w.db.count.side_effect = RuntimeError("count failed")
    out = _audit(f"auditar rama 0 {PLAN}")
    assert f"- W4 {WO_GEL}: Production Plant AMB: {UNREAD}" in _lines(out, "W4")
    assert NO_RECORD not in out


def test_p6_a_phantom_is_walked_through_its_lines_bom_not_the_items_default(w):
    """Second read A3: ERPNext walks the line's own bom_no (production_plan.py:1974-1985); here the phantom's
    line names BP2 (which needs E) while the item's default BOM is BP (which needs only C)."""
    _phantom_tree(w)
    w.put("Item", "E", default_bom="BE", item_group="Gel")
    w.put("BOM", "BE", item="E", is_active=1, docstatus=1, quantity=1, items=[])
    w.put("BOM", "BP2", item="P", is_active=1, docstatus=1, quantity=1, items=[
        SimpleNamespace(item_code="E", bom_no="BE", stock_qty=1, is_phantom_item=0)])
    w.docs[("BOM", "BPT")]["items"][2].bom_no = "BP2"
    assert _p6(w) == [f"- P6 {PLAN}: cadena incompleta, sin renglón: E"]


def test_c2_reports_get_items_from_without_its_values(w):
    """SF1 owner ruling: Get Items From is watched; C2 names the field, never "Sales Order" / "Material Request"."""
    _confirmed(w)
    _edit(w, PLANNER, changed=[["get_items_from", "Sales Order", "Material Request"]])
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C2") == [_line("Get Items From", "Planeación")]
    assert "Material Request" not in "\n".join(_lines(out, "C2"))
