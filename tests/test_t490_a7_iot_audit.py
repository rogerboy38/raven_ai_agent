"""TASKS-490 A7: an AI Routing Audit Log row for each @iot provider call.

Success and failure each write one row through the writer V2 uses
(``pipeline_v2.write_audit_row``): request_id = the ref, the channel,
routing_status Executed / Failed, resolved_intent "iot", the duration, and
provider, model, status and ref as lines of error_text; the message it
answers as the reference; no question or answer text. Commands that ask no
provider (help, status) write none. MiniMax answers from an in-process stub.
"""

from unittest.mock import MagicMock

import pytest
from test_t472_iot import (  # noqa: F401
    SettingsDoc,
    _author_holds_the_agent_role,
    _send,
    fm,
    minimax_stub,
)

QUESTION = "what does a DHT22 measure"


def _audit_rows(fm):  # noqa: F811
    return [
        c.args[0]
        for c in fm.get_doc.call_args_list
        if c.args
        and isinstance(c.args[0], dict)
        and c.args[0].get("doctype") == "AI Routing Audit Log"
    ]


def _assert_no_text(row):
    blob = repr(row)
    assert QUESTION.lower() not in blob.lower() and "iot stub answer" not in blob
    assert not row.get("raw_input")


def test_success_is_one_executed_row(fm, minimax_stub):  # noqa: F811
    _send(f"@iot ask {QUESTION}")
    rows = _audit_rows(fm)
    assert len(rows) == 1
    row = rows[0]
    assert row["routing_status"] == "Executed" and row["resolved_intent"] == "iot"
    assert row["source_channel"] == "chan-1"
    assert row["reference_doctype"] == "Raven Message"
    assert row["reference_name"] == "MSG-1"
    assert isinstance(row["latency_ms"], int) and row["latency_ms"] >= 0
    ref = row["request_id"]
    assert row["error_text"] == (
        f"provider: minimax\nmodel: MiniMax-M3\nstatus: ok\nref: {ref}"
        # TASKS-502 A7.4: the number of provider requests
        "\ncalls: 1"
    )
    _assert_no_text(row)


def test_failure_is_one_failed_row_with_the_shown_ref(fm, minimax_stub):  # noqa: F811
    _, state = minimax_stub
    state["status"] = 500
    _send(f"@iot ask {QUESTION}")
    rows = _audit_rows(fm)
    assert len(rows) == 1
    row = rows[0]
    assert row["routing_status"] == "Failed"
    msg = fm.log_error.call_args.kwargs["message"]
    ref = msg.split("ref: ")[1].split("\n")[0]
    assert row["request_id"] == ref
    reply = fm.get_doc.return_value.send_message.call_args.kwargs["text"]
    assert ref in reply
    assert row["error_text"] == (
        f"provider: minimax\nmodel: MiniMax-M3\nstatus: HTTP 500\nref: {ref}"
        # TASKS-502 A7.4: the failed attempt's cause word and the calls
        "\nattempt 1: other\ncalls: 1"
    )
    _assert_no_text(row)


def test_default_and_fallback_both_named(fm, minimax_stub, monkeypatch):  # noqa: F811
    from raven_ai_agent.providers import openai_provider

    _, state = minimax_stub
    state["status"] = 404
    fm.get_single = MagicMock(return_value=SettingsDoc(fallback_provider="OpenAI"))
    client = MagicMock()
    client.chat.completions.create.side_effect = RuntimeError("down")
    monkeypatch.setattr(openai_provider, "OpenAI", lambda **kw: client)
    _send("@iot ask hi")
    (row,) = _audit_rows(fm)
    lines = row["error_text"].split("\n")
    assert lines[0] == "provider: minimax" and "status: HTTP 404" in lines
    # TASKS-502 A7.4: after the ref, one line per failed attempt and the calls
    assert "provider: openai" in lines and lines[-4].startswith("ref: ")
    assert lines[-3:] == ["attempt 1: other", "attempt 2: other", "calls: 2"]


@pytest.mark.parametrize("cmd", ["help", "status"])
def test_no_provider_call_no_row(fm, minimax_stub, cmd):  # noqa: F811
    _send(f"@iot {cmd}")
    assert _audit_rows(fm) == []


def test_an_audit_insert_that_fails_does_not_stop_the_reply(fm, minimax_stub):  # noqa: F811
    fm.get_doc.return_value.insert.side_effect = RuntimeError("db")
    _send(f"@iot ask {QUESTION}")
    reply = fm.get_doc.return_value.send_message.call_args.kwargs["text"]
    assert reply == "iot stub answer"


def test_v2_uses_the_same_writer():
    import inspect

    from raven_ai_agent.api import pipeline_v2

    src = inspect.getsource(pipeline_v2.process_command)
    assert "write_audit_row(" in src and "AI Routing Audit Log" not in src
