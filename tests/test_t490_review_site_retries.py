"""TASKS-490 review 3: ``retry.site_retries()`` reads the raw Singles row.

``frappe.db.get_single_value`` casts an unset Int to 0 (Frappe 16,
``database.get_single_value`` -> ``cast_fieldtype``), so an unset
``provider_retries`` read as "never retry". The fake db below answers
``get_single_value`` the way Frappe does (0 for unset) and ``get_value`` on
Singles with the raw value (None for unset).
"""

import sys

import pytest


class _DB:
    def __init__(self, stored, fail=False):
        self.stored, self.fail, self.calls = stored, fail, []

    def get_single_value(self, doctype, field, *a, **kw):
        if self.fail:
            raise RuntimeError("db down")
        return int(self.stored or 0)  # Frappe's cast of an Int

    def get_value(self, doctype, filters=None, fieldname="name", *a, **kw):
        self.calls.append((doctype, filters, fieldname, kw))
        if self.fail:
            raise RuntimeError("db down")
        return self.stored


@pytest.fixture()
def db(monkeypatch):
    def make(stored, fail=False):
        d = _DB(stored, fail)
        monkeypatch.setattr(sys.modules["frappe"], "db", d, raising=False)
        return d

    return make


def _site_retries():
    from raven_ai_agent.api import retry

    return retry.site_retries()


def test_unset_is_the_default_three(db):
    db(None)
    assert _site_retries() == 3


def test_empty_string_is_the_default_three(db):
    db("")
    assert _site_retries() == 3


@pytest.mark.parametrize(("stored", "want"), [("0", 0), ("1", 1), ("5", 5), ("99", 5)])
def test_a_saved_value_is_used_and_clamped(db, stored, want):
    db(stored)
    assert _site_retries() == want


def test_a_failed_read_is_the_default(db):
    db("1", fail=True)
    assert _site_retries() == 3


def test_it_reads_the_raw_singles_row_without_an_order(db):
    d = db("2")
    _site_retries()
    assert len(d.calls) == 1
    doctype, filters, fieldname, kw = d.calls[0]
    assert doctype == "Singles"
    assert filters == {"doctype": "AI Agent Settings", "field": "provider_retries"}
    assert fieldname == "value"
    # get_value orders by "creation" by default; tabSingles has no such column
    assert kw.get("order_by", "x") is None


def test_the_fake_casts_like_frappe():
    # The fake's get_single_value answers 0 for unset: the bug's premise.
    assert _DB(None).get_single_value("AI Agent Settings", "provider_retries") == 0
