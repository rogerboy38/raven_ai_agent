"""TASKS-501 I2: Frappe's get_list returns rows the user may only *select*
(the Desk User role gives select on Item and other doctypes), so the R&D
agent's lists ask read:
- read on the doctype before any list query (else the one refusal);
- read on each row shown;
- stock only with read on Bin, through get_list on Bin (no raw SQL on
  tabBin).
This covers the ingredient search, the TDS list, the TDS search and the
R&D projects. The formulation BOM/TDS lookups end in a checked load (G5).

DB-free (tests/conftest.py, tests/t501_fakes.py); no network.
"""

from types import SimpleNamespace

import pytest

from t501_fakes import AUTHOR, World


class Row(SimpleNamespace):
    def get(self, key, default=None):
        return getattr(self, key, default)


ROW = dict(item_code="RM-1", item_name="Hidden ingredient", item_group="Raw Materials", stock_uom="Kg",
           name="REC-1", workflow_state="Hidden state", tds_version="v1", tds_sequence=1, product_item="P",
           project_name="Hidden R&D project", status="Open", percent_complete=5)


@pytest.fixture()
def w(monkeypatch):
    world = World(monkeypatch)

    def get_list(doctype, *a, **k):
        if doctype == "Bin":
            return [Row(actual_qty=7.5), Row(actual_qty=2.5)]
        return [Row(**ROW)]

    world.frappe.get_list.side_effect = get_list
    return world


def _rnd():
    from raven_ai_agent.agents.rnd_agent import RnDAgent

    return RnDAgent(AUTHOR)


def _cg():
    from raven_ai_agent.api import chat_guard

    return chat_guard


CALLS = {  # doctype, call, the row key the read is asked on
    "ingredients": ("Item", lambda a: a.search_ingredients("RM"), "RM-1"),
    "tds_list": ("TDS Product Specification", lambda a: a.get_tds_list(), "REC-1"),
    "search_tds": ("TDS Product Specification", lambda a: a.search_tds("REC"), "REC-1"),
    "projects": ("Project", lambda a: a.get_rnd_projects(), "REC-1"),
}


@pytest.mark.parametrize("key", list(CALLS))
def test_no_read_on_the_doctype_refuses_before_any_query(w, key):
    doctype, call, _row = CALLS[key]
    out = call(_rnd())
    assert out == {"success": False, "error": _cg().sentence(doctype, "read")}
    assert not w.frappe.get_list.called and not w.db.sql.called


@pytest.mark.parametrize("key", list(CALLS))
def test_a_row_the_author_may_only_select_is_not_shown(w, key):
    doctype, call, _row = CALLS[key]
    w.allow(doctype, "read")
    out = call(_rnd())
    assert out["success"] is True and out["count"] == 0 and "Hidden" not in str(out)


@pytest.mark.parametrize("key", list(CALLS))
def test_a_readable_row_is_shown(w, key):
    doctype, call, row = CALLS[key]
    w.allow(doctype, "read")
    w.allow(doctype, "read", row)
    assert call(_rnd())["count"] == 1


def test_stock_needs_read_on_bin_and_is_read_through_get_list(w):
    w.allow("Item", "read")
    w.allow("Item", "read", "RM-1")
    out = _rnd().search_ingredients("RM")
    assert out["ingredients"][0]["stock_qty"] == "not readable by you / sin permiso de lectura"
    assert not [c for c in w.frappe.get_list.call_args_list if c.args and c.args[0] == "Bin"]
    w.allow("Bin", "read")
    assert _rnd().search_ingredients("RM")["ingredients"][0]["stock_qty"] == 10.0
    assert not w.db.sql.called
