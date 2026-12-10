"""TASKS-493 R9 (regression from R5): ``utils.bom_migration.import_bom_creator``
read the export's ``total_bom_rows`` through ``int()`` after the BOM was saved
and committed, so a missing or non-numeric count turned a created BOM into
``{"success": False}``. The export's counts are now shown and compared only
when they are whole numbers; anything else reads "-" and never raises, and no
printed line carries the value.

Fake frappe (tests/conftest.py); the export is a temporary file. No network.
"""

import json
from unittest.mock import MagicMock

import pytest

MARK = "abc-r9-text"


@pytest.fixture()
def world(monkeypatch, tmp_path):
    import builtins

    import frappe

    monkeypatch.setattr(frappe.db, "exists", MagicMock(return_value=False), raising=False)
    monkeypatch.setattr(frappe.db, "commit", MagicMock(), raising=False)
    monkeypatch.setattr(frappe.db, "rollback", MagicMock(), raising=False)
    bom = MagicMock()
    bom.name = "BOM-CREATOR-R9"
    bom.items = []
    bom.append.side_effect = lambda field, row: bom.items.append(row)
    monkeypatch.setattr(frappe, "get_doc", MagicMock(return_value=bom), raising=False)
    printed = []
    monkeypatch.setattr(builtins, "print", lambda *a, **k: printed.append(" ".join(map(str, a))))

    def export(total_bom_rows, total_items=2):
        data = {
            "metadata": {"export_date": "2026-01-01", "total_items": total_items,
                         "total_bom_rows": total_bom_rows},
            "items": [],
            "bom_creator": {"name": "BOM-CREATOR-R9", "items": [{"item_code": "A"}, {"item_code": "B"}]},
        }
        p = tmp_path / "export.json"
        p.write_text(json.dumps(data), encoding="utf-8")
        return str(p)

    return export, printed


@pytest.mark.parametrize("bad", [None, MARK, "12", 2.5, True, [1]])
def test_a_bad_count_is_no_failure_and_no_text(world, bad):
    from raven_ai_agent.utils import bom_migration

    export, printed = world
    out = bom_migration.import_bom_creator(export(bad, total_items=bad))
    assert out["success"] is True and out["bom_rows"] == 2
    blob = "\n".join(printed)
    assert MARK not in blob
    assert "Expected items: -" in blob and "Total BOM Rows: -" in blob and "Total Items: -" in blob
    assert "not compared" in blob


@pytest.mark.parametrize("n,word", [(2, "matches"), (5, "Count mismatch: expected 5, got 2")])
def test_a_whole_count_is_compared(world, n, word):
    from raven_ai_agent.utils import bom_migration

    export, printed = world
    out = bom_migration.import_bom_creator(export(n))
    assert out["success"] is True
    blob = "\n".join(printed)
    assert f"Expected items: {n}" in blob and word in blob
