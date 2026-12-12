"""TASKS-511 F6: the BOM, serial and Server Script readers of the BOM skill
ask the author's read right on the DocType they show before any read, and
list names through ``get_list`` (or a per-row check after a join).

One refusal test per reader: ``bom health``, ``bom status``, ``bom issues``,
``bom lots`` (and its two Batch AMB helpers), ``serial health``,
``serial batch`` and the Server Script hazards list.

DB-free (tests/conftest.py, tests/t501_fakes.py).
"""

from types import SimpleNamespace

import pytest

from t501_fakes import AUTHOR, World


@pytest.fixture()
def w(monkeypatch):
    world = World(monkeypatch)
    import frappe

    monkeypatch.setattr(frappe, "conf", SimpleNamespace(get=lambda *a, **k: None), raising=False)
    return world


def _cg():
    from raven_ai_agent.api import chat_guard

    return chat_guard


def _skill():
    from raven_ai_agent.skills.bom_agent.skill import BOMAgentSkill

    return BOMAgentSkill()


def _chat(text):
    with _cg().chat_scope(AUTHOR, "CH-1", "r"):
        return _skill().handle(text)["response"]


def _no_read(w):
    return (w.db.count.call_args_list == [] and w.db.sql.call_args_list == []
            and w.frappe.get_list.call_args_list == [] and w.frappe.get_all.call_args_list == [])


@pytest.mark.parametrize("text,doctype", [
    ("bom health", "BOM"),
    ("bom status ITEM-1", "BOM"),
    ("bom issues", "BOM"),
    ("bom lots 0227", "Batch"),
    ("serial health", "Serial No"),
    ("serial batch LOTE-1", "Serial No"),
])
def test_each_reader_refuses_before_any_read(w, text, doctype):
    out = _chat(text)
    assert out == "🚫 " + _cg().sentence(doctype, "read")
    assert _no_read(w)
    assert all(c[3] == AUTHOR for c in w.checks)


def test_server_script_hazards_refuse_before_the_list(w):
    with _cg().chat_scope(AUTHOR, "CH-1", "r"):
        lines = _skill()._server_script_hazards()
    assert lines == [f"- Server Scripts: {_cg().sentence('Server Script', 'read')}"]
    assert _no_read(w)


def test_server_script_hazards_list_only_readable_scripts(w):
    w.allow("Server Script", "read")
    w.frappe.get_list.return_value = [{"name": "SS-1", "script_type": "API", "reference_doctype": None,
                                       "script": "import os\n"}]
    with _cg().chat_scope(AUTHOR, "CH-1", "r"):
        lines = _skill()._server_script_hazards()
    assert "SS-1" in "\n".join(lines) and w.frappe.get_all.call_args_list == []
    assert w.frappe.get_list.call_args.args[0] == "Server Script"


@pytest.mark.parametrize("helper,empty", [("_amb_lots_by_product", []), ("_amb_goldens", {})])
def test_the_batch_amb_helpers_read_nothing_without_the_right(w, helper, empty):
    w.db.exists.side_effect = lambda *a, **k: True
    arg = "0227" if helper == "_amb_lots_by_product" else ["B-1"]
    with _cg().chat_scope(AUTHOR, "CH-1", "r"):
        assert getattr(_skill(), helper)(arg) == empty
    assert w.frappe.get_list.call_args_list == [] and w.frappe.get_all.call_args_list == []


def test_bom_lots_with_batch_read_only_lists_batches_by_get_list(w):
    w.allow("Batch", "read")
    w.db.exists.side_effect = lambda *a, **k: True
    row = SimpleNamespace(name="0227001251", batch_qty=1, item="0227")
    w.frappe.get_list.return_value = [row]
    out = _chat("bom lots 0227")
    assert "0227001251" in out and w.frappe.get_all.call_args_list == []
    assert [c.args[0] for c in w.frappe.get_list.call_args_list] == ["Batch"]


def test_bom_status_lists_by_get_list(w):
    w.allow("BOM", "read")
    w.frappe.get_list.return_value = [SimpleNamespace(name="BOM-1", is_active=1, is_default=1, docstatus=1,
                                                      total_cost=9)]
    out = _chat("bom status ITEM-1")
    assert "BOM-1" in out and w.frappe.get_all.call_args_list == []


def test_serial_batch_lists_by_get_list(w):
    w.allow("Serial No", "read")
    w.frappe.get_list.return_value = [SimpleNamespace(name="SN-1", status="Active")]
    out = _chat("serial batch LOTE-1")
    assert "SN-1" in out and w.frappe.get_all.call_args_list == []


def test_bom_health_shows_no_unreadable_work_order_or_parts(w):
    w.allow("BOM", "read")
    w.allow("Work Order", "read")
    w.allow("Work Order", "read", "WO-OK")
    w.existing.add(("Work Order", "WO-HIDDEN"))
    w.db.exists.side_effect = lambda *a, **k: True
    w.db.sql.side_effect = lambda q, *a, **k: ([("WO-OK", "BOM-X", 0), ("WO-HIDDEN", "BOM-Y", 0)]
                                               if "tabWork Order" in q else [])
    out = _chat("bom health")
    assert "WO-OK" in out and "WO-HIDDEN" not in out
    assert _cg().sentence("BOM Creator", "read") in out
    assert _cg().sentence("Server Script", "read") in out


def test_bom_health_without_work_order_read_runs_no_work_order_query(w):
    w.allow("BOM", "read")
    w.db.exists.side_effect = lambda *a, **k: True
    out = _chat("bom health")
    assert _cg().sentence("Work Order", "read") in out
    assert not [c for c in w.db.sql.call_args_list if "tabWork Order" in str(c.args[0])]


def test_bom_issues_counts_defaults_over_readable_boms(w):
    w.allow("BOM", "read")
    w.frappe.get_list.side_effect = lambda dt, **k: (["I-1", "I-1", "I-2"] if k.get("filters", {}).get("docstatus") == 1
                                                     else [])
    out = _chat("bom issues")
    assert "**I-1** has 2 default BOMs" in out and "I-2" not in out
    assert w.db.sql.call_args_list == [] and w.frappe.get_all.call_args_list == []


# ------------------------------------------- surviving mutants (TASKS-511) --

def test_bom_health_shows_no_unreadable_self_referencing_bom(w):
    """Mutant F6-m7: the self-referencing rows not filtered per BOM."""
    w.allow("BOM", "read")
    w.allow("BOM", "read", "BOM-OK")
    w.existing.add(("BOM", "BOM-HIDDEN"))
    w.db.exists.side_effect = lambda *a, **k: True
    w.db.sql.side_effect = lambda q, *a, **k: ([("BOM-OK",), ("BOM-HIDDEN",)] if "tabBOM Item" in q else [])
    out = _chat("bom health")
    assert "BOM-OK" in out and "BOM-HIDDEN" not in out


def test_bom_lots_with_batch_amb_read_only_never_lists_batches(w):
    """Mutant F6-m21: with Batch AMB read but no Batch read and no AMB lot,
    the Batch fallback refuses before its list."""
    w.allow("Batch AMB", "read")
    w.db.exists.side_effect = lambda *a, **k: True
    w.frappe.get_list.return_value = []
    out = _chat("bom lots 0227")
    assert out == "🚫 " + _cg().sentence("Batch", "read")
    assert [c.args[0] for c in w.frappe.get_list.call_args_list] == ["Batch AMB"]
    assert w.frappe.get_all.call_args_list == []


def test_the_golden_link_lookup_lists_by_get_list(w):
    """Mutant F6-m27: the link-field lookup through get_all."""
    w.allow("Batch AMB", "read")
    w.db.exists.side_effect = lambda *a, **k: True
    w.frappe.get_list.side_effect = lambda dt, **k: (
        [{"batch": "B-1", "custom_golden_number": "0227001251"}] if "batch" in k.get("filters", {}) else [])
    with _cg().chat_scope(AUTHOR, "CH-1", "r"):
        assert _skill()._amb_goldens(["B-1"]) == {"B-1": "0227001251"}
    assert w.frappe.get_all.call_args_list == []


def test_bom_issues_old_drafts_are_older_than_90_days(w, monkeypatch):
    """Mutant F6-m15 (meaning, not access): the cutoff is 90 days back."""
    import frappe

    w.allow("BOM", "read")
    monkeypatch.setattr(frappe, "utils", SimpleNamespace(nowdate=lambda: "TODAY",
                                                         add_days=lambda d, n: f"{d}{n:+d}"), raising=False)
    _chat("bom issues")
    drafts = [c for c in w.frappe.get_list.call_args_list if c.kwargs.get("filters", {}).get("docstatus") == 0]
    assert drafts and drafts[0].kwargs["filters"]["modified"] == ["<", "TODAY-90"]
