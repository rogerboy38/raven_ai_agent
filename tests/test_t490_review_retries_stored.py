"""TASKS-490 (site run on t47): provider_retries is stored as 3 when unset.

(a) The controller's validate turns an unset (None or "") provider_retries
into 3 before the range check; a deliberate 0 stays 0. So a save with the
field unset stores 3, not Frappe's 0 for an unset Int.
(b) The patch raven_ai_agent.patches.v13_7.provider_retries_default stores
3 when tabSingles has no value for the field, never overwrites a stored
value (0 included), prints one line, reads no meta, and is idempotent.

DB-free: tabSingles is a dict behind fake ``frappe.db.sql`` and
``frappe.db.set_single_value``.
"""

import os
import sys
import types
from unittest.mock import MagicMock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCTYPE = "AI Agent Settings"


# ------------------------------------------------------------ controller --
@pytest.fixture()
def controller(monkeypatch):
    import frappe

    monkeypatch.setitem(
        sys.modules, "frappe.model.document", types.SimpleNamespace(Document=object)
    )
    monkeypatch.setattr(
        frappe, "throw", MagicMock(side_effect=ValueError), raising=False
    )
    sys.modules.pop(
        "raven_ai_agent.raven_ai_agent.doctype.ai_agent_settings.ai_agent_settings",
        None,
    )
    from raven_ai_agent.raven_ai_agent.doctype.ai_agent_settings import (
        ai_agent_settings as mod,
    )

    class Doc(mod.AIAgentSettings):
        def __init__(self, **values):
            self.__dict__.update(values)

        def get(self, key, default=None):
            return self.__dict__.get(key, default)

    return Doc


def _saved(doc):
    """What a save stores: validate, then Frappe's cast of an unset Int."""
    doc.validate()
    value = doc.get("provider_retries")
    return 0 if value is None else int(value)


@pytest.mark.parametrize(
    "unset", [{}, {"provider_retries": None}, {"provider_retries": ""}]
)
def test_a_save_with_the_field_unset_stores_3(controller, unset):
    assert _saved(controller(**unset)) == 3


@pytest.mark.parametrize("value,stored", [(0, 0), ("0", 0), (5, 5), (1, 1)])
def test_a_deliberate_value_is_kept(controller, value, stored):
    assert _saved(controller(provider_retries=value)) == stored


def test_out_of_range_is_still_refused(controller):
    with pytest.raises(ValueError):
        controller(provider_retries=9).validate()


# ----------------------------------------------------------------- patch --
@pytest.fixture()
def singles(monkeypatch):
    import frappe

    table = {}

    def sql(query, values=None, *a, **kw):
        assert "tabSingles" in query
        doctype, field = values
        return [(table[(doctype, field)],)] if (doctype, field) in table else []

    def set_single_value(doctype, field, value, **kw):
        assert kw.get("update_modified") is False
        table[(doctype, field)] = str(value)

    monkeypatch.setattr(frappe.db, "sql", MagicMock(side_effect=sql), raising=False)
    monkeypatch.setattr(
        frappe.db,
        "set_single_value",
        MagicMock(side_effect=set_single_value),
        raising=False,
    )
    # no meta and no document may be read (the field may not be in the meta
    # yet: patches.txt has no sections, so the patch runs before model sync)
    monkeypatch.setattr(
        frappe, "get_meta", MagicMock(side_effect=AssertionError("meta")), raising=False
    )
    monkeypatch.setattr(
        frappe,
        "get_single",
        MagicMock(side_effect=AssertionError("doc")),
        raising=False,
    )
    monkeypatch.setattr(
        frappe, "get_doc", MagicMock(side_effect=AssertionError("doc")), raising=False
    )
    monkeypatch.setattr(
        frappe.db,
        "get_single_value",
        MagicMock(side_effect=AssertionError("meta")),
        raising=False,
    )
    return table


def _run(capsys):
    from raven_ai_agent.patches.v13_7 import provider_retries_default as patch

    patch.execute()
    return capsys.readouterr().out.strip().splitlines()


def test_no_row_is_set_to_3_then_kept(singles, capsys):
    assert _run(capsys) == ["[raven_ai_agent] provider_retries: set to 3"]
    assert singles == {(DOCTYPE, "provider_retries"): "3"}
    # idempotent
    assert _run(capsys) == ["[raven_ai_agent] provider_retries: kept 3"]
    assert singles == {(DOCTYPE, "provider_retries"): "3"}


@pytest.mark.parametrize("stored", ["0", "5", "2"])
def test_a_stored_value_is_never_overwritten(singles, capsys, stored):
    singles[(DOCTYPE, "provider_retries")] = stored
    assert _run(capsys) == [f"[raven_ai_agent] provider_retries: kept {stored}"]
    assert singles[(DOCTYPE, "provider_retries")] == stored


@pytest.mark.parametrize("empty", [None, ""])
def test_a_row_with_no_value_is_set_to_3(singles, capsys, empty):
    singles[(DOCTYPE, "provider_retries")] = empty
    assert _run(capsys) == ["[raven_ai_agent] provider_retries: set to 3"]
    assert singles[(DOCTYPE, "provider_retries")] == "3"


def test_listed_after_the_server_scripts_patch():
    with open(os.path.join(ROOT, "raven_ai_agent", "patches.txt")) as f:
        lines = [x.strip() for x in f if x.strip() and not x.startswith("#")]
    a = lines.index("raven_ai_agent.patches.v13_7.disable_six_server_scripts")
    b = lines.index("raven_ai_agent.patches.v13_7.provider_retries_default")
    assert b == a + 1
    assert not any(x.startswith("[") for x in lines)  # no sections: pre-sync
