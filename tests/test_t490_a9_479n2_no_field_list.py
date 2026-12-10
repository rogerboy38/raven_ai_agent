"""TASKS-490 A9, VM3 479 n2: the unused ``config/doctype_fields.py`` is
removed, and nothing in the package imports or names it."""

import os

PKG = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "raven_ai_agent"
)


def test_the_file_is_gone():
    assert not os.path.exists(os.path.join(PKG, "config", "doctype_fields.py"))


def test_nothing_names_it():
    hits = []
    for dp, dn, fn in os.walk(PKG):
        dn[:] = [d for d in dn if d != "__pycache__"]
        for f in fn:
            if f.endswith((".py", ".json", ".txt", ".js")):
                p = os.path.join(dp, f)
                with open(p, encoding="utf-8", errors="replace") as fh:
                    if "doctype_fields" in fh.read():
                        hits.append(os.path.relpath(p, PKG))
    assert hits == []
