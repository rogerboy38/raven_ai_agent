"""TASKS-475d ruling 4: the bug acknowledge checks the role before any
document read.

``acknowledge`` is a module-level whitelisted function of
``raven_ai_agent/raven_ai_agent/doctype/raven_agent_bug/raven_agent_bug.py``
(``/api/method/raven_ai_agent.raven_ai_agent.doctype.raven_agent_bug.
raven_agent_bug.acknowledge`` with ``name``), not a method of the
``RavenAgentBug`` controller. Frappe's ``/api/method`` dispatcher imports the
module and calls the function: no document is loaded before its first
statement, ``agent_role.require_system_manager()`` (ruling 1). Frappe's
``run_doc_method`` (which DOES load the document first) cannot reach it:
``getattr(doc, "acknowledge")`` fails on a controller without that
attribute, so the function never runs that way.

These tests pin both facts: the controller has no ``acknowledge`` (nor a
field of that name), and a caller without System Manager is refused before
``frappe.get_doc`` or any other read.

DB-free (tests/conftest.py mocks frappe); nothing reaches a network.
"""

import ast
import json
import os
from unittest.mock import MagicMock

import pytest

from test_t475c_r3_whitelist_lock import (
    ALLOWED_READS,
    PKG,
    ROLE,
    SM,
    _PermissionError,
    _body_after_docstring,
    _import_fresh,
    _recording_frappe,
)

MOD = "raven_ai_agent.raven_ai_agent.doctype.raven_agent_bug.raven_agent_bug"
DIR = os.path.join(PKG, "raven_ai_agent", "doctype", "raven_agent_bug")


def _tree():
    return ast.parse(
        open(os.path.join(DIR, "raven_agent_bug.py"), encoding="utf-8").read()
    )


def test_acknowledge_is_a_module_function_not_a_controller_method():
    tree = _tree()
    module_fns = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    assert "acknowledge" in module_fns
    [cls] = [n for n in tree.body if isinstance(n, ast.ClassDef)]
    assert cls.name == "RavenAgentBug"
    members = {
        n.name
        for n in cls.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    } | {
        t.id
        for n in cls.body
        if isinstance(n, ast.Assign)
        for t in n.targets
        if isinstance(t, ast.Name)
    }
    assert "acknowledge" not in members


def test_no_field_named_acknowledge():
    meta = json.load(open(os.path.join(DIR, "raven_agent_bug.json"), encoding="utf-8"))
    assert "acknowledge" not in {f.get("fieldname") for f in meta.get("fields", [])}


def test_the_first_statement_is_the_role_check():
    [fn] = [
        n
        for n in _tree().body
        if isinstance(n, ast.FunctionDef) and n.name == "acknowledge"
    ]
    body = _body_after_docstring(fn)
    assert ast.unparse(body[0]) == "agent_role.require_system_manager()"
    assert "get_doc" in ast.unparse(body[1])


@pytest.mark.parametrize("roles", [[ROLE], ["Employee"], []])
def test_refused_before_the_document_is_read(monkeypatch, roles):
    rec, reads, _ = _recording_frappe(roles=roles)
    get_doc = MagicMock(name="get_doc")
    mod = _import_fresh(monkeypatch, rec, MOD)
    monkeypatch.setattr(rec, "get_doc", get_doc, raising=False)
    monkeypatch.setattr(rec, "db", MagicMock(name="db"), raising=False)
    from raven_ai_agent.api import agent_role

    del reads[:]
    with pytest.raises(_PermissionError) as exc:
        mod.acknowledge("BUG-1")
    assert str(exc.value) == agent_role.SYSTEM_MANAGER_REFUSAL
    assert not get_doc.called and not rec.db.mock_calls
    assert set(reads) <= ALLOWED_READS and reads[0] == "get_roles"


def test_the_controller_offers_no_acknowledge_to_run_doc_method(monkeypatch):
    """What ``run_doc_method`` would do after loading: ``getattr(doc,
    "acknowledge")`` fails, so the module function is never reached."""
    rec, _, _ = _recording_frappe(roles=[SM])
    monkeypatch.setitem(
        __import__("sys").modules, "frappe.model.document", _document_module()
    )
    mod = _import_fresh(monkeypatch, rec, MOD)
    doc = mod.RavenAgentBug()
    with pytest.raises(AttributeError):
        getattr(doc, "acknowledge")


def _document_module():
    import types

    m = types.ModuleType("frappe.model.document")

    class Document:  # a plain base: no __getattr__ fallback
        pass

    m.Document = Document
    return m


def test_a_system_manager_reads_then_acknowledges(monkeypatch):
    rec, reads, _ = _recording_frappe(roles=[SM])
    bug = MagicMock(name="bug")
    order = []
    mod = _import_fresh(monkeypatch, rec, MOD)
    monkeypatch.setattr(
        rec,
        "get_doc",
        MagicMock(side_effect=lambda *a: order.append("get_doc") or bug),
        raising=False,
    )
    monkeypatch.setattr(rec, "db", MagicMock(name="db"), raising=False)
    del reads[:]
    assert mod.acknowledge("BUG-1") == {"ok": True, "name": "BUG-1"}
    assert reads[0] == "get_roles" and order == ["get_doc"]
    assert bug.autonomy_paused == 0 and bug.alarm1_sent == 0
    assert bug.save.call_args.kwargs == {"ignore_permissions": True}
