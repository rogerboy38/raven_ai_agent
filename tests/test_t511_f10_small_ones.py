"""TASKS-511 F10, the small ones of this builder:

- ``api/po_extractor.py`` ``notify_user``: the Inbox fallback set the GLOBAL
  ``frappe.flags.ignore_permissions = True`` and never put it back, so the
  rest of that request or job ran with permissions off. It is now restored
  to its previous value in a ``finally``, also when the insert fails.
- The lot rule's word boundary (``chat_guard.named_lot``): "pilot X" does
  not name lot X; "lot X" and "lote X" do.
- ``tests/test_t501_a5_install_hook.py`` finds Frappe's ``__init__.py`` by
  ``frappe.__file__``, not by an absolute bench path.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

import os
import types
from unittest.mock import MagicMock

import pytest

from t501_fakes import World, fake_module

HERE = os.path.dirname(os.path.abspath(__file__))


# -------------------------------------------- po_extractor's global flag ----

@pytest.fixture()
def w(monkeypatch):
    world = World(monkeypatch)
    import frappe

    monkeypatch.setattr(frappe, "flags", types.SimpleNamespace(ignore_permissions=None), raising=False)

    def no_raven(**kw):
        raise RuntimeError("no raven")

    fake_module(monkeypatch, "raven_ai_agent.api.raven_client", send_message=no_raven)
    return world


def _so():
    return types.SimpleNamespace(name="SAL-ORD-2026-00001", owner="author@example.invalid")


DATA = {"customer": "-", "po_number": "-", "date": "-", "total": 0, "items": []}


@pytest.mark.parametrize("before", [None, False, True])
def test_the_inbox_fallback_puts_the_global_flag_back(w, before):
    import frappe
    from raven_ai_agent.api import po_extractor

    frappe.flags.ignore_permissions = before
    po_extractor.notify_user(_so(), DATA, None)
    assert [x[:2] for x in w.writes] == [("insert", "Notification Log")]
    assert frappe.flags.ignore_permissions is before


def test_the_flag_is_put_back_when_the_insert_fails(w):
    import frappe
    from raven_ai_agent.api import po_extractor

    w.fail_on["insert"] = RuntimeError("insert failed")
    with pytest.raises(RuntimeError):
        po_extractor.notify_user(_so(), DATA, None)
    assert frappe.flags.ignore_permissions is None


def test_the_flag_is_on_while_the_notification_is_inserted(w, monkeypatch):
    import frappe
    from raven_ai_agent.api import po_extractor

    seen = []
    real = w._get_doc
    monkeypatch.setattr(frappe, "get_doc", MagicMock(
        side_effect=lambda *a, **k: seen.append(frappe.flags.ignore_permissions) or real(*a, **k)))
    po_extractor.notify_user(_so(), DATA, None)
    assert seen == [True] and frappe.flags.ignore_permissions is None


# --------------------------------------------- the lot rule's boundary ----

@pytest.mark.parametrize("text,lot", [
    ("pilot X", None),
    ("finish MFG-WO-1 pilot X", None),
    ("Pilot X", None),
    ("lot X", "X"),
    ("lote X", "X"),
    ("finish MFG-WO-1 lot X", "X"),
    ("finish MFG-WO-1 LOT X", "X"),
])
def test_pilot_is_not_lot(text, lot):
    from raven_ai_agent.api import chat_guard

    assert chat_guard.named_lot(text) == lot


# ------------------------------------------- the install-hook test's path ----

def test_the_install_hook_test_names_no_bench_path():
    src = open(os.path.join(HERE, "test_t501_a5_install_hook.py"), encoding="utf-8").read()
    assert "/home/" not in src and "frappe-bench" not in src
    assert "frappe.__file__" in src


def test_the_install_hook_test_reads_frappe_at_frappe_file(tmp_path, monkeypatch):
    import frappe
    import test_t501_a5_install_hook as hook_test

    init = tmp_path / "frappe" / "__init__.py"
    init.parent.mkdir()
    init.write_text("def _is_valid_hook(obj):\n    return obj == 'marker'\n")
    monkeypatch.setattr(frappe, "__file__", str(init), raising=False)
    assert hook_test._frappe_init() == str(init)
    valid = hook_test._is_valid_hook()
    assert valid("marker") is True and valid("anything else") is False
