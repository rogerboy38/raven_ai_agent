"""TASKS-528 (agent half): Hugh's rulings on REPLY-527 for the Branch 0 audit.

C1 pre-workflow note, O2 templates only, O5 empty packing plan = I, W4 only when
both plant fields are empty, no autonomy prefix on any route, C2 (rows or switches
changed after a confirmation). DB-free, on the TASKS-527 fakes."""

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


def _confirmed(w, state="Confirmed", docstatus=0):
    _order(w, SO1)
    _plan(w, docstatus=docstatus, wf=state)
    for st, user, role, when in (("Awaiting Production", PRODUCER, "Manufacturing User", "2026-12-15 09:00:00"),
                                 ("Awaiting Quality", QUALITY, "Quality Manager", "2026-12-15 10:00:00")):
        w.row("Workflow Action", reference_doctype="Production Plan", reference_name=PLAN, status="Completed",
              workflow_state=st, completed_by=user, completed_by_role=role, modified=when)


def _version(w, when, owner, **data):
    w.row("Version", ref_doctype="Production Plan", docname=PLAN, owner=owner, creation=when, data=json.dumps(data))


# ------------------------------------------------------------ C1 ----

@pytest.mark.parametrize("state", ["Submitted", ""])
def test_c1_a_plan_submitted_before_the_workflow_passes_with_a_note(w, state):
    _order(w, SO1)
    _plan(w, docstatus=1, wf=state)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [f"- C1 {PLAN}: sin confirmación registrada (plan enviado antes del flujo de "
                                 f"confirmación)"]
    assert _lines(out, "C1")[0] in _group(out, "I (") and _state(out)[0] == "R0.6"


def test_c1_a_submitted_plan_with_records_names_them_not_the_note(w):
    _confirmed(w, "Submitted", docstatus=1)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [f"- C1 {PLAN}: confirmado en el flujo: Producción por Producción; Calidad por Calidad"]


def test_c1_confirmed_without_records_has_no_note(w):
    _order(w, SO1)
    _plan(w, wf="Confirmed")
    assert "C1" not in _ids(_audit(f"auditar rama 0 {PLAN}"))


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

def test_w4_with_the_orders_own_plant_code_is_an_information_line(w):
    _submitted_plan(w)
    _wo_set(w, WO_GEL, custom_plant_code="3")
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "W4") == [f"- W4 {WO_GEL}: Production Plant AMB vacía: el número de lote usará el Plant Code "
                                 f"de la orden (custom_plant_code): 3"]
    assert _lines(out, "W4")[0] in _group(out, "I (")
    assert "(W4)" not in _state(out)[1]


def test_w4_both_empty_is_still_the_defect(w):
    _submitted_plan(w)
    _wo_set(w, WO_GEL, custom_plant_code="")
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "W4") == [f"- W4 {WO_GEL}: Production Plant AMB vacía: su número de lote tomaría el dígito de Mix"]
    assert _lines(out, "W4")[0] in _group(out, "D (") and "(W4)" in _state(out)[1]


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
                                         ("mr_items", "Raw Materials")])
def test_c2_each_table(w, table, label):
    _confirmed(w)
    _version(w, "2026-12-15 12:00:00", PRODUCER, removed=[[table, {"idx": 1}]])
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "C2") == [
        f"- C2 {PLAN}: {label} cambiado el 2026-12-15 12:00 por Producción, después de la confirmación de Producción "
        f"(2026-12-15 09:00)"]


def test_c2_after_only_the_production_confirmation(w):
    _order(w, SO1)
    _plan(w, wf="Awaiting Quality")
    w.row("Workflow Action", reference_doctype="Production Plan", reference_name=PLAN, status="Completed",
          workflow_state="Awaiting Production", completed_by=PRODUCER, completed_by_role="Manufacturing User",
          modified="2026-12-15 09:00:00")
    _version(w, "2026-12-15 09:30:00", PLANNER, changed=[["for_warehouse", "a", "b"]])
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "C2") == [
        f"- C2 {PLAN}: For Warehouse cambiado el 2026-12-15 09:30 por Planeación, después de la confirmación de "
        f"Producción (2026-12-15 09:00)"]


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
