"""TASKS-493 A1 (VM3 major 1): the seven chat-path log lines VM3 named carry
no user or exception text, and the Sales Invoice failure reply carries no
exception text or traceback (the fixed bilingual sentence with a ref).

The lines: the web-search line (``api/context_builder.py``), the quotation
handler's update and supplier-address lines (``api/handlers/quotation.py``),
the delivery auto-submit line (``api/workflows.py``), and the follow-up
agent's header-save, smart-validation and SI-failure lines
(``agents/sales_order_followup_agent.py``). Checked with the A1 allowlist
detector (``t493_log_allowlist``) on the lines that carry each anchor, and
the SI failure by running it with a stub ``frappe`` (no site, no network).
"""

import ast
import os

import pytest

import t493_log_allowlist as allow

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "raven_ai_agent")
MARK = "QUESTION-MARK-49301 Proveedor Inventado"

SITES = [
    ("api/context_builder.py", "Web search"),
    ("api/handlers/quotation.py", "Update quotation"),
    ("api/handlers/quotation.py", "Searching address"),
    ("api/workflows.py", "Auto-submit failed"),
    ("agents/sales_order_followup_agent.py", "Header save failed"),
    ("agents/sales_order_followup_agent.py", "Smart validation warnings"),
    ("agents/sales_order_followup_agent.py", "Error creating SI"),
]


def _calls_with(rel, anchor):
    path = os.path.join(PKG, rel)
    src = open(path, encoding="utf-8").read()
    tree = ast.parse(src, path)
    hits = []
    for node in ast.walk(tree):
        if allow.classify(node) and anchor in ast.unparse(node):
            hits.append(node)
    return tree, hits


@pytest.mark.parametrize("rel,anchor", SITES)
def test_named_line_is_built_from_safe_forms(rel, anchor):
    tree, hits = _calls_with(rel, anchor)
    assert hits, f"{rel}: no log call with {anchor!r}"
    bad = []
    for node in hits:
        bad += allow.findings(rel, ast.Module(body=[ast.Expr(node)], type_ignores=[]))
    assert bad == []


# --- the Sales Invoice failure, run ----------------------------------------
@pytest.fixture()
def run(monkeypatch):
    import frappe

    from raven_ai_agent.agents import sales_order_followup_agent as so_mod
    from raven_ai_agent.api import ai_settings, error_rows

    lines, rows = [], []

    class _Log:
        handlers, filters = [], []

        def __getattr__(self, level):
            return lambda msg, *a, **kw: lines.append((level, str(msg), a, kw))

    monkeypatch.setattr(so_mod, "app_logger", lambda *a, **kw: _Log())
    monkeypatch.setattr(ai_settings, "new_ref", lambda: "ref493a1")
    monkeypatch.setattr(error_rows, "_insert_row", lambda row, defer: rows.append(row))
    monkeypatch.setattr(frappe, "db", object(), raising=False)

    def get_doc(*a, **kw):
        raise RuntimeError(f"boom {MARK}")

    monkeypatch.setattr(frappe, "get_doc", get_doc, raising=False)
    # TASKS-501 A4: the invoice asks read on the order first; the author holds it here
    from raven_ai_agent.api import chat_guard

    monkeypatch.setattr(chat_guard, "may", lambda *a, **k: True)
    agent = so_mod.SalesOrderFollowupAgent.__new__(so_mod.SalesOrderFollowupAgent)
    agent.user, agent.site_name = "agent-user-493", "site.invalid"
    monkeypatch.setattr(agent, "_find_sales_order_intelligent", lambda n: n)
    out = agent.create_sales_invoice("SO-49301")
    return out, lines, rows


def test_si_failure_reply_is_the_fixed_sentence(run):
    out, _, _ = run
    assert out["success"] is False
    err = out["error"]
    assert MARK not in err and "boom" not in err
    assert "Traceback" not in err and "Details" not in err
    assert "ref `ref493a1`" in err
    assert "Sales Invoice could not be created" in err
    assert "No se pudo crear la factura de venta" in err


def test_si_failure_log_line_is_class_only(run):
    _, lines, _ = run
    assert lines, "the failure is logged"
    for level, msg, a, kw in lines:
        assert MARK not in msg and "boom" not in msg
        assert "Traceback" not in msg
        assert not kw.get("exc_info")
    assert any("RuntimeError" in m and "ref493a1" in m for _, m, _, _ in lines)


def test_si_failure_writes_one_row_without_text(run):
    _, _, rows = run
    assert len(rows) == 1
    row = rows[0]
    assert row["doctype"] == "Error Log"
    assert "ref493a1" in row["method"]
    assert (row["reference_doctype"], row["reference_name"]) == ("Sales Order", "SO-49301")
    assert "RuntimeError" in row["error"]
    blob = repr(row)
    assert MARK not in blob and "boom" not in blob
