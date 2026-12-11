"""TASKS-501 G8: `@workflow run <SO> lot <L>`: the plan names the lot, in
English and Spanish; without a lot (item not lot-tracked) it names none.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network.
"""

from test_t501_f8_workflow_lot import ITEM, SO, _chat, w  # noqa: F401  (fixture)


def test_the_plan_names_the_lot(w):  # noqa: F811
    w.add("Batch", "L-1", item=ITEM)
    w.allow("Batch", "read", "L-1")
    for text in (f"run {SO} lot L-1", f"dry run {SO} lot L-1"):
        out = _chat(text)
        assert "Lot for the manufacture steps (2, 5): L-1" in out, text
        assert "Lote para los pasos de fabricación (2, 5): L-1" in out, text
    assert w.steps == []


def test_no_lot_named_no_lot_line(w):  # noqa: F811
    w.docs[("Item", ITEM)]["has_batch_no"] = 0
    out = _chat(f"run {SO}")
    assert "Plan" in out and "Lot for" not in out
