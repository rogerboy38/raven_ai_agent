"""TASKS-511 F2: the financial and cost reads of chat ask the author's own
read right first.

- Every section of ``@executive`` (agents/executive_agent.py) and every
  handler of api/handlers/analytics.py asks read on each DocType it queries
  (and on Customer where it names customers) BEFORE its query. A refused
  section shows the standing bilingual read refusal and no figure; the other
  sections of the same answer still answer. The check names the chat author.
- ``show bom <name>`` (api/handlers/bom.py -> api/bom_fixer.get_bom_details)
  asks read on the named BOM before the load; a missing BOM answers the same
  sentence. The BOM Creator fallback asks read on the BOM Creator first.

DB-free (tests/conftest.py, tests/t501_fakes.py): ``has_permission`` answers
from a rights table; every query (``db.sql``, ``db.count``, Insights) is
recorded, so "no query on a refused table" is measured, not assumed.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from t501_fakes import AUTHOR, World

ALL = ["Sales Order", "Sales Invoice", "Purchase Invoice", "Purchase Order", "Payment Entry",
       "Delivery Note", "Customer", "Work Order", "Stock Entry", "Quotation", "Bin",
       "Quality Inspection", "Non Conformance", "Quality Action", "Quality Goal",
       "Quality Review", "Quality Procedure", "Training Program"]


def _cg():
    from raven_ai_agent.api import chat_guard

    return chat_guard


def _refusal(doctype):
    return _cg().sentence(doctype, "read")


@pytest.fixture()
def w(monkeypatch):
    world = World(monkeypatch)
    import frappe

    world.insights = MagicMock(return_value={"result": []})
    monkeypatch.setattr(frappe, "call", world.insights, raising=False)
    from raven_ai_agent.api import ai_settings

    monkeypatch.setattr(ai_settings, "crm_off_sentence", lambda *a, **k: "CRM-OFF")
    return world


def _grant(w, skip=()):
    for dt in ALL:
        if dt not in skip:
            w.allow(dt, "read")


def _exec():
    from raven_ai_agent.agents.executive_agent import ExecutiveInsightsAgent

    agent = ExecutiveInsightsAgent(AUTHOR)
    agent.use_insights = True  # the Insights path is gated too
    return agent


def _analytics():
    from raven_ai_agent.api.handlers.analytics import AnalyticsMixin

    class A(AnalyticsMixin):
        user = AUTHOR

    return A()


def _msg(out):
    return out["message"] if isinstance(out, dict) else out


# view -> (call, the DocTypes its sections read)
VIEWS = {
    "exec-summary": (lambda: _exec()._helicopter_view(),
                     {"Sales Order", "Delivery Note", "Work Order", "Sales Invoice", "Bin"}),
    "exec-alerts": (lambda: _exec()._dog_view(),
                    {"Sales Order", "Customer", "Delivery Note", "Sales Invoice", "Bin", "Work Order",
                     "Quotation"}),
    "exec-sales": (lambda: _exec()._bird_view_sales(), {"Quotation", "Sales Order", "Customer"}),
    "exec-operations": (lambda: _exec()._bird_view_operations(), {"Work Order"}),
    "exec-finance": (lambda: _exec()._bird_view_finance(), {"Sales Invoice", "Purchase Invoice"}),
    "exec-logistics": (lambda: _exec()._bird_view_logistics(), {"Delivery Note", "Sales Order", "Customer"}),
    "an-manufacturing": (lambda: _analytics()._dashboard_manufacturing(), {"Work Order", "Stock Entry"}),
    "an-quality": (lambda: _analytics()._dashboard_quality(),
                   {"Quality Inspection", "Non Conformance", "Quality Action", "Quality Goal",
                    "Quality Review", "Quality Procedure", "Training Program"}),
    "an-financial": (lambda: _analytics()._dashboard_financial(),
                     {"Sales Invoice", "Payment Entry", "Sales Order", "Purchase Order"}),
    "an-overview": (lambda: _analytics()._dashboard_overview(),
                    {"Sales Invoice", "Work Order", "Non Conformance", "Quality Action",
                     "Quality Inspection", "Sales Order"}),
    "an-trend": (lambda: _analytics()._trend_analysis("trend 6m", "trend 6m"),
                 {"Sales Invoice", "Work Order", "Non Conformance", "Quality Inspection"}),
    "an-daily": (lambda: _analytics()._report_daily(),
                 {"Sales Order", "Customer", "Work Order", "Sales Invoice", "Payment Entry",
                  "Non Conformance", "Quality Inspection"}),
    "an-weekly": (lambda: _analytics()._report_weekly(),
                  {"Sales Invoice", "Work Order", "Delivery Note", "Non Conformance",
                   "Quality Inspection", "Customer"}),
    "an-monthly": (lambda: _analytics()._report_monthly(), {"Sales Invoice", "Work Order"}),
    "an-alerts-status": (lambda: _analytics()._alerts_status(),
                         {"Sales Invoice", "Work Order", "Non Conformance", "Quality Action",
                          "Quality Inspection"}),
    "an-alerts-check": (lambda: _analytics()._alerts_check(),
                        {"Sales Invoice", "Work Order", "Non Conformance", "Quality Action",
                         "Quality Inspection"}),
}


def _queries(w):
    """Every query text the view issued: SQL, counted DocTypes, Insights."""
    sql = [str(c.args[0]) for c in w.db.sql.call_args_list]
    counts = [str(c.args[0]) for c in w.db.count.call_args_list]
    insights = [str(c.kwargs.get("query_name")) for c in w.insights.call_args_list]
    return sql, counts, insights


def _touches(w, doctype):
    sql, counts, _ = _queries(w)
    if doctype == "Customer":  # no tabCustomer join: the customer columns
        return [q for q in sql if "customer" in q.lower()]
    return [q for q in sql if f"tab{doctype}" in q] + [c for c in counts if c == doctype]


def _in_chat(fn):
    with _cg().chat_scope(AUTHOR, "CH-1", "r"):
        return fn()


@pytest.mark.parametrize("view", sorted(VIEWS))
def test_without_any_right_no_query_runs_and_no_figure_shows(w, view):
    call, doctypes = VIEWS[view]
    out = _msg(_in_chat(call))
    sql, counts, insights = _queries(w)
    assert sql == [] and counts == [] and insights == [], (sql, counts, insights)
    assert any(_refusal(dt) in out for dt in doctypes), out
    if not view.startswith("an-alerts"):  # the alert tables show configured thresholds in $
        assert "$" not in out.replace("**$0**", "")  # the CRM pipeline total (CRM off)


@pytest.mark.parametrize("view", sorted(VIEWS))
def test_with_every_right_the_view_answers_and_asks_as_the_author(w, view):
    call, doctypes = VIEWS[view]
    _grant(w)
    out = _msg(_in_chat(call))
    assert not any(_refusal(dt) in out for dt in ALL), out
    sql, counts, _ = _queries(w)
    assert sql or counts
    asked = {(c[0], c[1], c[3]) for c in w.checks}
    assert {(dt, "read", AUTHOR) for dt in doctypes} <= asked
    assert all(c[3] == AUTHOR for c in w.checks)


@pytest.mark.parametrize("view,doctype", sorted((v, dt) for v, (_, dts) in VIEWS.items() for dt in dts))
def test_one_refused_doctype_hides_its_sections_only(w, view, doctype):
    call, doctypes = VIEWS[view]
    _grant(w, skip={doctype})
    out = _msg(_in_chat(call))
    assert _refusal(doctype) in out
    assert _touches(w, doctype) == [], _touches(w, doctype)


def test_a_refused_section_leaves_the_others_answering(w):
    _grant(w, skip={"Work Order"})
    out = _in_chat(lambda: _exec()._helicopter_view())
    assert _refusal("Work Order") in out and "Revenue MTD" in out and "Late Orders" in out
    sql, _, _ = _queries(w)
    assert any("tabSales Order" in q for q in sql) and not any("tabWork Order" in q for q in sql)


def test_outside_chat_the_session_user_is_asked(w):
    _exec()._bird_view_finance()
    assert w.checks and all(c[3] == AUTHOR for c in w.checks)  # World's session user
    assert w.db.sql.call_args_list == []


def test_the_analytics_router_answers_the_refusal(w):
    out = _analytics()._handle_analytics_commands("dashboard financial", "dashboard financial")
    assert _refusal("Sales Invoice") in out["message"] and w.db.sql.call_args_list == []


def test_the_executive_router_answers_the_refusal(w):
    out = _in_chat(lambda: _exec().process_command("finance"))
    assert _refusal("Sales Invoice") in out and w.db.sql.call_args_list == []


def test_a_refused_customer_list_shows_no_customer_but_the_totals_answer(w):
    _grant(w, skip={"Customer"})
    w.db.sql.side_effect = lambda q, *a, **k: [SimpleNamespace(
        customer="SECRET-CUSTOMER", total=5.0, value=5.0, count=1, status="Open",
        get=lambda key, d=None: {"customer": "SECRET-CUSTOMER", "total": 5.0, "value": 5.0,
                                 "count": 1, "status": "Open"}.get(key, d))]
    out = _in_chat(lambda: _exec()._bird_view_sales())
    assert "SECRET-CUSTOMER" not in out and _refusal("Customer") in out
    assert "Total Orders | 1" in out


# ---------------------------------------------------------------- show bom --

def test_bom_details_refuse_an_unreadable_bom_before_the_load(w):
    from raven_ai_agent.api.bom_fixer import get_bom_details

    w.add("BOM", "BOM-HIDDEN", item="I-1", items=[], operations=[])
    a = get_bom_details("BOM-HIDDEN")
    b = get_bom_details("BOM-NOPE")
    assert a["success"] is False and a["message"] == _refusal("BOM") == b["message"]
    assert ("BOM", "BOM-HIDDEN") not in w.loaded


def test_bom_details_load_a_readable_bom(w):
    from raven_ai_agent.api.bom_fixer import get_bom_details

    w.add("BOM", "BOM-1", item="I-1", items=[SimpleNamespace(
        idx=1, item_code="RM-1", item_name="x", qty=1, rate=2, amount=2, uom="Kg",
        source_warehouse="")], operations=[], docstatus=1, is_active=1, is_default=1,
        total_cost=2, quantity=1)
    w.allow("BOM", "read", "BOM-1")
    out = get_bom_details("BOM-1")
    assert out["success"] is True and out["items"][0]["item_code"] == "RM-1"


def _show(text):
    from raven_ai_agent.api.handlers.bom import BOMMixin

    class M(BOMMixin):
        user = AUTHOR

    return _in_chat(lambda: M()._handle_bom_commands(text, text.lower()))


def test_show_bom_refuses_an_unreadable_bom_and_creator(w):
    w.add("BOM", "BOM-HIDDEN", item="I-1", items=[], operations=[])
    w.add("BOM Creator", "BOM-HIDDEN", item_code="I-1", status="Draft", items=[])
    out = _show("show bom BOM-HIDDEN")
    assert out == {"success": False, "error": _refusal("BOM")}
    assert w.loaded == []


def test_show_bom_falls_back_to_a_readable_bom_creator(w):
    w.add("BOM Creator", "BC-1", item_code="I-1", status="Draft", raw_material_cost=1, items=[])
    w.allow("BOM Creator", "read", "BC-1")
    out = _show("show bom BC-1")
    assert out["success"] is True and "BOM Creator" in out["message"]


def test_show_bom_shows_a_readable_bom(w):
    w.add("BOM", "BOM-1", item="I-1", items=[], operations=[], docstatus=1, is_active=1,
          is_default=1, total_cost=2, quantity=1)
    w.allow("BOM", "read", "BOM-1")
    out = _show("show bom BOM-1")
    assert out["success"] is True and "BOM-1" in out["message"]


def test_the_rnd_bom_view_still_falls_back_to_a_readable_bom_creator(w):
    from raven_ai_agent.agents.rnd_agent import RnDAgent

    w.add("BOM Creator", "BC-1", item_code="I-1", status="Draft", raw_material_cost=1, items=[])
    w.allow("BOM Creator", "read", "BC-1")
    out = _in_chat(lambda: RnDAgent(AUTHOR)._get_bom_or_creator("BC-1"))
    assert "BOM Creator" in out and "not found" not in out


# ------------------------------------------------- census: other readers --
# One test per reader the census fixed (TASKS-511 F2, the census table).

def test_census_payment_check_reads_the_document_first(w):
    from raven_ai_agent.agents.task_validator import TaskValidator

    w.add("Quotation", "QTN-1", payment_terms_template="SECRET-TERMS", currency="USD", grand_total=1)
    out = _in_chat(lambda: TaskValidator()._check_payment_terms("QTN-1", "Quotation"))
    assert out == {"success": False, "error": _refusal("Quotation")} and w.loaded == []


def test_census_payment_check_skips_unreadable_downstream_orders(w):
    from raven_ai_agent.agents.task_validator import TaskValidator

    w.add("Quotation", "QTN-1", payment_terms_template="T", currency="USD", grand_total=1, payment_schedule=[])
    w.allow("Quotation", "read", "QTN-1")
    w.add("Sales Order", "SO-HIDDEN", payment_terms_template="SECRET", payment_schedule=[])
    w.frappe.get_all.return_value = [SimpleNamespace(parent="SO-HIDDEN")]
    out = _in_chat(lambda: TaskValidator()._check_payment_terms("QTN-1", "Quotation"))
    assert "SO-HIDDEN" not in out["message"] and ("Sales Order", "SO-HIDDEN") not in w.loaded


def test_census_validate_so_does_not_open_an_unreadable_quotation(w):
    from raven_ai_agent.agents.task_validator import TaskValidator

    w.add("Sales Order", "SO-1", items=[SimpleNamespace(prevdoc_docname="QTN-HIDDEN")])
    w.allow("Sales Order", "read", "SO-1")
    w.add("Quotation", "QTN-HIDDEN", party_name="SECRET")
    out = _in_chat(lambda: TaskValidator()._validate_sales_order("SO-1"))
    assert out == {"success": False, "error": _refusal("Quotation")}
    assert ("Quotation", "QTN-HIDDEN") not in w.loaded


def test_census_sync_preview_does_not_open_an_unreadable_quotation(w):
    from raven_ai_agent.agents.task_validator import TaskValidator

    w.add("Sales Order", "SO-1", docstatus=0, items=[SimpleNamespace(prevdoc_docname="QTN-HIDDEN")])
    w.allow("Sales Order", "read", "SO-1")
    w.add("Quotation", "QTN-HIDDEN", party_name="SECRET")
    out = _in_chat(lambda: TaskValidator()._sync_so_from_quotation("SO-1"))
    assert out == {"success": False, "error": _refusal("Quotation")}


def test_census_downstream_validation_lists_only_readable_orders(w, monkeypatch):
    from raven_ai_agent.agents.task_validator import TaskValidator

    w.add("Quotation", "QTN-1")
    w.allow("Quotation", "read", "QTN-1")
    w.frappe.get_all.return_value = [SimpleNamespace(parent="SO-HIDDEN")]
    seen = []
    monkeypatch.setattr(TaskValidator, "_validate_sales_order_against_quotation",
                        lambda self, so, q: seen.append(so) or {})
    out = _in_chat(lambda: TaskValidator()._validate_quotation_downstream("QTN-1"))
    assert seen == [] and "SO-HIDDEN" not in out["message"]


def test_census_pipeline_validation_refuses_an_unreadable_quotation(w, monkeypatch):
    from raven_ai_agent.api import truth_hierarchy as th

    monkeypatch.setattr(th, "resolve_document_name", lambda dt, n: "QTN-1")
    w.add("Quotation", "QTN-1", grand_total=1, status="Ordered")
    out = _in_chat(lambda: th.validate_pipeline("QTN-1"))
    assert out["issues"] == [_refusal("Quotation")] and out["documents"] == {} and w.loaded == []


def test_census_pipeline_validation_stops_at_an_unreadable_order(w, monkeypatch):
    from raven_ai_agent.api import truth_hierarchy as th

    monkeypatch.setattr(th, "resolve_document_name", lambda dt, n: "QTN-1")
    monkeypatch.setattr(th, "check_existing_so", lambda q: "SO-HIDDEN")
    w.add("Quotation", "QTN-1", grand_total=1, status="Ordered", currency="USD", party_name="C")
    w.allow("Quotation", "read", "QTN-1")
    w.add("Sales Order", "SO-HIDDEN", grand_total=1)
    out = _in_chat(lambda: th.validate_pipeline("QTN-1"))
    assert _refusal("Sales Order") in out["issues"] and "sales_order" not in out["documents"]
    assert ("Sales Order", "SO-HIDDEN") not in w.loaded


def test_census_unresolved_quotation_answers_the_same_sentence(w, monkeypatch):
    from raven_ai_agent.api import truth_hierarchy as th

    monkeypatch.setattr(th, "resolve_document_name", lambda dt, n: None)
    assert th.validate_pipeline("NOPE")["issues"] == [_refusal("Quotation")]


def test_census_best_selling_needs_sales_order_read(w):
    from raven_ai_agent.api.context_builder import ContextMixin

    class C(ContextMixin):
        user = AUTHOR

    ctx = _in_chat(lambda: C().get_erpnext_context("best selling items"))
    assert not [c for c in w.db.sql.call_args_list if "tabSales Order Item" in str(c.args[0])]
    assert "Best Selling" not in (ctx or "")


def _quality():
    from raven_ai_agent.api.handlers.quality_management import QualityManagementMixin

    class Q(QualityManagementMixin):
        user = AUTHOR

    return Q()


@pytest.mark.parametrize("method,doctype", [
    ("_nc_dashboard", "Non Conformance"),
    ("_audit_findings", "Quality Meeting"),
    ("_quality_kpi_dashboard", "Non Conformance"),
    ("_training_matrix", "Employee"),
])
def test_census_quality_readers_refuse_before_the_query(w, method, doctype):
    with pytest.raises(_cg().ChatRefused) as refused:
        _in_chat(lambda: getattr(_quality(), method)())
    assert str(refused.value) == _refusal(doctype)
    assert w.db.sql.call_args_list == [] and w.db.count.call_args_list == []


def test_census_quality_routes_answer_the_refusal(w):
    out = _in_chat(lambda: _quality()._handle_quality_commands("training matrix", "training matrix"))
    assert _refusal("Employee") in str(out) and w.db.sql.call_args_list == []


def test_census_quality_readers_keep_only_readable_rows(w):
    w.allow("Employee", "read")
    w.allow("Employee", "read", "EMP-OK")
    w.existing.add(("Employee", "EMP-HIDDEN"))
    w.db.sql.return_value = [{"name": "EMP-OK", "employee_name": "Visible", "training_count": 1},
                             {"name": "EMP-HIDDEN", "employee_name": "SECRET-EMP", "training_count": 1}]
    out = _in_chat(lambda: _quality()._training_matrix())
    assert "Visible" in out["message"] and "SECRET-EMP" not in out["message"]


def test_census_quality_setup_counts_only_readable_doctypes(w):
    w.allow("Quality Goal", "read")
    out = _in_chat(lambda: _quality()._quality_setup_status())
    assert [c.args[0] for c in w.db.count.call_args_list] == ["Quality Goal"]
    assert _refusal("Non Conformance") in out["message"]


def test_census_formulation_reader_refuses_batches_and_tds(w):
    from raven_ai_agent.skills.formulation_reader.skill import FormulationReaderSkill

    s = FormulationReaderSkill()
    out = _in_chat(lambda: s.handle("show batches for product 0612"))
    assert out["response"] == "🚫 " + _refusal("Bin")
    assert w.frappe.get_all.call_args_list == [] and w.frappe.get_list.call_args_list == []


def test_census_formulation_reader_uses_get_list_for_bins(w):
    from raven_ai_agent.skills.formulation_reader import reader

    reader.get_available_batches("0612", "WH")
    assert [c.args[0] for c in w.frappe.get_list.call_args_list] == ["Bin"]
    assert w.frappe.get_all.call_args_list == []


def test_census_formulation_coa_needs_read_on_the_coa(w):
    from raven_ai_agent.skills.formulation_reader import reader

    w.frappe.get_list.side_effect = lambda dt, **k: [SimpleNamespace(name="COA-HIDDEN")] if dt == "COA AMB" else []
    w.existing.add(("COA AMB", "COA-HIDDEN"))
    assert _in_chat(lambda: reader.get_batch_coa_parameters("LOTE-1")) is None
    assert w.frappe.get_all.call_args_list == []


def test_census_formulation_tds_skips_unreadable_documents(w):
    from raven_ai_agent.skills.formulation_reader.reader import FormulationReader

    w.add("Item", "ITEM-HIDDEN", custom_ph_min=1, custom_ph_max=2)
    w.add("Sales Order", "SO-HIDDEN", customer="SECRET", items=[])
    r = FormulationReader()
    assert _in_chat(lambda: r._get_item_tds("ITEM-HIDDEN")).parameters == []
    spec = _in_chat(lambda: r.get_tds_for_sales_order_item("SO-HIDDEN", "ITEM-HIDDEN"))
    assert spec.customer in (None, "") and spec.parameters == [] and w.loaded == []


def test_census_formulation_advisor_refuses_without_ledger_read(w):
    from raven_ai_agent.skills.formulation_advisor.skill import FormulationAdvisorSkill

    s = FormulationAdvisorSkill()
    s.advisor.frappe = w.frappe
    with pytest.raises(_cg().ChatRefused):
        _in_chat(lambda: s.advisor.get_warehouse_batches("WH"))
    assert w.frappe.get_all.call_args_list == [] and w.frappe.get_list.call_args_list == []


def test_census_formulation_orchestrator_refuses_before_the_workflow(w, monkeypatch):
    from raven_ai_agent.skills.formulation_orchestrator.skill import FormulationOrchestratorSkill

    s = FormulationOrchestratorSkill()
    monkeypatch.setattr(s, "_parse_request", lambda q, c: {"item_code": "0612", "quantity": 100})
    ran = []
    monkeypatch.setattr(s, "_run_workflow", lambda r: ran.append(r))
    out = _in_chat(lambda: s.handle("create formulation for product 0612 100 kg"))
    assert out["response"] == "🚫 " + _refusal("Bin") and ran == []


def test_census_migrate_folio_census_needs_the_role(w, monkeypatch):
    import frappe
    from raven_ai_agent.api import agent_role

    monkeypatch.setattr(frappe, "conf", SimpleNamespace(get=lambda *a, **k: None), raising=False)
    from raven_ai_agent.skills.migration_fixer import census
    from raven_ai_agent.skills.migration_fixer.skill import MigrationFixerSkill

    w.roles = ["AI Agent User"]
    ran = []
    monkeypatch.setattr(census, "census_folio", lambda *a, **k: ran.append(a))
    out = _in_chat(lambda: MigrationFixerSkill()._folio_command("migrate folio 752", 752))
    assert out["response"] == agent_role.SYSTEM_MANAGER_REFUSAL and ran == []


def test_census_workflow_status_shows_only_readable_links(w):
    from raven_ai_agent.api.workflows import WorkflowExecutor

    w.allow("Sales Order", "read", "SO-1")
    w.db.get_value.side_effect = lambda dt, n=None, f=None, *a, **k: (
        SimpleNamespace(name="SO-1", status="To Bill", customer="C", grand_total=1) if dt == "Sales Order"
        else "Draft")
    w.existing.update({("Delivery Note", "DN-HIDDEN"), ("Quotation", "QTN-HIDDEN")})
    w.frappe.get_all.side_effect = lambda dt, **k: (
        [SimpleNamespace(parent="DN-HIDDEN")] if dt == "Delivery Note Item"
        else [SimpleNamespace(prevdoc_docname="QTN-HIDDEN")] if dt == "Sales Order Item" else [])
    out = _in_chat(lambda: WorkflowExecutor(AUTHOR).get_workflow_status(so_name="SO-1"))
    assert "DN-HIDDEN" not in out["message"] and "QTN-HIDDEN" not in out["message"]
    assert [c.args[0] for c in w.frappe.get_list.call_args_list] == ["Work Order"]


def test_census_workflow_status_refuses_an_unreadable_order_found_from_the_quotation(w):
    from raven_ai_agent.api.workflows import WorkflowExecutor

    w.allow("Quotation", "read", "QTN-1")
    w.existing.add(("Sales Order", "SO-HIDDEN"))
    w.frappe.get_all.return_value = [SimpleNamespace(parent="SO-HIDDEN")]
    out = _in_chat(lambda: WorkflowExecutor(AUTHOR).get_workflow_status(quotation_name="QTN-1"))
    assert out["message"] == _refusal("Sales Order")


def test_census_followup_next_steps_hide_an_unreadable_invoice(w):
    from raven_ai_agent.agents.sales_order_followup_agent import SalesOrderFollowupAgent

    w.add("Sales Order", "SO-1", docstatus=1, status="Completed", items=[])
    w.allow("Sales Order", "read", "SO-1")
    w.existing.add(("Sales Invoice", "SI-HIDDEN"))
    w.frappe.get_all.return_value = [SimpleNamespace(parent="SI-HIDDEN")]
    w.db.get_value.side_effect = lambda *a, **k: 999
    out = _in_chat(lambda: SalesOrderFollowupAgent(AUTHOR).get_next_steps("SO-1"))
    assert "SI-HIDDEN" not in str(out) and "999" not in str(out)


def test_census_mfg_dashboard_lists_work_orders_by_get_list(w):
    from raven_ai_agent.agents.manufacturing_agent import ManufacturingAgent

    out = _in_chat(lambda: ManufacturingAgent(AUTHOR).mfg_status_dashboard())
    assert "No active Work Orders" in out
    assert [c.args[0] for c in w.frappe.get_list.call_args_list] == ["Work Order"]
    assert w.frappe.get_all.call_args_list == []


# ------------------------------------------- surviving mutants (TASKS-511) --

def test_the_rnd_bom_view_skips_an_unreadable_bom_creator(w, monkeypatch):
    """Mutant F2-b3: the R&D fallback opened a BOM Creator the author may
    not read. The fallback is reached when a readable BOM of that name fails
    to load (any error in get_bom_details), so the load is made to fail."""
    from raven_ai_agent.agents.rnd_agent import RnDAgent
    from raven_ai_agent.api import bom_fixer

    monkeypatch.setattr(bom_fixer, "get_bom_details", lambda name: {"success": False, "message": "load failed"})
    w.allow("BOM", "read", "X-1")
    w.add("BOM Creator", "X-1", item_code="SECRET-ITEM", status="Draft", raw_material_cost=1, items=[])
    out = _in_chat(lambda: RnDAgent(AUTHOR)._get_bom_or_creator("X-1"))
    assert "SECRET-ITEM" not in out and ("BOM Creator", "X-1") not in w.loaded


def test_census_diagnose_skips_an_unreadable_delivery_note(w, monkeypatch):
    """Mutant F2-t4: diagnose opened every Delivery Note of the order."""
    from raven_ai_agent.agents.task_validator import TaskValidator

    w.add("Quotation", "QTN-1", items=[], docstatus=1, party_name="C", grand_total=1, currency="USD",
          payment_terms_template="T", tc_name="TC", valid_till=None)
    w.allow("Quotation", "read", "QTN-1")
    w.allow("Sales Order", "read", "SO-1")
    w.add("Delivery Note", "DN-HIDDEN", docstatus=1, grand_total=1)
    w.frappe.get_all.side_effect = lambda dt, **k: (
        [SimpleNamespace(parent="SO-1")] if dt == "Sales Order Item"
        else [SimpleNamespace(parent="DN-HIDDEN", item_code="I", qty=1)] if dt == "Delivery Note Item" else [])
    monkeypatch.setattr(TaskValidator, "_validate_sales_order_against_quotation", lambda self, so, q: {})
    try:
        out = _in_chat(lambda: TaskValidator()._diagnose_from_quotation("QTN-1"))
    except Exception:  # noqa: BLE001 — only the loads matter here
        out = None
    assert ("Delivery Note", "DN-HIDDEN") not in w.loaded and "DN-HIDDEN" not in str(out)


def _pipeline_world(w, monkeypatch, dn=None, si=None, customer="CUST-1"):
    from raven_ai_agent.api import truth_hierarchy as th

    monkeypatch.setattr(th, "resolve_document_name", lambda dt, n: "QTN-1")
    monkeypatch.setattr(th, "check_existing_so", lambda q: "SO-1")
    monkeypatch.setattr(th, "check_existing_dn", lambda so: dn)
    monkeypatch.setattr(th, "check_existing_si", lambda **k: si)
    w.add("Quotation", "QTN-1", grand_total=1, status="Ordered", docstatus=1, currency="USD", party_name="C",
          payment_schedule=[])
    w.add("Sales Order", "SO-1", grand_total=1, status="To Bill", docstatus=1, currency="USD",
          payment_terms_template=None, customer=customer)
    w.allow("Quotation", "read", "QTN-1")
    w.allow("Sales Order", "read", "SO-1")
    return th


def test_census_pipeline_validation_skips_an_unreadable_delivery_note(w, monkeypatch):
    """Mutant F2-h3: the Delivery Note refusal ignored."""
    th = _pipeline_world(w, monkeypatch, dn="DN-HIDDEN")
    w.add("Delivery Note", "DN-HIDDEN", grand_total=1, status="Completed", docstatus=1)
    out = _in_chat(lambda: th.validate_pipeline("QTN-1"))
    assert _refusal("Delivery Note") in out["issues"] and "delivery_note" not in out["documents"]
    assert ("Delivery Note", "DN-HIDDEN") not in w.loaded


def test_census_pipeline_validation_reads_no_unreadable_customer(w, monkeypatch):
    """Mutant F2-h4: the Customer refusal ignored before the CFDI fields."""
    th = _pipeline_world(w, monkeypatch, si="SI-1", customer="CUST-HIDDEN")
    w.add("Sales Invoice", "SI-1", grand_total=1, status="Unpaid", docstatus=1, currency="USD",
          mx_payment_option="PUE", mx_cfdi_use="G03")
    w.allow("Sales Invoice", "read", "SI-1")
    w.existing.add(("Customer", "CUST-HIDDEN"))
    cfdi = []
    monkeypatch.setattr(th, "resolve_mx_cfdi_fields", lambda **k: cfdi.append(k) or {})
    out = _in_chat(lambda: th.validate_pipeline("QTN-1"))
    assert _refusal("Customer") in out["issues"] and cfdi == []
    assert out["documents"]["sales_invoice"]["name"] == "SI-1"


def test_census_audit_findings_keep_only_readable_meetings(w):
    """Mutant F2-q7: the audit rows not filtered per meeting."""
    w.allow("Quality Meeting", "read")
    w.allow("Quality Meeting", "read", "QM-OK")
    w.existing.add(("Quality Meeting", "QM-HIDDEN"))
    w.db.sql.return_value = [{"meeting": "QM-OK", "minute": "visible"},
                             {"meeting": "QM-HIDDEN", "minute": "SECRET-MINUTE"}]
    out = _in_chat(lambda: _quality()._audit_findings())
    assert "visible" in out["message"] and "SECRET-MINUTE" not in out["message"]


def test_census_formulation_advisor_needs_ledger_read_even_with_batch_read(w):
    """Mutant F2-f7: the Stock Ledger Entry require dropped (the Batch
    require masked it)."""
    from raven_ai_agent.skills.formulation_advisor.skill import FormulationAdvisorSkill

    w.allow("Batch", "read")
    s = FormulationAdvisorSkill()
    s.advisor.frappe = w.frappe
    with pytest.raises(_cg().ChatRefused) as refused:
        _in_chat(lambda: s.advisor.get_warehouse_batches("WH"))
    assert str(refused.value) == _refusal("Stock Ledger Entry")
    assert w.frappe.get_all.call_args_list == [] and w.frappe.get_list.call_args_list == []


def test_census_formulation_advisor_lists_the_ledger_by_get_list(w):
    """Mutant F2-f8: the ledger listed through get_all."""
    from raven_ai_agent.skills.formulation_advisor.skill import FormulationAdvisorSkill

    w.allow("Batch", "read")
    w.allow("Stock Ledger Entry", "read")
    s = FormulationAdvisorSkill()
    s.advisor.frappe = w.frappe
    w.frappe.get_list.return_value = []
    assert _in_chat(lambda: s.advisor.get_warehouse_batches("WH")) == []
    assert [c.args[0] for c in w.frappe.get_list.call_args_list] == ["Stock Ledger Entry"]
    assert w.frappe.get_all.call_args_list == []


def test_census_followup_status_hides_an_unreadable_delivery_note(w, monkeypatch):
    """Mutant F2-s2: the order status listed every Delivery Note."""
    from raven_ai_agent.agents import sales_order_followup_agent as fu

    monkeypatch.setattr(fu, "resolve_document_name_safe", lambda dt, n: n, raising=False)
    w.add("Sales Order", "SO-1", docstatus=1, status="To Deliver", items=[], customer="C", delivery_status="",
          billing_status="", grand_total=1, delivery_date=None)
    w.allow("Sales Order", "read", "SO-1")
    w.existing.add(("Delivery Note", "DN-HIDDEN"))
    w.frappe.get_all.side_effect = lambda dt, **k: [SimpleNamespace(parent="DN-HIDDEN")] if dt == "Delivery Note Item" else []
    out = _in_chat(lambda: fu.SalesOrderFollowupAgent(AUTHOR).get_so_status("SO-1"))
    assert out["success"] is True and out["linked_documents"]["delivery_notes"] == []
