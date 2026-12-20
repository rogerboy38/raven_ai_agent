"""TASKS-548 item 7: a Version row nested too deeply for json.loads (about 200,000 levels, about 400 KB: Python 3.14
raises RecursionError) is unreadable: the audit answers, the row is no step and no edit. A 50,000-level row parses
and is read. DB-free, on the t527 fakes."""

import json

import pytest

from test_t527_branch0_audit import AUTHOR, PLAN, PLANNER, PRODUCER, _cg, w  # noqa: F401  (w is the fixture)
from test_t528_branch0_rulings import _version
from test_t537_branch0 import _c2
from test_t538_one_step import ONE
from test_t541_branch0 import _c1, _one_step, _request, _run

DEEP, PARSES = 200_000, 50_000
UNRECORDED = f"- C1 {PLAN}: confirmación sin registro en el flujo"


def _nested(levels):
    return "[" * levels + "]" * levels


def _deep_step(w, levels, when="2026-12-15 09:00:00", owner=PRODUCER, **extra):
    """Production's step into Confirmed, with a nested value of ``levels`` levels in the same row."""
    raw = ('{"changed":[["workflow_state","Awaiting Production","Confirmed"]],"deep":' + _nested(levels)
           + "".join(f',"{k}":{json.dumps(v)}' for k, v in extra.items()) + "}")
    w.row("Version", ref_doctype="Production Plan", docname=PLAN, owner=owner, creation=when, data=raw)
    return raw


def test_the_premise_the_deep_row_raises_recursion_error_and_the_control_parses():
    with pytest.raises(RecursionError):
        json.loads(_nested(DEEP))
    assert len(_nested(DEEP)) == 400_000
    json.loads(_nested(PARSES))


def test_version_data_reads_the_deep_row_as_empty_and_the_control_as_its_dict():
    from raven_ai_agent.api.handlers.branch0_audit import _version_data

    assert _version_data({"data": '{"x":' + _nested(DEEP) + "}"}) == {}
    data = _version_data({"data": '{"x":' + _nested(PARSES) + "}"})
    assert list(data) == ["x"]


def test_a_deep_row_is_no_step_and_the_audit_answers(w):
    _one_step(w)
    _request(w, PLANNER)
    _deep_step(w, DEEP)
    out = _run(w)
    assert out.splitlines()[0].startswith("Rama 0 ")  # an answer, not the fixed failure sentence
    assert [ln for ln in out.splitlines() if ln.startswith("- C1 ")] == [UNRECORDED]


def test_the_control_row_parses_and_is_the_step(w):
    _one_step(w)
    _request(w, PLANNER)
    _deep_step(w, PARSES)
    assert _c1(w) == [ONE]


def test_a_deep_row_through_the_chat_route_is_answered_not_failed(w):
    from raven_ai_agent.api.handlers import branch0_audit

    _one_step(w)
    _request(w, PLANNER)
    _version(w, "2026-12-15 09:00:00", PRODUCER, changed=[["workflow_state", "Awaiting Production", "Confirmed"]])
    _deep_step(w, DEEP, "2026-12-15 10:00:00", PLANNER)
    with _cg().chat_scope(AUTHOR, "CH-1", "v1:ai"):
        out = branch0_audit.safe_answer(f"auditar rama 0 {PLAN}")
    assert out != branch0_audit.FAILED
    assert f"- C1 {PLAN}: confirmado en el flujo: Producción por Producción" in out


def test_a_deep_row_with_a_watched_change_after_the_confirmation_is_no_c2_edit(w):
    _one_step(w)
    _request(w, PLANNER)
    _version(w, "2026-12-15 09:00:00", PRODUCER, changed=[["workflow_state", "Awaiting Production", "Confirmed"]])
    w.row("Version", ref_doctype="Production Plan", docname=PLAN, owner=PLANNER, creation="2026-12-15 11:30:00",
          data='{"changed":[["reserve_stock",0,1]],"deep":' + _nested(DEEP) + "}")
    assert _c2(w) == []


def test_the_control_with_a_watched_change_is_a_c2_edit(w):
    _one_step(w)
    _request(w, PLANNER)
    _version(w, "2026-12-15 09:00:00", PRODUCER, changed=[["workflow_state", "Awaiting Production", "Confirmed"]])
    w.row("Version", ref_doctype="Production Plan", docname=PLAN, owner=PLANNER, creation="2026-12-15 11:30:00",
          data='{"changed":[["reserve_stock",0,1]],"deep":' + _nested(PARSES) + "}")
    assert len(_c2(w)) == 1


@pytest.mark.parametrize("exc", [MemoryError, RuntimeError, KeyError])
def test_only_the_decoder_s_errors_are_caught(monkeypatch, exc):
    """Nothing broader than needed: MemoryError (the process is out of memory; not a property of the row: the row's
    text is already in memory when json.loads runs) and any other error still go to the caller (safe_answer)."""
    from raven_ai_agent.api.handlers import branch0_audit

    def boom(*a, **k):
        raise exc("t548")

    monkeypatch.setattr(branch0_audit.json, "loads", boom)
    with pytest.raises(exc):
        branch0_audit._version_data({"data": "{}"})
