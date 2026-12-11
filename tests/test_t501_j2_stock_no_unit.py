"""TASKS-501 J2: in the R&D ingredient search, a stock the author may not
read (no read on Bin) is shown as the not-readable text alone, with no
unit after it; a readable stock keeps its unit.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network.
"""

from test_t501_i2_rnd_select_vs_read import _rnd, w  # noqa: F401  (fixture)

NOT_READABLE = "not readable by you / sin permiso de lectura"


def test_an_unreadable_stock_has_no_unit(w):  # noqa: F811
    w.allow("Item", "read")
    w.allow("Item", "read", "RM-1")
    out = _rnd().process_command("search ingredient RM")
    assert f"Stock: {NOT_READABLE}" in out and f"{NOT_READABLE} Kg" not in out
    assert out.rstrip().endswith(NOT_READABLE)


def test_a_readable_stock_keeps_its_unit(w):  # noqa: F811
    for dt, name in (("Item", None), ("Item", "RM-1"), ("Bin", None)):
        w.allow(dt, "read", name)
    assert "Stock: 10.0 Kg" in _rnd().process_command("search ingredient RM")
