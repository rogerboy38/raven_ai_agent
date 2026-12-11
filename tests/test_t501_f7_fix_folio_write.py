"""TASKS-501 F7: the confirmed `fix folio` save asks the author's write right
on the Quotation (chat_guard.guard: in chat, also a confirmed command) and no
longer sets ignore_permissions; ignore_validate stays (legacy quotations).

DB-free (tests/conftest.py, tests/t501_fakes.py); no files read.
"""

from types import SimpleNamespace

import pytest

from t501_fakes import AUTHOR, World

QTN = "SAL-QTN-2024-00042"


@pytest.fixture()
def w(monkeypatch):
    world = World(monkeypatch, roles=["System Manager", "AI Agent User"])
    world.add("Quotation", QTN, custom_lote_real="OLD", party_name="P", transaction_date=None,
              flags=SimpleNamespace())
    world.allow("Quotation", "read", QTN)
    from raven_ai_agent.skills.migration_fixer.fixer import MigrationFixer

    monkeypatch.setattr(MigrationFixer, "load_foxpro_json", lambda self, f: {"lote_real": "NEW"})
    monkeypatch.setattr(MigrationFixer, "get_quotation_by_folio",
                        lambda self, f: SimpleNamespace(name=QTN, custom_lote_real="OLD", party_name="P",
                                                        transaction_date=None))
    return world


def _fix(confirmed=True):
    from raven_ai_agent.api import chat_guard
    from raven_ai_agent.skills.migration_fixer.fixer import MigrationFixer

    with chat_guard.chat_scope(AUTHOR, "CH-1", "r") as scope:
        scope.confirmed = confirmed
        return MigrationFixer(json_source_path="/nonexistent.invalid").fix_quotation("00752", dry_run=False)


def _saves(w):
    return [x for x in w.writes if x[0] == "save"]


def test_without_write_on_the_quotation_nothing_is_saved(w):
    out = _fix()
    assert out["applied"] is False and not _saves(w)


def test_with_write_it_saves_without_ignoring_permissions(w):
    w.allow("Quotation", "write", QTN)
    out = _fix()
    assert out["applied"] is True and _saves(w)
    doc = w.frappe.get_doc("Quotation", QTN)
    assert not getattr(doc.flags, "ignore_permissions", False) and doc.flags.ignore_validate is True


def test_in_chat_an_unconfirmed_save_is_refused(w):
    w.allow("Quotation", "write", QTN)
    assert _fix(confirmed=False)["applied"] is False and not _saves(w)
