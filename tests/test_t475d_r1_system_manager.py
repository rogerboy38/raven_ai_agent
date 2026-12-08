"""TASKS-475d ruling 1: six functions move from AI Agent User to System
Manager.

TASKS-475d ruling (a) then moved the two invoice fixers to System Manager OR
Accounts Manager (``tests/test_t475d_ra_accounts_manager.py``); the four
below stay System Manager only.

``api.bom_fixer.api_force_fix_bom``, ``api.webhook.git_status``,
``api.cache_layer.api_clear_cache`` and the Raven Agent Bug module's
``acknowledge`` start with ``agent_role.require_system_manager()``: a caller
holding AI Agent User alone (or no role) gets the 403 with the System
Manager sentence before any other ``frappe`` read; a System Manager passes
the check.

The walker (``test_t475c_r3_whitelist_lock``) holds the class of every
whitelisted function; this file pins these four to the System Manager class
so a later edit of that table cannot quietly move them back. An Accounts
Manager (without System Manager) is refused by these four.

DB-free (tests/conftest.py mocks frappe); nothing reaches a network.
"""

import ast
import os
from unittest.mock import MagicMock

import pytest

from test_t475c_r3_whitelist_lock import (
    ALLOWED_READS,
    PKG,
    SM,
    SMGR,
    TABLE,
    ROLE,
    _PermissionError,
    _body_after_docstring,
    _dummy_args,
    _import_fresh,
    _recording_frappe,
)

FOUR = {
    "raven_ai_agent.api.bom_fixer:api_force_fix_bom": "api/bom_fixer.py",
    "raven_ai_agent.api.webhook:git_status": "api/webhook.py",
    "raven_ai_agent.api.cache_layer:api_clear_cache": "api/cache_layer.py",
    "raven_ai_agent.raven_ai_agent.doctype.raven_agent_bug.raven_agent_bug:acknowledge": (
        "raven_ai_agent/doctype/raven_agent_bug/raven_agent_bug.py"
    ),
}


def test_the_six_are_system_manager_in_the_table():
    assert {k: TABLE[k] for k in FOUR} == {k: SMGR for k in FOUR}


@pytest.mark.parametrize("key", sorted(FOUR))
def test_the_first_statement_is_require_system_manager(key):
    name = key.split(":")[1]
    tree = ast.parse(open(os.path.join(PKG, FOUR[key]), encoding="utf-8").read())
    [fn] = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name]
    first = _body_after_docstring(fn)[0]
    assert ast.unparse(first) == "agent_role.require_system_manager()"


@pytest.mark.parametrize("roles", [[ROLE], ["Employee"], [], ["Accounts Manager"]])
@pytest.mark.parametrize("key", sorted(FOUR))
def test_without_system_manager_403_before_any_read(monkeypatch, key, roles):
    rec, reads, _ = _recording_frappe(roles=roles)
    mod_name, fn_name = key.split(":")
    mod = _import_fresh(monkeypatch, rec, mod_name)
    fn = getattr(mod, fn_name)
    from raven_ai_agent.api import agent_role

    del reads[:]
    with pytest.raises(_PermissionError) as exc:
        fn(*_dummy_args(fn))
    assert str(exc.value) == agent_role.SYSTEM_MANAGER_REFUSAL
    assert set(reads) <= ALLOWED_READS, (key, reads)
    assert reads[0] == "get_roles"


def test_a_system_manager_passes_the_check(monkeypatch):
    """``api_clear_cache`` for a System Manager reaches its body."""
    rec, _, _ = _recording_frappe(roles=[SM])
    cache = _import_fresh(monkeypatch, rec, "raven_ai_agent.api.cache_layer")
    monkeypatch.setattr(cache, "cache_invalidate_namespace", MagicMock())
    out = cache.api_clear_cache("no-such-namespace")
    assert '"status": "error"' in out and "Unknown namespace" in out


def test_a_system_manager_acknowledges(monkeypatch):
    rec, _, _ = _recording_frappe(roles=[SM])
    bug = MagicMock(name="bug")
    monkeypatch.setattr(rec, "get_doc", MagicMock(return_value=bug), raising=False)
    monkeypatch.setattr(rec, "db", MagicMock(name="db"), raising=False)
    mod = _import_fresh(
        monkeypatch,
        rec,
        "raven_ai_agent.raven_ai_agent.doctype.raven_agent_bug.raven_agent_bug",
    )
    assert mod.acknowledge("BUG-1") == {"ok": True, "name": "BUG-1"}
    assert bug.autonomy_paused == 0 and bug.save.called
