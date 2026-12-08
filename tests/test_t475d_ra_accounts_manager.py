"""TASKS-475d ruling (a): the two invoice fixers accept System Manager OR
Accounts Manager.

``api.account_utils.fix_invoice_debit_to`` and ``repost_invoice_gl`` start
with ``agent_role.require_system_or_accounts_manager()``: a caller holding
neither role (AI Agent User alone, another role, no role) gets the 403 with
the bilingual sentence ``ACCOUNTS_REFUSAL`` before any other ``frappe``
read. A System Manager or an Accounts Manager passes the role check and
reaches the existing DocType-level write check on Sales Invoice, which
stays. Both docstrings say "System Manager or Accounts Manager".

The other four functions of ruling 1 stay System Manager only
(``tests/test_t475d_r1_system_manager.py``, which refuses an Accounts
Manager there). The walker table (``test_t475c_r3_whitelist_lock``) holds
these two in a third class, ``ACCT``.

DB-free (tests/conftest.py mocks frappe); nothing reaches a network.
"""

import ast
import os
from unittest.mock import MagicMock

import pytest

from test_t475c_r3_whitelist_lock import (
    ACCT,
    ALLOWED_READS,
    AM,
    PKG,
    ROLE,
    SM,
    TABLE,
    _PermissionError,
    _body_after_docstring,
    _dummy_args,
    _import_fresh,
    _recording_frappe,
)

TWO = {
    "raven_ai_agent.api.account_utils:fix_invoice_debit_to",
    "raven_ai_agent.api.account_utils:repost_invoice_gl",
}
SRC = os.path.join(PKG, "api", "account_utils.py")


class WriteCheckReached(Exception):
    """Raised by the stubbed ``frappe.throw`` of the DocType write check."""


def _fn_node(name):
    tree = ast.parse(open(SRC, encoding="utf-8").read())
    [fn] = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name]
    return fn


def test_the_two_are_their_own_class_in_the_table():
    assert {k: TABLE[k] for k in TWO} == {k: ACCT for k in TWO}
    assert sorted(k for k, c in TABLE.items() if c == ACCT) == sorted(TWO)


@pytest.mark.parametrize("key", sorted(TWO))
def test_the_first_statement_is_the_new_check_then_the_write_check(key):
    fn = _fn_node(key.split(":")[1])
    body = _body_after_docstring(fn)
    assert ast.unparse(body[0]) == "agent_role.require_system_or_accounts_manager()"
    assert "frappe.has_permission('Sales Invoice', 'write')" in ast.unparse(body[1])


@pytest.mark.parametrize("key", sorted(TWO))
def test_the_docstring_names_both_roles(key):
    doc = ast.get_docstring(_fn_node(key.split(":")[1]))
    assert "System Manager or Accounts Manager" in doc


def test_the_helper_refuses_with_the_bilingual_sentence():
    from raven_ai_agent.api import agent_role

    assert agent_role.ACCOUNTS_MANAGER == AM
    text = agent_role.ACCOUNTS_REFUSAL
    assert "System Manager or Accounts Manager" in text
    assert "System Manager o Accounts Manager" in text


@pytest.mark.parametrize("roles", [[ROLE], ["Employee"], [], ["Accounts User"]])
@pytest.mark.parametrize("key", sorted(TWO))
def test_without_either_role_403_before_any_read(monkeypatch, key, roles):
    rec, reads, _ = _recording_frappe(roles=roles)
    mod_name, fn_name = key.split(":")
    mod = _import_fresh(monkeypatch, rec, mod_name)
    fn = getattr(mod, fn_name)
    from raven_ai_agent.api import agent_role

    del reads[:]
    with pytest.raises(_PermissionError) as exc:
        fn(*_dummy_args(fn))
    assert str(exc.value) == agent_role.ACCOUNTS_REFUSAL
    assert set(reads) <= ALLOWED_READS, (key, reads)
    assert reads[0] == "get_roles"


@pytest.mark.parametrize("roles", [[AM], [SM], [AM, ROLE], [SM, AM]])
@pytest.mark.parametrize("key", sorted(TWO))
def test_either_role_passes_to_the_sales_invoice_write_check(monkeypatch, key, roles):
    rec, reads, _ = _recording_frappe(roles=roles)
    mod_name, fn_name = key.split(":")
    mod = _import_fresh(monkeypatch, rec, mod_name)
    fn = getattr(mod, fn_name)
    has_permission = MagicMock(return_value=False)
    monkeypatch.setattr(rec, "has_permission", has_permission, raising=False)
    monkeypatch.setattr(
        rec, "throw", MagicMock(side_effect=WriteCheckReached), raising=False
    )
    del reads[:]
    with pytest.raises(WriteCheckReached):
        fn(*_dummy_args(fn))
    has_permission.assert_called_once_with("Sales Invoice", "write")
    assert reads[0] == "get_roles"
