"""TASKS-490 review 6 (VM3 479 m2, the rest of the open list): every
whitelisted function that takes a document name from the caller asks
``agent_role.may`` on it after the role check, so a missing name and a
refused one answer alike, and nothing past the check runs.

Uses the fake of tests/test_t475d_r3_same_answer.py (through the ``fx``
fixture of test_t490_a9_479m2_same_answer.py): a missing name throws "not
found" from has_permission and queues it, as Frappe does; ``get_doc`` fails
the test if the body loads anything. DB-free; no network.
"""

import importlib
import json

import pytest
from test_t475d_r3_same_answer import fl  # noqa: F401
from test_t490_a9_479m2_same_answer import _alike, fx  # noqa: F401

import test_t475d_r3_same_answer as base

HIDDEN = {
    ("Quotation", "Q-HIDDEN"),
    ("BOM", "BOM-HIDDEN"),
    ("Work Order", "WO-HIDDEN"),
    ("Item", "ITEM-HIDDEN"),
    ("Sales Order", "SO-HIDDEN"),
    ("BOM Creator", "BC-HIDDEN"),
    ("Customer", "CUST-HIDDEN"),
    ("Opportunity", "OPP-HIDDEN"),
    ("Lead", "LEAD-HIDDEN"),
    ("Contact", "CON-HIDDEN"),
}


@pytest.fixture()
def fz(fx, monkeypatch):  # noqa: F811
    monkeypatch.setattr(base, "EXISTING", base.EXISTING | HIDDEN)
    return fx


def _f(module, name):
    return getattr(importlib.import_module(f"raven_ai_agent.{module}"), name)


# (id, module, function, call(name), doctype, hidden name)
CASES = [
    (
        "wf-complete",
        "api.workflows",
        "api_complete_workflow",
        lambda f, n: f(n),
        "Quotation",
        "Q-HIDDEN",
    ),
    (
        "wf-complete-dry",
        "api.workflows",
        "api_complete_workflow",
        lambda f, n: f(n, "1"),
        "Quotation",
        "Q-HIDDEN",
    ),
    (
        "wf-batch",
        "api.workflows",
        "api_batch_migrate",
        lambda f, n: f(json.dumps([n])),
        "Quotation",
        "Q-HIDDEN",
    ),
    (
        "wf-validate-bom",
        "api.workflows",
        "api_validate_bom",
        lambda f, n: f(n),
        "BOM",
        "BOM-HIDDEN",
    ),
    (
        "wf-check-bom",
        "api.workflows",
        "api_validate_bom",
        lambda f, n: f(n, False),
        "BOM",
        "BOM-HIDDEN",
    ),
    (
        "wf-create-wo",
        "api.workflows",
        "api_create_work_order",
        lambda f, n: f(n),
        "BOM",
        "BOM-HIDDEN",
    ),
    (
        "wf-diagnose-wo",
        "api.workflows",
        "api_diagnose_work_order",
        lambda f, n: f(n),
        "Work Order",
        "WO-HIDDEN",
    ),
    (
        "v2-complete",
        "api.raven_v2_functions",
        "complete_workflow_to_invoice",
        lambda f, n: f(n),
        "Quotation",
        "Q-HIDDEN",
    ),
    (
        "v2-tds",
        "api.raven_v2_functions",
        "resolve_tds_bom",
        lambda f, n: f(n),
        "Item",
        "ITEM-HIDDEN",
    ),
    (
        "tds-resolve",
        "api.tds_resolver",
        "api_resolve_tds_bom",
        lambda f, n: f(n),
        "Item",
        "ITEM-HIDDEN",
    ),
    (
        "tds-wo",
        "api.tds_resolver",
        "api_create_work_order_from_tds",
        lambda f, n: f(n, 1),
        "Item",
        "ITEM-HIDDEN",
    ),
    (
        "tds-so",
        "api.tds_resolver",
        "api_create_work_orders_from_so_with_tds",
        lambda f, n: f(n),
        "Sales Order",
        "SO-HIDDEN",
    ),
    (
        "sync-one",
        "api.batch_sync",
        "single_sync_so",
        lambda f, n: f(n),
        "Sales Order",
        "SO-HIDDEN",
    ),
    (
        "sync-batch",
        "api.batch_sync",
        "batch_sync_so",
        lambda f, n: f(json.dumps([n])),
        "Sales Order",
        "SO-HIDDEN",
    ),
    (
        "export-bom",
        "utils.bom_migration",
        "export_bom",
        lambda f, n: f(n),
        "BOM Creator",
        "BC-HIDDEN",
    ),
    (
        "fix-item",
        "api.bom_fixer",
        "api_check_and_fix_item",
        lambda f, n: f(n),
        "Item",
        "ITEM-HIDDEN",
    ),
    (
        "fix-items",
        "api.bom_fixer",
        "api_fix_multiple_items",
        lambda f, n: f(json.dumps([n]), True),
        "Item",
        "ITEM-HIDDEN",
    ),
    (
        "customer-account",
        "api.account_utils",
        "discover_customer_account",
        lambda f, n: f(n, "CO-1"),
        "Customer",
        "CUST-HIDDEN",
    ),
    (
        "crm-amount",
        "skills.crm_agent.tools.opportunities",
        "set_amount",
        lambda f, n: f(n, 1),
        "Opportunity",
        "OPP-HIDDEN",
    ),
    (
        "crm-stage",
        "skills.crm_agent.tools.opportunities",
        "move_stage",
        lambda f, n: f(n, "Won"),
        "Opportunity",
        "OPP-HIDDEN",
    ),
    (
        "crm-update-lead",
        "skills.crm_agent.tools.leads",
        "update_lead",
        lambda f, n: f(n),
        "Lead",
        "LEAD-HIDDEN",
    ),
    (
        "crm-qualify",
        "skills.crm_agent.tools.leads",
        "qualify_lead",
        lambda f, n: f(n),
        "Lead",
        "LEAD-HIDDEN",
    ),
    (
        "crm-convert",
        "skills.crm_agent.tools.leads",
        "convert_lead_to_opportunity",
        lambda f, n: f(n),
        "Lead",
        "LEAD-HIDDEN",
    ),
    (
        "crm-enrich",
        "skills.crm_agent.tools.contacts",
        "enrich_contact",
        lambda f, n: f(n),
        "Contact",
        "CON-HIDDEN",
    ),
    (
        "crm-note",
        "skills.crm_agent.tools.activities",
        "add_note",
        lambda f, n: f("Opportunity", n, "c"),
        "Opportunity",
        "OPP-HIDDEN",
    ),
    (
        "crm-todo",
        "skills.crm_agent.tools.activities",
        "create_todo",
        lambda f, n: f("d", "Opportunity", n),
        "Opportunity",
        "OPP-HIDDEN",
    ),
    (
        "crm-event",
        "skills.crm_agent.tools.activities",
        "schedule_event",
        lambda f, n: f("s", "2026-12-01 10:00", None, "Opportunity", n),
        "Opportunity",
        "OPP-HIDDEN",
    ),
    (
        "crm-log",
        "skills.crm_agent.tools.communications",
        "log_communication",
        lambda f, n: f("Opportunity", n, "c"),
        "Opportunity",
        "OPP-HIDDEN",
    ),
    (
        "crm-mail",
        "skills.crm_agent.tools.communications",
        "send_email",
        lambda f, n: f("x@example.invalid", "s", "c", "Opportunity", n),
        "Opportunity",
        "OPP-HIDDEN",
    ),
]


@pytest.mark.parametrize(
    "module,name,call,doctype,hidden", [c[1:] for c in CASES], ids=[c[0] for c in CASES]
)
def test_missing_and_refused_alike(fz, module, name, call, doctype, hidden):
    f = _f(module, name)
    answer = _alike(fz, lambda n: call(f, n), hidden)
    blob = json.dumps(answer, default=str)
    # the answer is the refusal sentence for that DocType, never the body
    assert "permission" in blob and doctype in blob, blob
    assert "loaded" not in blob and "AssertionError" not in blob, blob
    asked = [
        (c.kwargs.get("doctype", c.args[0] if c.args else None), c.kwargs.get("doc"))
        for c in fz.has_permission.call_args_list
    ]
    assert (doctype, hidden) in asked and (doctype, "NOPE-404") in asked


def test_the_helper_answers_none_when_allowed(fz):
    from raven_ai_agent.api import agent_role

    assert agent_role.refusal("Sales Order", "SO-1", "read") is None
    assert "Sales Order" in agent_role.refusal("Sales Order", "SO-HIDDEN", "read")
    assert "submit" in agent_role.refusal("Sales Order", "SO-1", "submit")


@pytest.mark.parametrize(
    "module,name",
    [
        ("api.workflows", "api_complete_workflow"),
        ("api.raven_v2_functions", "complete_workflow_to_invoice"),
    ],
)
def test_a_run_asks_submit_and_a_dry_run_asks_read(fz, monkeypatch, module, name):
    # Q-READABLE may be read and written, not submitted (the fake allows
    # read/write only).
    monkeypatch.setattr(base, "EXISTING", base.EXISTING | {("Quotation", "Q-READABLE")})
    monkeypatch.setattr(base, "ALLOWED", base.ALLOWED | {("Quotation", "Q-READABLE")})
    f = _f(module, name)
    fz.local.message_log = []
    try:
        run = json.dumps(f("Q-READABLE"), default=str)
    except Exception as exc:
        run = str(exc)
    assert "submit" in run and "Quotation" in run
    asked = [
        c.kwargs.get("ptype", c.args[1] if len(c.args) > 1 else None)
        for c in fz.has_permission.call_args_list
    ]
    assert asked[-1] == "submit"
    fz.has_permission.reset_mock()
    try:
        f("Q-READABLE", "1")
    except Exception:
        pass  # the body, past the check
    asked = [
        c.kwargs.get("ptype", c.args[1] if len(c.args) > 1 else None)
        for c in fz.has_permission.call_args_list
    ]
    assert asked and asked[0] == "read"


# --- second read of d8923775..fc674d53: three surviving mutants ----------
def test_customer_account_also_asks_the_named_company(fz, monkeypatch):
    # The Customer may be read; the Company is hidden or missing: refused
    # alike, by the Company check.
    monkeypatch.setattr(
        base,
        "EXISTING",
        base.EXISTING | {("Customer", "CUST-OK"), ("Company", "CO-HIDDEN")},
    )
    monkeypatch.setattr(base, "ALLOWED", base.ALLOWED | {("Customer", "CUST-OK")})
    f = _f("api.account_utils", "discover_customer_account")
    answer = _alike(fz, lambda n: f("CUST-OK", n), "CO-HIDDEN")
    blob = json.dumps(answer, default=str)
    assert "permission" in blob and "Company" in blob, blob


@pytest.fixture()
def read_only_item(fz, monkeypatch):
    """ITEM-RO may be read, not written."""
    monkeypatch.setattr(base, "EXISTING", base.EXISTING | {("Item", "ITEM-RO")})
    inner = fz.has_permission.side_effect

    def has_permission(doctype=None, ptype="read", doc=None, **kw):
        if (doctype, doc) == ("Item", "ITEM-RO"):
            return ptype == "read"
        return inner(doctype, ptype, doc, **kw)

    fz.has_permission.side_effect = has_permission
    return fz


def _ptypes_asked(fz, doc):
    return [
        c.kwargs.get("ptype", c.args[1] if len(c.args) > 1 else None)
        for c in fz.has_permission.call_args_list
        if c.kwargs.get("doc") == doc
    ]


@pytest.mark.parametrize("auto_fix", [1, "1", True, "true"])
@pytest.mark.parametrize(
    "name,call",
    [
        ("api_check_and_fix_item", lambda f, a: f("ITEM-RO", a)),
        ("api_fix_multiple_items", lambda f, a: f(json.dumps(["ITEM-RO"]), a)),
    ],
)
def test_a_fix_needs_write_on_the_item(read_only_item, name, call, auto_fix):
    f = _f("api.bom_fixer", name)
    read_only_item.local.message_log = []
    try:
        out = json.dumps(call(f, auto_fix), default=str)
    except Exception as exc:
        out = str(exc)
    assert "change this Item" in out, out
    assert _ptypes_asked(read_only_item, "ITEM-RO") == ["write"]


@pytest.mark.parametrize("auto_fix", [0, "0", False])
def test_a_check_needs_read_only(read_only_item, auto_fix):
    f = _f("api.bom_fixer", "api_check_and_fix_item")
    try:
        out = json.dumps(f("ITEM-RO", auto_fix), default=str)
    except Exception as exc:
        out = str(exc)
    assert "permission" not in out
    assert _ptypes_asked(read_only_item, "ITEM-RO") == ["read"]


def test_batch_sync_checks_every_name_not_only_the_first(fz):
    # SO-1 may be written; the second name is hidden or missing: refused
    # alike before any sync.
    f = _f("api.batch_sync", "batch_sync_so")
    answer = _alike(fz, lambda n: f(json.dumps(["SO-1", n])), "SO-HIDDEN")
    blob = json.dumps(answer, default=str)
    assert "permission" in blob and "Sales Order" in blob, blob
    assert "ImportError" not in blob and "loaded" not in blob, blob
