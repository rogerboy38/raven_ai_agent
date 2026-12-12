"""TASKS-511 F4: the BOM Creator agent saves, submits and inserts with
Frappe's own permission check in force (no ``flags.ignore_permissions``), so
the per-document User Permissions of the session user (the chat author) apply
on top of the agent's DocType-level checks. The two dead methods
(``add_wrapper``, ``add_items_to_bom``) are gone.

DB-free (tests/conftest.py fake frappe); every document is a recording fake.
"""

import ast
import inspect
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


class Doc(SimpleNamespace):
    """A recording document: what ``flags.ignore_permissions`` was at each
    save / submit / insert."""

    def __init__(self, **kw):
        super().__init__(flags=SimpleNamespace(), seen=[], items=[], docstatus=0, name="NEW-1", **kw)

    def _rec(self, action, kwargs):
        # the flag, or (TASKS-511 F4, surviving mutant m5) the keyword form
        # ``insert(ignore_permissions=True)`` / ``save(ignore_permissions=True)``
        self.seen.append((action, getattr(self.flags, "ignore_permissions", None)
                          or kwargs.get("ignore_permissions")))
        return self

    def save(self, *a, **k):
        return self._rec("save", k)

    def submit(self, *a, **k):
        return self._rec("submit", k)

    def insert(self, *a, **k):
        return self._rec("insert", k)

    def append(self, table, row):
        self.items.append(SimpleNamespace(**row))


@pytest.fixture()
def fk(monkeypatch):
    import frappe

    monkeypatch.setattr(frappe, "local", SimpleNamespace(site="site.invalid"), raising=False)
    db = MagicMock(name="db")
    monkeypatch.setattr(frappe, "db", db, raising=False)
    monkeypatch.setattr(frappe, "get_all", MagicMock(return_value=[]), raising=False)
    monkeypatch.setattr(frappe.session, "user", "author@example.invalid", raising=False)
    return frappe


def _agent():
    from raven_ai_agent.agents.bom_creator_agent import BOMCreatorAgent

    return BOMCreatorAgent()


def test_the_template_copy_is_saved_with_frappes_check(fk, monkeypatch):
    copy = Doc()
    monkeypatch.setattr(fk, "get_doc", MagicMock(return_value=Doc()), raising=False)
    monkeypatch.setattr(fk, "copy_doc", MagicMock(return_value=copy), raising=False)
    out = _agent().create_bom_from_template("ITEM-1", "BC-T")
    assert out["success"] is True and copy.seen == [("save", None)]


def test_the_submit_runs_with_frappes_check(fk, monkeypatch):
    bc = Doc(item_code="ITEM-1")
    monkeypatch.setattr(fk, "get_doc", MagicMock(return_value=bc), raising=False)
    out = _agent().submit_bom_creator("BC-1")
    assert out["success"] is True and bc.seen == [("submit", None)]


def test_the_batch_bom_creator_is_inserted_with_frappes_check(fk, monkeypatch):
    new = Doc()
    batch = SimpleNamespace(item_to_manufacture="ITEM-1", planned_qty=10, company="CO")
    item = SimpleNamespace(stock_uom="Kg", item_name="Item one")
    monkeypatch.setattr(fk, "get_doc", MagicMock(side_effect=lambda dt, n=None: batch if dt == "Batch AMB" else item),
                        raising=False)
    monkeypatch.setattr(fk, "new_doc", MagicMock(return_value=new), raising=False)
    fk.db.get_value = MagicMock(return_value=None)
    fk.db.exists = MagicMock(return_value=False)
    out = _agent().create_bom_for_batch("LOTE-1", {"include_packaging": False})
    assert out["success"] is True and new.seen == [("insert", None)]


def test_no_ignore_permissions_flag_is_set_anywhere_in_the_agent():
    from raven_ai_agent.agents import bom_creator_agent

    tree = ast.parse(inspect.getsource(bom_creator_agent))
    set_flags = [n for n in ast.walk(tree) if isinstance(n, ast.Assign)
                 and any(isinstance(t, ast.Attribute) and t.attr == "ignore_permissions" for t in n.targets)]
    assert set_flags == []


def test_the_two_dead_methods_are_gone():
    from raven_ai_agent.agents.bom_creator_agent import BOMCreatorAgent

    assert not hasattr(BOMCreatorAgent, "add_wrapper")
    assert not hasattr(BOMCreatorAgent, "add_items_to_bom")
