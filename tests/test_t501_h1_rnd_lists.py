"""TASKS-501 H1: the R&D agent's list paths query with the author's
permissions (frappe.get_list), never frappe.get_all: the TDS list and
search, the formulation's BOM and TDS search, the R&D projects and the
ingredient search. An author with no Project / TDS read sees none.

DB-free (tests/conftest.py, tests/t501_fakes.py); get_all holds records the
author may not read, get_list (the author's view) holds none.
"""

import os
from types import SimpleNamespace

import pytest

from t501_fakes import AUTHOR, World

SECRET = dict(name="SECRET-REC-1", item_code="SECRET-CODE", item_name="Secret name", product_item="P",
              workflow_state="Secret state", tds_version="v9", tds_sequence=1, project_name="Secret R&D project",
              status="Secret status", percent_complete=42, item_group="Raw Materials", stock_uom="Kg",
              quantity=1, item="SECRET-CODE")


class Row(SimpleNamespace):
    def get(self, key, default=None):
        return getattr(self, key, default)


@pytest.fixture()
def w(monkeypatch):
    world = World(monkeypatch)
    world.frappe.get_all.return_value = [Row(**SECRET)]
    world.frappe.get_list.return_value = []
    # TASKS-501 I2: the lists first ask read on the doctype; granted here,
    # so these tests keep testing get_list against get_all
    for dt in ("TDS Product Specification", "Project", "Item", "BOM"):
        world.allow(dt, "read")
    monkeypatch.setattr(world.frappe, "get_value", lambda *a, **k: None, raising=False)
    meta = SimpleNamespace(fields=[SimpleNamespace(fieldname="item_code")])
    monkeypatch.setattr(world.frappe, "get_meta", lambda dt: meta, raising=False)
    return world


def _rnd():
    from raven_ai_agent.agents.rnd_agent import RnDAgent

    return RnDAgent(AUTHOR)


CALLS = {
    "tds_list": lambda a: a.get_tds_list(),
    "search_tds": lambda a: a.search_tds("SECRET"),
    "formulation": lambda a: a.get_formulation("SECRET"),
    "projects": lambda a: a.get_rnd_projects(),
    "ingredients": lambda a: a.search_ingredients("SECRET"),
}


@pytest.mark.parametrize("key", list(CALLS))
def test_an_author_without_read_sees_no_record(w, key):
    out = CALLS[key](_rnd())
    assert "SECRET-REC-1" not in str(out) and "SECRET-CODE" not in str(out)
    assert "SECRET-REC-1" not in str(out) and "Secret" not in str(out) and "42%" not in str(out)
    assert w.frappe.get_list.called and not w.frappe.get_all.called


def test_the_projects_command_lists_nothing_unreadable(w):
    out = _rnd().process_command("projects")
    assert "Secret R&D project" not in str(out) and not w.frappe.get_all.called


def test_no_get_all_left_in_the_agent():
    import raven_ai_agent.agents.rnd_agent as mod

    assert "frappe.get_all(" not in open(os.path.join(os.path.dirname(mod.__file__), "rnd_agent.py")).read()
