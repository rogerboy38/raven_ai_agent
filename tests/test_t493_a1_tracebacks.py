"""TASKS-493 A1: no log line of the package attaches a traceback.

A traceback's last line is the exception's text, and in V2's job an
exception can quote the query. The 14 lines that logged with ``exc_info`` or
``.exception`` now log the exception class only (and the one
``traceback.print_exc()`` of a whitelisted function, ``utils/bom_migration``); a traceback is kept only by
the Error Log row's own writer (``api/error_rows.log_error``, frames only).

1. static: no ``exc_info=``/``stack_info=`` (other than False/None) and no
   ``.exception(`` on a logger and no ``traceback.print_*`` anywhere in the
   package outside the operator tools (the detector of
   ``t493_log_allowlist``, with its positive);
2. run: the dispatcher's three stages, each failing with an exception whose
   text is a marker, log the class and no marker and no ``exc_info``.
"""

import ast
import os
from types import SimpleNamespace

import pytest

import t493_log_allowlist as allow

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "raven_ai_agent")
MARK = "QUESTION-MARK-49302"


def _traceback_findings():
    return [f for f in allow.scan_package(PKG) if "traceback" in f]


def test_no_log_call_attaches_a_traceback():
    assert _traceback_findings() == []


def test_the_traceback_detector_has_positives():
    tree = ast.parse(
        "app_logger().warning('x', exc_info=True)\n"
        "logger.exception('y')\n"
        "log.error('z', exc_info=err)\n"
        "log.error('ok', exc_info=False)\n"
        "traceback.print_exc()\n"
    )
    found = [f for f in allow.findings("x.py", tree) if "traceback" in f]
    assert [f.split(" ")[0] for f in found] == ["x.py:1", "x.py:2", "x.py:3", "x.py:5"]


@pytest.fixture()
def dispatched(monkeypatch):
    from raven_ai_agent.api import agent_v2, dispatcher, multi_agent_router

    lines = []

    class _Log:
        handlers, filters = [], []

        def __getattr__(self, level):
            return lambda msg, *a, **kw: lines.append((level, str(msg), kw))

    def boom(*a, **kw):
        raise RuntimeError(f"boom {MARK}")

    class _Agent:
        def __init__(self, user=None):
            self.skill_router = SimpleNamespace(_find_matches=boom)
            self.provider = object()

        def process_query(self, q):
            return {"success": True, "response": "ok"}

    monkeypatch.setattr(dispatcher, "app_logger", lambda *a, **kw: _Log())
    monkeypatch.setattr(agent_v2, "RaymondLucyAgentV2", _Agent)
    monkeypatch.setattr(multi_agent_router, "handle_multi_agent_command", boom)
    monkeypatch.setattr(multi_agent_router, "semantic_route", boom)
    out = dispatcher.route(f"question {MARK}", "agent-user-493")
    return out, lines


def test_dispatcher_stage_failures_log_the_class_only(dispatched):
    out, lines = dispatched
    assert out["stage"] == "agent_v2"
    stages = [m for _, m, _ in lines if "[Dispatcher]" in m]
    assert len(stages) == 3
    for level, msg, kw in lines:
        assert MARK not in msg and "boom" not in msg
        assert not kw.get("exc_info") and not kw.get("stack_info")
        assert level != "exception"
    assert all("RuntimeError" in m for m in stages)
