"""TASKS-532 (ruling 73): "watched" is one definition in both apps.

At run time the Branch 0 audit's C2 uses the warehouse app's
``pp_workflow.WATCHED_FIELDS`` / ``WATCHED_TABLES`` when that app is importable
(the set its reset to Draft uses), else its own copy (``C2_SWITCHES`` /
``C2_TABLES``). This test fails when the copy and the warehouse constants
differ. The warehouse file is read (not imported: ``ast.literal_eval`` of the
two assignments) from ``$RND_TREE``, an archive of the warehouse head that
``k/runk.sh`` sets. Without ``RND_TREE`` (another runner) the comparison is
skipped; with it set, a missing file or constant FAILS, never skips.
"""

import ast
import os
import sys
import types

import pytest

from test_t527_branch0_audit import PLAN, PLANNER, _audit, _lines, w  # noqa: F401  (w is the fixture)
from test_t528_branch0_rulings import _confirmed, _version

REL = os.path.join("rnd_warehouse_management", "rnd_warehouse_management", "pp_workflow.py")


def _warehouse_constants():
    tree = os.environ.get("RND_TREE")
    if not tree:
        pytest.skip("RND_TREE not set (only k/runk.sh sets it)")
    path = os.path.join(tree, REL)
    assert os.path.isfile(path), f"RND_TREE is set but {REL} is missing there"
    with open(path, encoding="utf-8") as f:
        module = ast.parse(f.read())
    found = {}
    for node in module.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id in ("WATCHED_FIELDS", "WATCHED_TABLES"):
                found[node.targets[0].id] = ast.literal_eval(node.value)
    assert set(found) == {"WATCHED_FIELDS", "WATCHED_TABLES"}, f"constants found: {sorted(found)}"
    return found["WATCHED_FIELDS"], found["WATCHED_TABLES"]


def test_the_copy_is_the_warehouse_definition():
    from raven_ai_agent.api.handlers import branch0_audit

    fields, tables = _warehouse_constants()
    assert branch0_audit.C2_SWITCHES == fields
    assert branch0_audit.C2_TABLES == tables


def test_runtime_uses_the_warehouse_constants_when_importable(monkeypatch):
    from raven_ai_agent.api.handlers import branch0_audit

    pkg = types.ModuleType("rnd_warehouse_management")
    pkg.__path__ = []
    sub = types.ModuleType("rnd_warehouse_management.rnd_warehouse_management")
    sub.__path__ = []
    pp = types.ModuleType("rnd_warehouse_management.rnd_warehouse_management.pp_workflow")
    pp.WATCHED_FIELDS = {"reserve_stock": "Reserve Stock", "new_switch_9999": "New Switch"}
    pp.WATCHED_TABLES = {"po_items": "Assembly Items"}
    sub.pp_workflow = pp
    for name, mod in ((pkg.__name__, pkg), (sub.__name__, sub), (pp.__name__, pp)):
        monkeypatch.setitem(sys.modules, name, mod)
    assert branch0_audit._watched() == (pp.WATCHED_FIELDS, pp.WATCHED_TABLES)


def test_runtime_falls_back_to_the_copy_without_the_warehouse_app(monkeypatch):
    from raven_ai_agent.api.handlers import branch0_audit

    for name in ("rnd_warehouse_management", "rnd_warehouse_management.rnd_warehouse_management",
                 "rnd_warehouse_management.rnd_warehouse_management.pp_workflow"):
        monkeypatch.setitem(sys.modules, name, None)  # import fails
    assert branch0_audit._watched() == (branch0_audit.C2_SWITCHES, branch0_audit.C2_TABLES)


def test_c2_reports_a_switch_only_the_warehouse_watches(w, monkeypatch):  # noqa: F811
    """C2 follows the warehouse's set at run time (a field added there is reported here too)."""
    from raven_ai_agent.api.handlers import branch0_audit

    fields = dict(branch0_audit.C2_SWITCHES, new_switch_9999="New Switch")
    monkeypatch.setattr(branch0_audit, "_watched", lambda: (fields, branch0_audit.C2_TABLES))
    _confirmed(w)
    _version(w, "2026-12-16 12:00:00", PLANNER, changed=[["new_switch_9999", 0, 1]])
    assert _lines(_audit(f"auditar rama 0 {PLAN}"), "C2") == [
        f"- C2 {PLAN}: New Switch cambiado el 2026-12-16 12:00 por Planeación, después de la confirmación de "
        f"Producción (2026-12-15 09:00)"]
