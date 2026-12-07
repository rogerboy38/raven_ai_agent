"""TASKS-473b (a): the daily summary has its own switch, ``daily_summary_enabled``.

AI Agent Settings gets a new Check field ``daily_summary_enabled``, default 0.
The daily job ``utils.memory.generate_daily_summaries`` runs only when
``enabled`` = 1 AND ``daily_summary_enabled`` = 1. The old field
``generate_daily_summaries`` is hidden and gates nothing; no patch, so the
values a site has stored are not touched.

A value that cannot be read is never on: one Error Log row (E.4) and the job
does nothing.

DB-free (tests/conftest.py mocks frappe). MiniMax is the real provider class
with ``httpx.Client`` replaced by a stub; ``requests`` is refused. No test
opens a socket.
"""

import json
import os
import re
from unittest.mock import MagicMock

import httpx
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "raven_ai_agent")
SETTINGS_JSON = os.path.join(
    PKG, "raven_ai_agent", "doctype", "ai_agent_settings", "ai_agent_settings.json"
)
KEY = "sk-cp-DAILY-KEY-4242"


def _meta():
    with open(SETTINGS_JSON) as f:
        return json.load(f)


def _field(name):
    found = [df for df in _meta()["fields"] if df["fieldname"] == name]
    assert len(found) == 1, f"{name} appears {len(found)} times"
    return found[0]


class SettingsDoc:
    def __init__(self, **fields):
        self.fields = {
            "default_provider": "MiniMax",
            "fallback_provider": "",
            "max_tokens": 2000,
            **fields,
        }
        self.secrets = {"minimax_api_key": KEY}

    def get(self, fieldname, default=None):
        if fieldname in self.secrets:
            return "*" * 8
        return self.fields.get(fieldname, default)

    def get_password(self, fieldname, raise_exception=True):
        return self.secrets[fieldname]

    def __getattr__(self, name):
        if name in ("fields", "secrets"):
            raise AttributeError(name)
        return self.fields.get(name)


@pytest.fixture()
def fm(monkeypatch):
    import frappe
    import requests

    state = {"enabled": 1, "daily": 1, "raise": set(), "old": 1}
    reads = []

    def gsv(doctype, field, *a, **kw):
        reads.append(field)
        if field in state["raise"]:
            raise RuntimeError("db gone")
        return {
            "enabled": state["enabled"],
            "daily_summary_enabled": state["daily"],
            "generate_daily_summaries": state["old"],
        }.get(field)

    def get_single(doctype):
        return SettingsDoc(generate_daily_summaries=state["old"])

    monkeypatch.setattr(
        frappe, "logger", MagicMock(return_value=MagicMock()), raising=False
    )
    monkeypatch.setattr(frappe, "log_error", MagicMock(name="log_error"), raising=False)
    monkeypatch.setattr(
        frappe, "get_single", MagicMock(side_effect=get_single), raising=False
    )
    monkeypatch.setattr(frappe, "get_doc", MagicMock(name="get_doc"), raising=False)
    monkeypatch.setattr(
        frappe, "get_list", MagicMock(return_value=[{"content": "m"}]), raising=False
    )
    monkeypatch.setattr(frappe, "flags", MagicMock(), raising=False)
    monkeypatch.setattr(frappe.db, "get_single_value", MagicMock(side_effect=gsv))
    monkeypatch.setattr(
        frappe.db, "sql", MagicMock(return_value=[MagicMock(user="user-one")])
    )
    monkeypatch.setattr(frappe.db, "commit", MagicMock())

    def no_requests(*a, **kw):
        raise AssertionError("requests was called")

    for verb in ("get", "post", "put", "request"):
        monkeypatch.setattr(requests, verb, no_requests)
    frappe._t473b_state = state
    frappe._t473b_reads = reads
    return frappe


@pytest.fixture()
def sent(monkeypatch):
    from raven_ai_agent.providers import minimax

    out = []

    class Client:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, headers=None, json=None):
            out.append(json)
            req = httpx.Request("POST", "http://provider.invalid/v1/chat/completions")
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "a summary"}}]},
                request=req,
            )

    monkeypatch.setattr(minimax.httpx, "Client", Client)
    return out


def _settings_rows(fm):
    return [
        c.kwargs
        for c in fm.log_error.call_args_list
        if "AI Agent Settings could not be read" in str(c.kwargs.get("title", ""))
    ]


def _run():
    from raven_ai_agent.utils import memory

    memory.generate_daily_summaries()


# ------------------------------------------------------------- the field --
class TestTheJson:
    def test_new_field_is_a_check_defaulting_to_0_and_visible(self):
        df = _field("daily_summary_enabled")
        assert df["fieldtype"] == "Check"
        assert df.get("default") == "0"
        assert not df.get("hidden")

    def test_new_field_sits_after_the_old_one(self):
        order = _meta()["field_order"]
        i = order.index("generate_daily_summaries")
        assert order[i + 1] == "daily_summary_enabled"
        assert order.count("daily_summary_enabled") == 1

    def test_old_field_is_hidden_and_otherwise_unchanged(self):
        df = _field("generate_daily_summaries")
        assert df.get("hidden") == 1
        assert df["fieldtype"] == "Check" and df.get("default") == "1"

    def test_the_description_is_english_and_spanish(self):
        text = _field("daily_summary_enabled").get("description", "")
        assert " / " in text and "Enabled" in text
        assert "resumen" in text and "summary" in text

    def test_a_fresh_install_stores_0(self):
        # installer.init_singles saves the JSON defaults of a Single with no
        # rows (see test_t473_enabled_default.FrappeSite).
        defaults = {
            df["fieldname"]: df["default"]
            for df in _meta()["fields"]
            if df.get("default") not in (None, "")
        }
        assert defaults["daily_summary_enabled"] == "0"
        assert defaults["enabled"] == "0"


class TestNoPatchNoFixture:
    def test_no_patch_names_either_field(self):
        with open(os.path.join(PKG, "patches.txt")) as f:
            patches = [
                ln.split()[0]
                for ln in f
                if ln.strip() and not ln.startswith(("#", "["))
            ]
        for dotted in patches:
            rel = dotted.replace("raven_ai_agent.", "", 1).replace(".", "/")
            path = os.path.join(PKG, rel + ".py")
            if not os.path.exists(path):
                continue
            with open(path) as f:
                text = f.read()
            assert "daily_summary_enabled" not in text, path
            assert "generate_daily_summaries" not in text, path

    def test_settings_are_no_fixture(self):
        with open(os.path.join(PKG, "hooks.py")) as f:
            text = f.read()
        live = [ln for ln in text.splitlines() if ln.strip().startswith("fixtures")]
        assert live and all("AI Agent Settings" not in ln for ln in live)

    def test_no_code_reads_the_old_field_as_a_gate(self):
        hits = []
        for base, _dirs, files in os.walk(PKG):
            if os.sep + "tests" in base:
                continue
            for name in files:
                if not name.endswith(".py"):
                    continue
                path = os.path.join(base, name)
                with open(path, encoding="utf-8") as f:
                    text = f.read()
                for m in re.finditer(
                    r"(?<!memory)\.generate_daily_summaries\b"
                    r"|[\"']generate_daily_summaries[\"']",
                    text,
                ):
                    hits.append(f"{path}:{text[: m.start()].count(chr(10)) + 1}")
        assert hits == []


# --------------------------------------------------------------- the job --
class TestTheJobRunsOnlyWithBothOn:
    @pytest.mark.parametrize("old", [0, 1])
    @pytest.mark.parametrize(
        "enabled, daily, runs",
        [(1, 1, True), (1, 0, False), (0, 1, False), (0, 0, False)],
    )
    def test_matrix(self, fm, sent, enabled, daily, old, runs):
        fm._t473b_state.update(enabled=enabled, daily=daily, old=old)
        _run()
        assert fm.db.sql.called is runs
        assert len(sent) == (1 if runs else 0)
        assert not fm.log_error.called

    @pytest.mark.parametrize("value", [None, "", "0", False])
    def test_never_saved_or_zero_like_new_field_is_off(self, fm, sent, value):
        fm._t473b_state["daily"] = value
        _run()
        assert not fm.db.sql.called and sent == [] and not fm.log_error.called

    @pytest.mark.parametrize("value", ["1", True])
    def test_one_like_new_field_is_on(self, fm, sent, value):
        fm._t473b_state["daily"] = value
        _run()
        assert len(sent) == 1

    def test_off_reads_only_enabled(self, fm, sent):
        fm._t473b_state["enabled"] = 0
        _run()
        assert fm._t473b_reads == ["enabled"]
        assert not fm.get_single.called

    def test_old_field_on_does_not_start_the_job(self, fm, sent):
        fm._t473b_state.update(daily=0, old=1)
        _run()
        assert sent == [] and not fm.db.sql.called and not fm.get_single.called

    def test_old_field_off_does_not_stop_the_job(self, fm, sent):
        fm._t473b_state.update(daily=1, old=0)
        _run()
        assert len(sent) == 1 and sent[0]["model"] == "MiniMax-M3"


class TestUnreadableIsOneRowAndNothing:
    def test_new_field_read_raises(self, fm, sent):
        fm._t473b_state["raise"] = {"daily_summary_enabled"}
        _run()
        rows = _settings_rows(fm)
        assert len(fm.log_error.call_args_list) == 1 and len(rows) == 1
        assert "field: daily_summary_enabled" in rows[0]["message"]
        assert "db gone" not in rows[0]["message"]
        assert not fm.db.sql.called and sent == []

    @pytest.mark.parametrize("value", ["yes", 2, MagicMock()])
    def test_new_field_with_a_strange_value(self, fm, sent, value):
        fm._t473b_state["daily"] = value
        _run()
        assert len(_settings_rows(fm)) == 1 and len(fm.log_error.call_args_list) == 1
        assert not fm.db.sql.called and sent == []

    def test_enabled_read_raises_is_one_row_and_daily_is_not_read(self, fm, sent):
        fm._t473b_state["raise"] = {"enabled"}
        _run()
        rows = _settings_rows(fm)
        assert len(rows) == 1 and "field: enabled" in rows[0]["message"]
        assert fm._t473b_reads == ["enabled"]
        assert sent == []


class TestHelper:
    def test_daily_summary_may_run_is_the_and_of_both(self, fm):
        from raven_ai_agent.api import ai_settings

        for enabled, daily, want in [(1, 1, True), (1, 0, False), (0, 1, False)]:
            fm._t473b_state.update(enabled=enabled, daily=daily)
            assert ai_settings.daily_summary_may_run() is want

    def test_is_enabled_is_unchanged_by_the_new_field(self, fm):
        from raven_ai_agent.api import ai_settings

        fm._t473b_state.update(enabled=1, daily=0)
        assert ai_settings.is_enabled() is True
        assert ai_settings.job_may_run() is True
