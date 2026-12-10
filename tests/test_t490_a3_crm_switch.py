"""TASKS-490 A3: the Lead, Opportunity and Communication hooks, and the job
the Lead hook queues, run only when ``enabled`` AND the new Check
``crm_hooks_enabled`` are on (default 0, like ``daily_summary_enabled``).

Off (either switch): no provider call (the agents' work methods are
replaced and must not be called), no job queued, no row. ``enabled`` is read
first; off leaves ``crm_hooks_enabled`` unread. A Check that cannot be read
is the existing once-per-hour settings row and nothing else. DB-free; no
provider is reached.
"""

import json
import os
import re

import pytest
from test_t473b_crm_hooks import NAMES, _settings_rows, hooks  # noqa: F401

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "raven_ai_agent")
SETTINGS_JSON = os.path.join(
    PKG, "raven_ai_agent", "doctype", "ai_agent_settings", "ai_agent_settings.json"
)


@pytest.fixture()
def fm(monkeypatch):
    from unittest.mock import MagicMock

    import frappe

    state = {"enabled": 1, "crm_hooks_enabled": 0, "raise": None}
    reads = []

    def gsv(doctype, field, *a, **kw):
        reads.append(field)
        if state["raise"] == field:
            raise RuntimeError("db gone")
        return state.get(field)

    monkeypatch.setattr(frappe, "log_error", MagicMock(name="log_error"), raising=False)
    monkeypatch.setattr(frappe, "enqueue", MagicMock(name="enqueue"), raising=False)
    monkeypatch.setattr(frappe.db, "get_single_value", MagicMock(side_effect=gsv))
    frappe._t490_state, frappe._t490_reads = state, reads
    return frappe


class TestTheField:
    def _doc(self):
        with open(SETTINGS_JSON, encoding="utf-8") as f:
            return json.load(f)

    def test_a_check_default_0_beside_daily_summary(self):
        d = self._doc()
        f = next(x for x in d["fields"] if x["fieldname"] == "crm_hooks_enabled")
        assert f["fieldtype"] == "Check" and f["default"] == "0"
        assert "Lead" in f["label"] and "Opportunity" in f["label"]
        order = d["field_order"]
        assert (
            order.index("crm_hooks_enabled") == order.index("daily_summary_enabled") + 1
        )

    def test_no_collision_with_any_field_the_app_creates(self):
        names = set()
        for dp, dn, fn in os.walk(PKG):
            dn[:] = [x for x in dn if x not in ("tests", "__pycache__")]
            for name in fn:
                if name.endswith(".py") and not name.startswith("test"):
                    with open(os.path.join(dp, name), encoding="utf-8") as fh:
                        names |= set(
                            re.findall(
                                r"[\"']fieldname[\"']\s*:\s*[\"'](\w+)", fh.read()
                            )
                        )
        assert "crm_section" in names  # the detector sees the CRM custom fields
        assert "crm_hooks_enabled" not in names


class TestCrmOffDoesNothing:
    @pytest.mark.parametrize("value", [0, "0", None, "", False])
    @pytest.mark.parametrize("name", NAMES)
    def test_crm_off(self, fm, hooks, name, value):  # noqa: F811
        fm._t490_state["crm_hooks_enabled"] = value
        call, worked = hooks[name]
        call()
        assert not worked(), f"{name} worked with crm_hooks_enabled off"
        assert not fm.enqueue.called
        assert not fm.log_error.called
        assert fm._t490_reads == ["enabled", "crm_hooks_enabled"]

    @pytest.mark.parametrize("name", NAMES)
    def test_enabled_off_reads_no_crm_switch(self, fm, hooks, name):  # noqa: F811
        fm._t490_state.update(enabled=0, crm_hooks_enabled=1)
        call, worked = hooks[name]
        call()
        assert not worked() and not fm.enqueue.called and not fm.log_error.called
        assert fm._t490_reads == ["enabled"]


class TestBothOnWork:
    @pytest.mark.parametrize("name", NAMES)
    def test_on(self, fm, hooks, name):  # noqa: F811
        fm._t490_state["crm_hooks_enabled"] = 1
        call, worked = hooks[name]
        call()
        assert worked(), f"{name} did nothing with both switches on"


class TestUnreadableCrmSwitch:
    @pytest.mark.parametrize("name", NAMES)
    def test_one_row_and_nothing(self, fm, hooks, name):  # noqa: F811
        fm._t490_state["raise"] = "crm_hooks_enabled"
        call, worked = hooks[name]
        call()
        assert not worked() and not fm.enqueue.called
        assert len(_settings_rows(fm)) == 1
