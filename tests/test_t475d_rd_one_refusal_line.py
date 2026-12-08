"""TASKS-475d (d), Node B's fix from the site run: every extraction refusal
is raised from ONE place.

On a site, the five refusals of ``extract_po_from_attachment`` already had
the same status, sentence, ``exc_type`` and ``_server_messages``, but
Frappe's ``exc`` (the traceback, sent to system users when System Settings
``allow_error_traceback`` is on) showed the line of the check that refused,
so it told "attached elsewhere" from "missing File" from "Sales Order not
writable". Now the checks are booleans (``agent_role.may`` and
``is_attached_to``), in the same order and short-circuiting, then one
``agent_role.refuse(EXTRACTION_REFUSAL)`` line: the traceback frames are the
same for every kind. ``manual_extract`` and ``validate_po_against_so`` have
one check each (``require_write`` / ``require_read``): their missing and
refused answers share frames too.

DB-free (tests/conftest.py mocks frappe; the fixtures are ruling 2's); the
job body is a recorder, so no provider, SDK client or request is reachable.
"""

import ast
import json
import os
import traceback

import pytest

from test_t475d_r2_extraction_write import fx, job  # noqa: F401 (fixtures)

SRC = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "raven_ai_agent",
    "api",
    "po_extractor.py",
)

KINDS = {
    "sales order read only": ("FILE-1", "SO-RO"),
    "sales order missing": ("FILE-1", "SO-404"),
    "file missing": ("FILE-404", "SO-1"),
    "file unreadable": ("FILE-3", "SO-1"),
    "file attached elsewhere": ("FILE-2", "SO-1"),
}


def _raise(fw, fn, *args):
    """One call site for every case, so the outer frame is the same."""
    fw.local.message_log = []
    try:
        fn(*args)
    except Exception as e:  # noqa: BLE001
        frames = [
            (os.path.basename(f.filename), f.lineno, f.name, f.line)
            for f in traceback.extract_tb(e.__traceback__)
        ]
        return {
            "frames": frames,
            "text": "".join(traceback.format_exception(type(e), e, e.__traceback__)),
            "exc_type": type(e).__name__,
            "status": getattr(e, "http_status_code", 500),
            "_server_messages": json.dumps(list(fw.local.message_log)),
        }
    raise AssertionError("no refusal")


def _setup(fw):
    fw._r2.readable.add(("Sales Order", "SO-RO"))
    fw._r2.files["FILE-3"] = ("Sales Order", "SO-1")  # exists, not readable


def test_the_five_kinds_share_one_traceback(fx, job):  # noqa: F811
    from raven_ai_agent.api import po_extractor

    _setup(fx)
    out = {
        k: _raise(fx, po_extractor.extract_po_from_attachment, *v)
        for k, v in KINDS.items()
    }
    first = out["sales order read only"]
    for k, o in out.items():
        assert o == first, k
    assert first["status"] == 403 and first["exc_type"] == "PermissionError"
    assert job == []
    # the frame in the endpoint is the one refuse line
    [own] = [f for f in first["frames"] if f[2] == "extract_po_from_attachment"]
    assert own[3] == "agent_role.refuse(agent_role.EXTRACTION_REFUSAL)"
    assert first["frames"][-1][2] == "refuse"


def test_the_checks_still_short_circuit_in_order(fx, job):  # noqa: F811
    from raven_ai_agent.api import po_extractor

    _setup(fx)
    _raise(fx, po_extractor.extract_po_from_attachment, "FILE-1", "SO-RO")
    assert fx._r2.perm_calls == [("Sales Order", "write", "SO-RO")]
    assert not fx.db.get_value.called
    fx._r2.perm_calls.clear()
    _raise(fx, po_extractor.extract_po_from_attachment, "FILE-3", "SO-1")
    assert fx._r2.perm_calls == [
        ("Sales Order", "write", "SO-1"),
        ("File", "read", "FILE-3"),
    ]
    assert not fx.db.get_value.called


def test_manual_extract_missing_and_read_only_share_one_traceback(fx):  # noqa: F811
    from raven_ai_agent.api import po_extractor

    _setup(fx)
    a = _raise(fx, po_extractor.manual_extract, "SO-RO")
    b = _raise(fx, po_extractor.manual_extract, "SO-404")
    assert a == b and a["status"] == 403


def test_validate_missing_and_unreadable_share_one_traceback(fx):  # noqa: F811
    from raven_ai_agent.api import po_extractor

    a = _raise(fx, po_extractor.validate_po_against_so, "SO-2")  # not readable
    b = _raise(fx, po_extractor.validate_po_against_so, "SO-404")
    assert a["frames"] == b["frames"]
    assert a["_server_messages"] == b["_server_messages"]
    assert a["exc_type"] == b["exc_type"] == "PermissionError"


def _fn(name):
    tree = ast.parse(open(SRC, encoding="utf-8").read())
    [fn] = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name]
    return fn


def _agent_role_calls(fn):
    return [
        n.func.attr
        for n in ast.walk(fn)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and isinstance(n.func.value, ast.Name)
        and n.func.value.id == "agent_role"
    ]


def test_extract_raises_from_one_line_only():
    calls = _agent_role_calls(_fn("extract_po_from_attachment"))
    assert calls == [
        "require_agent_role",
        "may",
        "may",
        "is_attached_to",
        "refuse",
    ]


@pytest.mark.parametrize(
    "name,check",
    [("manual_extract", "require_write"), ("validate_po_against_so", "require_read")],
)
def test_the_other_two_have_one_check_each(name, check):
    assert _agent_role_calls(_fn(name)) == ["require_agent_role", check]
