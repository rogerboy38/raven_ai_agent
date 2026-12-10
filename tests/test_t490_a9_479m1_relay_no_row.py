"""TASKS-490 A9, VM3 479 m1: while AI Agent Settings cannot be read, a
guest call to the OpenAI call-back relay is refused (503) and writes no
row; the read is row-free (``is_enabled``, not ``job_may_run``)."""

import inspect
from unittest.mock import MagicMock

import pytest


@pytest.fixture()
def relay(monkeypatch):
    import frappe

    from raven_ai_agent.api import error_rows, openai_webhook

    monkeypatch.setattr(frappe, "log_error", MagicMock(name="log_error"), raising=False)
    monkeypatch.setattr(error_rows, "log_error", MagicMock(name="rows"))
    monkeypatch.setattr(frappe.local, "response", {}, raising=False)
    return frappe, openai_webhook, error_rows


@pytest.mark.parametrize("value", ["raise", "bad"])
def test_unreadable_is_503_and_no_row(relay, monkeypatch, value):
    frappe, mod, rows = relay

    def gsv(*a, **k):
        if value == "raise":
            raise RuntimeError("db gone")
        return "maybe"  # not a check value

    monkeypatch.setattr(frappe.db, "get_single_value", MagicMock(side_effect=gsv))
    assert mod._relay_switched_off() == {
        "status": "refused",
        "reason": "AI agent switched off",
    }
    assert frappe.local.response["http_status_code"] == 503
    assert not frappe.log_error.called and not rows.log_error.called


@pytest.mark.parametrize("value,off", [(1, False), (0, True), (None, True)])
def test_readable_switch(relay, monkeypatch, value, off):
    frappe, mod, rows = relay
    monkeypatch.setattr(frappe.db, "get_single_value", MagicMock(return_value=value))
    assert (mod._relay_switched_off() is not None) is off
    assert not rows.log_error.called


def test_the_read_is_row_free():
    from raven_ai_agent.api import openai_webhook

    src = inspect.getsource(openai_webhook._relay_switched_off)
    assert "job_may_run(" not in src and "report_settings_failure(" not in src
    assert "is_enabled()" in src
