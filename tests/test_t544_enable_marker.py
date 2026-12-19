"""TASKS-544 item 7 (ruling 94): the `enable` marker matches all three values of the warehouse's ENABLE_REFERENCE
(doctype "Workflow", docname "Production Plan Confirmation", label "enable"). DB-free, on the t527 fakes; the drift
check reads the warehouse file from $RND_TREE (k/runk.sh sets it) and fails, never skips, when it is set."""

import ast
import os

import pytest

from test_t527_branch0_audit import PLAN, PLANNER, PRODUCER, w  # noqa: F401  (w is the fixture)
from test_t528_branch0_rulings import _version
from test_t538_one_step import ONE
from test_t541_branch0 import _c1, _one_step, _request

REF = {"doctype": "Workflow", "docname": "Production Plan Confirmation", "label": "enable"}
REL = os.path.join("rnd_warehouse_management", "rnd_warehouse_management", "pp_workflow.py")


def _by_enable(ref):
    from raven_ai_agent.api.handlers.branch0_audit import _by_enable

    return _by_enable({"changed": [], "updater_reference": ref})


def test_the_warehouse_s_reference_is_the_marker():
    assert _by_enable(dict(REF))
    assert _by_enable(dict(REF, extra="ignored"))  # other keys are ignored


@pytest.mark.parametrize("ref", [
    {"doctype": "Workflow", "label": "enable"},  # the TASKS-541 rule's minimum: no docname now
    {"doctype": "Workflow", "docname": "Other Workflow 9999", "label": "enable"},
    {"docname": "Production Plan Confirmation"},  # docname alone
    {"label": "enable"},  # label alone
    {"docname": "Production Plan Confirmation", "label": "enable"},  # no doctype
    {"doctype": "Notification", "docname": "Production Plan Confirmation", "label": "enable"},
    {"doctype": "Workflow", "docname": "Production Plan Confirmation", "label": "Enable"},
    {"doctype": "Data Import", "docname": "DI-9999", "label": "via Data Import"},  # Frappe's own writers
    {"doctype": "Notification", "docname": "Plan alert 9999", "label": "via Notification"},
    None, "enable", ["Workflow", "Production Plan Confirmation", "enable"],
])
def test_anything_else_is_not_the_marker(ref):
    assert not _by_enable(ref)


def test_a_step_marked_enable_by_another_workflow_is_a_step(w):
    """A row labelled "enable" that names another workflow is not the warehouse's record: its move counts."""
    _one_step(w)
    _request(w, PLANNER)
    _version(w, "2026-12-15 09:00:00", PRODUCER, changed=[["workflow_state", "Awaiting Production", "Confirmed"]],
             updater_reference={"doctype": "Workflow", "docname": "Other Workflow 9999", "label": "enable"})
    assert _c1(w) == [ONE]


def test_the_warehouse_s_record_is_still_no_step(w):
    _one_step(w)
    _request(w, PLANNER)
    _version(w, "2026-12-15 09:00:00", PRODUCER, changed=[["workflow_state", "Awaiting Production", "Confirmed"]],
             updater_reference=dict(REF))
    assert _c1(w) == [f"- C1 {PLAN}: confirmación sin registro en el flujo"]


def test_the_copy_is_the_warehouse_s_enable_reference():
    from raven_ai_agent.api.handlers.branch0_audit import ENABLE_REFERENCE

    assert ENABLE_REFERENCE == REF
    tree = os.environ.get("RND_TREE")
    if not tree:
        pytest.skip("RND_TREE not set (only k/runk.sh sets it)")
    path = os.path.join(tree, REL)
    assert os.path.isfile(path), f"RND_TREE is set but {REL} is missing there"
    with open(path, encoding="utf-8") as f:
        module = ast.parse(f.read())
    names = {}
    for node in module.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id == "WORKFLOW":
                names["WORKFLOW"] = ast.literal_eval(node.value)
            elif node.targets[0].id == "ENABLE_REFERENCE":
                d = node.value
                assert isinstance(d, ast.Dict)
                names["ENABLE_REFERENCE"] = {
                    ast.literal_eval(k): names["WORKFLOW"] if isinstance(v, ast.Name) and v.id == "WORKFLOW"
                    else ast.literal_eval(v) for k, v in zip(d.keys, d.values)}
    assert names.get("ENABLE_REFERENCE") == ENABLE_REFERENCE, names
