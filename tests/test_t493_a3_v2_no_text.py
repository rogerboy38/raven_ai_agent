"""TASKS-493 A3: the query leaves Pipeline V2's audit row, the job's
arguments and the worker's console.

- ``dispatch`` enqueues the Raven Message's name, never its text;
- the worker reads the text again (``_query_of``: plain text, the @ai
  mention taken out, as the chat hook does) and routes it;
- the AI Routing Audit Log row has no ``raw_input`` and keeps the length of
  the question, the exception class and the ref in ``error_text`` (as the
  @iot row keeps provider lines and the ref); no exception text;
- a job queued by the old code (``query=`` in its kwargs) still runs, with
  that query, and reads nothing;
- nothing the worker prints or logs carries the question.

Stub ``frappe`` of tests/conftest.py; ``dispatcher.route`` is replaced; no
provider, no network.
"""

import json
from unittest.mock import MagicMock, patch

import pytest

MARK = "QUESTION-MARK-49303 Proveedor Inventado"
HTML = f"<p>@ai {MARK}</p>"


@pytest.fixture()
def fm(monkeypatch):
    import frappe

    from raven_ai_agent.api import pipeline_v2

    def gsv(doctype, field):
        return {"agent_pipeline_v2_enabled": 1, "pipeline_ack_enabled": 1, "enabled": 1}.get(field)

    monkeypatch.setattr(frappe.db, "get_single_value", MagicMock(side_effect=gsv))
    inserted, lines = [], []
    bot = MagicMock(name="bot")
    bot.send_message.return_value = "ACK-1"

    def get_doc(*args, **kw):
        if args[:1] == ("Raven Bot",):
            return bot
        if args and isinstance(args[0], dict):
            inserted.append(args[0])
        d = MagicMock()
        d.name = "ACK-1"
        return d

    monkeypatch.setattr(frappe, "get_doc", MagicMock(side_effect=get_doc), raising=False)
    monkeypatch.setattr(frappe, "delete_doc", MagicMock(), raising=False)
    monkeypatch.setattr(frappe, "enqueue", MagicMock(), raising=False)
    monkeypatch.setattr(frappe.db, "commit", MagicMock(), raising=False)
    reads = MagicMock(side_effect=lambda *a, **k: HTML if a[:1] == ("Raven Message",) else None)
    monkeypatch.setattr(frappe.db, "get_value", reads, raising=False)

    class _Log:
        handlers, filters = [], []

        def __getattr__(self, level):
            return lambda msg, *a, **kw: lines.append(str(msg) + repr(a) + repr(kw))

    monkeypatch.setattr(pipeline_v2, "app_logger", lambda *a, **kw: _Log())
    frappe._t493 = {"inserted": inserted, "lines": lines, "reads": reads, "bot": bot}
    return frappe


def _audits(fm):
    return [p for p in fm._t493["inserted"] if p.get("doctype") == "AI Routing Audit Log"]


def test_the_job_carries_the_name_not_the_text(fm):
    from raven_ai_agent.api import pipeline_v2

    pipeline_v2.dispatch(message_name="MSG-1", channel_id="ch-1", query=MARK, user="agent-user-493")
    kw = fm.enqueue.call_args.kwargs
    assert kw["message_name"] == "MSG-1"
    assert "query" not in kw
    assert MARK not in json.dumps(kw, default=str)


def _run(fm, route=None, **job):
    from raven_ai_agent.api import pipeline_v2

    route = route or MagicMock(return_value={"success": True, "response": "ok", "stage": "agent_v2"})
    args = dict(request_id="req493", message_name="MSG-1", channel_id="ch-1", user="agent-user-493")
    args.update(job)
    with patch("raven_ai_agent.api.dispatcher.route", route):
        pipeline_v2.process_command(**args)
    return route


def test_the_worker_reads_the_text_again_and_routes_it(fm, capsys):
    route = _run(fm)
    assert route.call_args.args[0] == MARK
    assert fm._t493["reads"].call_args.args == ("Raven Message", "MSG-1", "text")
    [row] = _audits(fm)
    assert "raw_input" not in row
    assert row["error_text"] == f"length: {len(MARK)}\nref: req493"
    assert MARK not in json.dumps(row)
    out = capsys.readouterr()
    assert MARK not in out.out + out.err
    assert all(MARK not in line for line in fm._t493["lines"])


def test_a_failure_keeps_the_class_not_the_text(fm, capsys):
    route = MagicMock(side_effect=RuntimeError(f"boom {MARK}"))
    _run(fm, route=route)
    [row] = _audits(fm)
    assert row["routing_status"] == "Failed"
    assert row["error_text"] == f"length: {len(MARK)}\nexception: RuntimeError\nref: req493"
    assert MARK not in json.dumps(row) and "boom" not in json.dumps(row)
    out = capsys.readouterr()
    assert MARK not in out.out + out.err
    assert all(MARK not in line and "boom" not in line for line in fm._t493["lines"])


def test_an_old_shape_job_still_runs_with_its_query(fm):
    old = "diagnose SO-00752"
    route = _run(fm, query=old, ack_name="ACK-1")
    assert route.call_args.args[0] == old
    assert not any(c.args[:1] == ("Raven Message",) for c in fm._t493["reads"].call_args_list)
    [row] = _audits(fm)
    assert row["routing_status"] == "Routed"
    assert row["error_text"] == f"length: {len(old)}\nref: req493"
    assert "raw_input" not in row


def test_a_message_that_cannot_be_read_fails_with_a_ref(fm):
    fm._t493["reads"].side_effect = lambda *a, **k: None
    route = _run(fm)
    assert route.call_count == 0
    [row] = _audits(fm)
    assert row["routing_status"] == "Failed"
    assert row["error_text"] == "length: -\nexception: LookupError\nref: req493"
    text = fm._t493["bot"].send_message.call_args.kwargs["text"]
    assert "ref `req493`" in text


def test_settings_unreadable_row_has_field_and_class(fm, monkeypatch):
    from raven_ai_agent.api import ai_settings

    exc = ai_settings.AISettingsUnavailable("default_provider", "not set")
    monkeypatch.setattr(ai_settings, "is_enabled", MagicMock(side_effect=exc))
    monkeypatch.setattr(ai_settings, "report_settings_failure", lambda e: "ref-s")
    _run(fm)
    [row] = _audits(fm)
    assert row["error_text"] == (
        "length: -\nexception: AISettingsUnavailable\nfield: default_provider\nref: req493"
    )


def test_the_hook_does_not_hand_the_text_to_dispatch():
    """api/agent.py calls pipeline_v2.dispatch with the message name only."""
    import ast
    import os

    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "raven_ai_agent", "api", "agent.py")
    with open(path, encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    calls = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and ast.unparse(n.func).endswith("pipeline_v2.dispatch")
    ]
    assert calls, "no dispatch call found"
    for call in calls:
        keywords = {k.arg for k in call.keywords}
        assert "query" not in keywords and len(call.args) == 0
        assert {"message_name", "channel_id"} <= keywords
