"""TASKS-493 A2 (VM3 major 2): the six BOM REST functions check the caller's
permission on every document they read or write, after the role check.

``api/bom_helpers``: ``validate_and_fix_bom`` (write on the BOM when it may
fix, read when it only checks), ``create_work_order_from_bom`` (read on the
BOM and on a production item the caller names, create on Work Order),
``diagnose_and_fix_work_order`` (read on the Work Order).
``agents/bom_creator_agent``: ``create_bom_from_template`` (read on the
template and the Item, create on BOM Creator), ``create_bom_from_tds`` (read
on the TDS and a named template, create on BOM Creator),
``create_bom_for_batch`` (read on the Batch AMB and a named packaging Item,
create on BOM Creator).

A missing document and a refused one get the same answer (the whole 403
body a web caller sees), and nothing is loaded or written. The fake Frappe
answers like Frappe: ``has_permission`` on a missing name throws "not found"
and queues it. DB-free, no network.
"""

import json
import types
from unittest.mock import MagicMock

import pytest

EXISTING = {
    ("BOM", "BOM-OK"),
    ("BOM", "BOM-READONLY"),
    ("BOM", "BOM-HIDDEN"),
    ("Work Order", "WO-OK"),
    ("Work Order", "WO-HIDDEN"),
    ("Item", "ITEM-OK"),
    ("Item", "ITEM-HIDDEN"),
    ("BOM Creator", "BC-OK"),
    ("BOM Creator", "BC-HIDDEN"),
    ("TDS Product Specification", "TDS-OK"),
    ("TDS Product Specification", "TDS-HIDDEN"),
    ("Batch AMB", "BATCH-OK"),
    ("Batch AMB", "BATCH-HIDDEN"),
}
READ = {k for k in EXISTING if not k[1].endswith("HIDDEN")}
WRITE = READ - {("BOM", "BOM-READONLY")}


@pytest.fixture()
def fk(monkeypatch):
    import sys

    import frappe

    if "frappe.utils" not in sys.modules:
        monkeypatch.setitem(sys.modules, "frappe.utils", MagicMock(name="frappe.utils"))
    local = types.SimpleNamespace(message_log=[], site="site.invalid")
    monkeypatch.setattr(frappe, "local", local, raising=False)
    state = {"create": True}

    def msgprint(msg, title=None, indicator=None, **kw):
        local.message_log.append(json.dumps({"message": msg, "title": title, "indicator": indicator}))

    def throw(msg, exc=Exception, **kw):
        msgprint(msg, indicator="red")
        raise exc(msg) if isinstance(exc, type) else exc

    def has_permission(doctype=None, ptype="read", doc=None, user=None, **kw):
        if doc is None:
            return state["create"] if ptype == "create" else True
        if (doctype, doc) not in EXISTING:
            throw(f"{doctype} {doc} not found", frappe.DoesNotExistError)
        if ptype == "read":
            return (doctype, doc) in READ
        if ptype == "write":
            return (doctype, doc) in WRITE
        return False

    monkeypatch.setattr(frappe, "msgprint", MagicMock(side_effect=msgprint), raising=False)
    monkeypatch.setattr(frappe, "throw", MagicMock(side_effect=throw), raising=False)
    monkeypatch.setattr(frappe, "has_permission", MagicMock(side_effect=has_permission), raising=False)
    monkeypatch.setattr(frappe, "get_roles", MagicMock(return_value=["AI Agent User"]), raising=False)
    writes = MagicMock(name="writes")
    for name in ("get_doc", "new_doc", "copy_doc"):
        monkeypatch.setattr(frappe, name, getattr(writes, name), raising=False)
    monkeypatch.setattr(frappe, "session", types.SimpleNamespace(user="agent-user-493"), raising=False)
    monkeypatch.setattr(frappe.db, "exists", writes.exists, raising=False)
    monkeypatch.setattr(frappe.db, "get_value", writes.get_value, raising=False)
    monkeypatch.setattr(frappe.db, "commit", writes.commit, raising=False)
    frappe._t493_state = state
    frappe._t493_writes = writes
    return frappe


def _body(fk, fn, *args):
    """What a web caller sees: the 403 (status, class, sentence, messages)."""
    fk.local.message_log = []
    fk._t493_writes.reset_mock()
    with pytest.raises(Exception) as info:
        fn(*args)
    exc = info.value
    return {
        "http_status": getattr(exc, "http_status_code", 500),
        "exc_type": type(exc).__name__,
        "exception": str(exc),
        "_server_messages": list(fk.local.message_log),
    }


def _fns():
    from raven_ai_agent.agents import bom_creator_agent as bc
    from raven_ai_agent.api import bom_helpers as bh

    return bh, bc


# (label, function name, args, slot of the name under test)
CASES = [
    ("validate_and_fix_bom fix", "validate_and_fix_bom", ["BOM-HIDDEN", True], 0),
    ("validate_and_fix_bom check", "validate_and_fix_bom", ["BOM-HIDDEN", False], 0),
    ("create_work_order_from_bom bom", "create_work_order_from_bom", ["BOM-HIDDEN", 1, None], 0),
    ("create_work_order_from_bom item", "create_work_order_from_bom", ["BOM-OK", 1, "ITEM-HIDDEN"], 2),
    ("diagnose_and_fix_work_order", "diagnose_and_fix_work_order", ["WO-HIDDEN"], 0),
    ("create_bom_from_template template", "create_bom_from_template", ["ITEM-OK", "BC-HIDDEN"], 1),
    ("create_bom_from_template item", "create_bom_from_template", ["ITEM-HIDDEN", "BC-OK"], 0),
    ("create_bom_from_tds tds", "create_bom_from_tds", ["TDS-HIDDEN", None], 0),
    ("create_bom_from_tds template", "create_bom_from_tds", ["TDS-OK", "BC-HIDDEN"], 1),
    ("create_bom_for_batch batch", "create_bom_for_batch", ["BATCH-HIDDEN", None], 0),
    (
        "create_bom_for_batch packaging",
        "create_bom_for_batch",
        ["BATCH-OK", json.dumps({"primary_packaging": "ITEM-HIDDEN"})],
        1,
    ),
]


def _fn(name):
    bh, bc = _fns()
    return getattr(bh, name, None) or getattr(bc, name)


@pytest.mark.parametrize("label,name,args,slot", CASES, ids=[c[0] for c in CASES])
def test_missing_and_refused_answer_alike_and_nothing_is_touched(fk, label, name, args, slot):
    fn = _fn(name)
    hidden = list(args)
    missing = list(args)
    if slot == 1 and isinstance(args[1], str) and args[1].startswith("{"):
        missing[1] = json.dumps({"primary_packaging": "NOPE-404"})
    else:
        missing[slot] = "NOPE-404"
    a = _body(fk, fn, *hidden)
    touched_a = fk._t493_writes.mock_calls
    b = _body(fk, fn, *missing)
    touched_b = fk._t493_writes.mock_calls
    assert a == b, (a, b)
    assert a["http_status"] == 403 and a["exc_type"] == "PermissionError"
    blob = json.dumps(a)
    assert "not found" not in blob and "NOPE-404" not in blob and "HIDDEN" not in blob
    assert touched_a == [] and touched_b == [], (touched_a, touched_b)


def test_fix_needs_write_check_needs_read(fk):
    bh, _ = _fns()
    with pytest.raises(fk.PermissionError) as info:
        bh.validate_and_fix_bom("BOM-READONLY", True)
    assert "change this BOM" in str(info.value)
    fk._t493_writes.reset_mock()
    out = bh.validate_and_fix_bom("BOM-READONLY", False)
    assert fk._t493_writes.get_doc.call_args.args == ("BOM", "BOM-READONLY")
    assert isinstance(out, dict)


@pytest.mark.parametrize(
    "fn_name,args",
    [
        ("create_work_order_from_bom", ["BOM-OK", 1, None]),
        ("create_bom_from_template", ["ITEM-OK", "BC-OK"]),
        ("create_bom_from_tds", ["TDS-OK", None]),
        ("create_bom_for_batch", ["BATCH-OK", None]),
    ],
)
def test_create_needs_create_permission(fk, fn_name, args):
    bh, bc = _fns()
    fn = getattr(bh, fn_name, None) or getattr(bc, fn_name)
    fk._t493_state["create"] = False
    fk._t493_writes.reset_mock()
    with pytest.raises(fk.PermissionError) as info:
        fn(*args)
    assert "permission to create" in str(info.value)
    assert fk._t493_writes.mock_calls == []


@pytest.mark.parametrize(
    "method,args",
    [
        ("create_bom_from_template", ["ITEM-OK", "BC-OK"]),
        ("create_bom_from_tds", ["TDS-OK", "BC-OK"]),
        ("create_bom_for_batch", ["BATCH-OK", None]),
    ],
)
def test_the_back_door_agent_needs_create_permission(fk, method, args):
    """handle_bom_request's agent checks create as the direct entries do."""
    _, bc = _fns()
    fk._t493_state["create"] = False
    fk._t493_writes.reset_mock()
    with pytest.raises(fk.PermissionError) as info:
        getattr(bc._CheckedBOMCreatorAgent(), method)(*args)
    assert "permission to create" in str(info.value)
    assert fk._t493_writes.mock_calls == []


def test_work_order_insert_runs_under_the_callers_permissions(fk):
    bh, _ = _fns()
    bom = MagicMock(docstatus=1, item="ITEM-OK", quantity=1, company="C")
    fk._t493_writes.get_doc.return_value = bom
    wo = MagicMock(name="wo")
    wo.name = "WO-NEW"
    fk._t493_writes.new_doc.return_value = wo
    out = bh.create_work_order_from_bom("BOM-OK", 2, "ITEM-OK")
    assert out["success"] is True
    assert wo.insert.call_args.kwargs == {}  # no ignore_permissions
    assert wo.insert.call_args.args == ()


@pytest.mark.parametrize(
    "fn_name,args,loaded",
    [
        ("diagnose_and_fix_work_order", ["WO-OK"], ("Work Order", "WO-OK")),
        ("create_bom_from_template", ["ITEM-OK", "BC-OK"], ("BOM Creator", "BC-OK")),
        ("create_bom_from_tds", ["TDS-OK", "BC-OK"], ("TDS Product Specification", "TDS-OK")),
        ("create_bom_for_batch", ["BATCH-OK", json.dumps({"primary_packaging": "ITEM-OK"})], ("Batch AMB", "BATCH-OK")),
    ],
)
def test_a_permitted_caller_reaches_the_body(fk, fn_name, args, loaded):
    bh, bc = _fns()
    fn = getattr(bh, fn_name, None) or getattr(bc, fn_name)
    fk._t493_writes.reset_mock()
    fn(*args)
    assert fk._t493_writes.get_doc.call_args_list[0].args == loaded


# --- the walk of the 109 non-guest whitelisted functions -------------------
@pytest.mark.parametrize(
    "message,hidden,missing",
    [
        ("create bom from tds tds-hidden", "tds-hidden", "nope-404"),
        ("validate bom creator BC-HIDDEN", "BC-HIDDEN", "NOPE-404"),
        ("submit bom creator BC-HIDDEN", "BC-HIDDEN", "NOPE-404"),
        ("create bom for batch LOTE-HIDDEN", "LOTE-HIDDEN", "LOTE-NOPE"),
    ],
)
def test_handle_bom_request_is_no_way_around_the_checks(fk, message, hidden, missing):
    """The natural-language REST entry runs each command with the same
    document check as its direct entry; missing and refused answer alike.
    (The entry lowercases the names it takes from the text for validate,
    submit and TDS; Frappe's name lookups ignore case.)"""
    extra = {("TDS Product Specification", "tds-hidden"), ("Batch AMB", "LOTE-HIDDEN"),
             ("BOM Creator", "bc-hidden")}
    EXISTING.update(extra)
    try:
        _, bc = _fns()
        a = _body(fk, bc.handle_bom_request, message)
        touched = fk._t493_writes.mock_calls
        b = _body(fk, bc.handle_bom_request, message.replace(hidden, missing))
        assert a == b, (a, b)
        assert a["http_status"] == 403
        assert touched == [] and fk._t493_writes.mock_calls == []
    finally:
        EXISTING.difference_update(extra)


def test_handle_bom_request_reaches_the_body_when_permitted(fk):
    _, bc = _fns()
    extra = {("BOM Creator", "bc-ok")}
    EXISTING.update(extra)
    READ.update(extra)
    try:
        fk._t493_writes.reset_mock()
        bc.handle_bom_request("validate bom creator BC-OK")
        assert fk._t493_writes.get_doc.call_args_list[0].args == ("BOM Creator", "bc-ok")
    finally:
        EXISTING.difference_update(extra)
        READ.difference_update(extra)


@pytest.mark.parametrize(
    "fn_name,args",
    [
        ("api_create_work_order_from_tds", ["ITEM-OK", 1, None]),
        ("api_create_work_orders_from_so_with_tds", ["SO-OK"]),
    ],
)
def test_tds_work_orders_need_create_permission(fk, fn_name, args):
    from raven_ai_agent.api import tds_resolver

    EXISTING.add(("Sales Order", "SO-OK"))
    READ.add(("Sales Order", "SO-OK"))
    try:
        fk._t493_state["create"] = False
        fk._t493_writes.reset_mock()
        with pytest.raises(fk.PermissionError) as info:
            getattr(tds_resolver, fn_name)(*args)
        assert "permission to create a Work Order" in str(info.value)
        assert fk._t493_writes.mock_calls == []
    finally:
        EXISTING.discard(("Sales Order", "SO-OK"))
        READ.discard(("Sales Order", "SO-OK"))


@pytest.mark.parametrize("flag", ["0", "false", "no", "", 0, False])
def test_an_http_false_flag_only_checks(fk, flag):
    """``auto_fix="0"`` over HTTP: the body does not change the BOM, so read
    is enough, and the body is told not to fix."""
    bh, _ = _fns()
    bom = MagicMock()
    bom.operations = [MagicMock(time_in_mins=0, workstation=None, operation="op")]
    fk._t493_writes.get_doc.return_value = bom
    out = bh.validate_and_fix_bom("BOM-READONLY", flag)
    assert out["fixes"] == [] and bom.save.call_count == 0


@pytest.mark.parametrize("flag", ["1", "true", "yes", 1, True])
def test_an_http_true_flag_needs_write(fk, flag):
    bh, _ = _fns()
    with pytest.raises(fk.PermissionError):
        bh.validate_and_fix_bom("BOM-READONLY", flag)
