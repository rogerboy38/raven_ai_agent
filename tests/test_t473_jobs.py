"""TASKS-473 F.2: the scheduled jobs obey AI Agent Settings.enabled.

The scheduler entries of raven_ai_agent/hooks.py are the daily summary
(``utils.memory.generate_daily_summaries``), the CRM daily digest
(``pipeline_summarizer.run_daily_digest``) and the CRM hourly scan
(``opportunity_mover.scan_stalled_opportunities``). Each checks ``enabled``
first: 0 (or a switch that cannot be read) means nothing is read, nothing is
sent and nothing is posted. The provider calls of the daily summary
(``end_session``) and of the memory analysis (``_analyze_memory_content``) go
through ``llm_call.call_llm``, so a provider error writes its Error Log row
(E.5).

DB-free (tests/conftest.py mocks frappe). MiniMax is the real provider class
with ``httpx.Client`` replaced by a stub; OpenAI's SDK client is a stub. No
test opens a socket.
"""

import ast
import os
from unittest.mock import MagicMock, patch

import httpx
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY = "sk-cp-JOBS-KEY-4444"


class SettingsDoc:
    def __init__(self, **fields):
        self.fields = {
            "default_provider": "MiniMax",
            "fallback_provider": "",
            "max_tokens": 2000,
            "generate_daily_summaries": 1,
            **fields,
        }
        self.secrets = {"minimax_api_key": KEY, "openai_api_key": "sk-openai-JOBS-5555"}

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

    state = {"enabled": 1, "raise": False, "daily": 1, "crm": 1}

    def gsv(doctype, field, *a, **kw):
        if field == "enabled" and state["raise"]:
            raise RuntimeError("db gone")
        return {
            "enabled": state["enabled"],
            "daily_summary_enabled": state["daily"],  # TASKS-473b (a)
            "crm_hooks_enabled": state["crm"],  # TASKS-493 A5: the CRM jobs ask it
            "crm_digest_channel": "chan-crm",
        }.get(field)

    monkeypatch.setattr(
        frappe, "logger", MagicMock(return_value=MagicMock()), raising=False
    )
    monkeypatch.setattr(frappe, "log_error", MagicMock(name="log_error"), raising=False)
    monkeypatch.setattr(
        frappe, "get_single", MagicMock(return_value=SettingsDoc()), raising=False
    )
    monkeypatch.setattr(frappe, "get_doc", MagicMock(name="get_doc"), raising=False)
    monkeypatch.setattr(
        frappe, "get_list", MagicMock(return_value=[{"content": "m"}]), raising=False
    )
    monkeypatch.setattr(frappe, "get_all", MagicMock(return_value=[]), raising=False)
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
    frappe._t473_state = state
    return frappe


@pytest.fixture()
def minimax_stub(monkeypatch):
    from raven_ai_agent.providers import minimax

    sent = []
    state = {"status": 200, "content": "a short summary"}

    class Client:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, headers=None, json=None):
            sent.append({"url": url, "json": json})
            req = httpx.Request("POST", "http://provider.invalid/v1/chat/completions")
            if state["status"] != 200:
                return httpx.Response(state["status"], json={"error": "x"}, request=req)
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": state["content"]}}]},
                request=req,
            )

    monkeypatch.setattr(minimax.httpx, "Client", Client)
    return sent, state


def _rows(fm, title_part):
    return [
        c.kwargs
        for c in fm.log_error.call_args_list
        if title_part in str(c.kwargs.get("title", ""))
    ]


def _stored_memories(fm):
    return [
        c.args[0]
        for c in fm.get_doc.call_args_list
        if c.args
        and isinstance(c.args[0], dict)
        and c.args[0].get("doctype") == "AI Memory"
    ]


# ------------------------------------------------------------ the entries --
class TestTheSchedulerEntries:
    def test_the_three_entries_are_the_ones_gated_here(self):
        with open(os.path.join(ROOT, "raven_ai_agent", "hooks.py")) as f:
            tree = ast.parse(f.read())
        events = next(
            ast.literal_eval(n.value)
            for n in tree.body
            if isinstance(n, ast.Assign)
            and any(
                isinstance(t, ast.Name) and t.id == "scheduler_events"
                for t in n.targets
            )
        )
        entries = sorted(e for group in events.values() for e in group)
        assert entries == [
            "raven_ai_agent.skills.crm_agent.agents.opportunity_mover.scan_stalled_opportunities",
            "raven_ai_agent.skills.crm_agent.agents.pipeline_summarizer.run_daily_digest",
            "raven_ai_agent.utils.memory.generate_daily_summaries",
        ]


# ------------------------------------------------------- daily summaries --
class TestDailySummaryJob:
    @pytest.mark.parametrize("value", [0, "0", None, ""])
    def test_off_does_nothing(self, fm, minimax_stub, value):
        sent, _ = minimax_stub
        fm._t473_state["enabled"] = value
        from raven_ai_agent.utils import memory

        memory.generate_daily_summaries()
        assert not fm.get_single.called, "settings read with the switch off"
        assert not fm.db.sql.called, "memories read with the switch off"
        assert sent == [] and not fm.get_doc.called and not fm.log_error.called

    def test_unreadable_switch_is_one_row_and_nothing_else(self, fm, minimax_stub):
        sent, _ = minimax_stub
        fm._t473_state["raise"] = True
        from raven_ai_agent.utils import memory

        memory.generate_daily_summaries()
        assert len(fm.log_error.call_args_list) == 1
        assert _rows(fm, "AI Agent Settings could not be read")
        assert not fm.db.sql.called and sent == [] and not fm.get_doc.called

    def test_on_asks_the_provider_once_and_stores_the_summary(self, fm, minimax_stub):
        sent, _ = minimax_stub
        from raven_ai_agent.utils import memory

        memory.generate_daily_summaries()
        assert len(sent) == 1
        assert sent[0]["json"]["model"] == "MiniMax-M3"
        stored = _stored_memories(fm)
        assert len(stored) == 1 and stored[0]["content"] == "a short summary"
        assert not fm.log_error.called

    def test_on_with_the_summaries_setting_off_reads_no_memories(
        self, fm, minimax_stub
    ):
        # TASKS-473b (a): the switch is daily_summary_enabled now.
        sent, _ = minimax_stub
        fm._t473_state["daily"] = 0
        from raven_ai_agent.utils import memory

        memory.generate_daily_summaries()
        assert not fm.db.sql.called and sent == []

    def test_provider_error_writes_its_row_and_stores_nothing(self, fm, minimax_stub):
        sent, state = minimax_stub
        state["status"] = 404
        from raven_ai_agent.utils import memory

        memory.generate_daily_summaries()
        assert len(sent) == 1
        rows = _rows(fm, "AI provider error (minimax)")
        assert len(rows) == 1
        assert "status: HTTP 404" in rows[0]["message"]
        assert "model: MiniMax-M3" in rows[0]["message"]
        assert _stored_memories(fm) == []

    def test_openai_error_goes_through_the_logged_call_too(self, fm):
        fm.get_single.return_value = SettingsDoc(
            default_provider="OpenAI", model="gpt-4o"
        )
        err = RuntimeError("denied")
        err.status_code = 401
        client = MagicMock()
        client.chat.completions.create.side_effect = err
        with patch(
            "raven_ai_agent.providers.openai_provider.OpenAI", return_value=client
        ):
            from raven_ai_agent.utils import memory

            memory.generate_daily_summaries()
        assert client.chat.completions.create.call_count == 1
        rows = _rows(fm, "AI provider error (openai)")
        assert len(rows) == 1 and "status: HTTP 401" in rows[0]["message"]
        assert "model: gpt-4o" in rows[0]["message"]
        assert _stored_memories(fm) == []

    def test_settings_that_do_not_load_stop_the_job_with_one_row(
        self, fm, minimax_stub
    ):
        sent, _ = minimax_stub
        fm.get_single.return_value = SettingsDoc(default_provider="")
        from raven_ai_agent.utils import memory

        memory.generate_daily_summaries()
        assert len(_rows(fm, "AI Agent Settings could not be read")) == 1
        assert sent == [] and _stored_memories(fm) == []

    def test_end_session_alone_obeys_the_switch(self, fm, minimax_stub):
        sent, _ = minimax_stub
        from raven_ai_agent.api.agent import RaymondLucyAgent

        agent = RaymondLucyAgent("user-one")
        fm._t473_state["enabled"] = 0
        agent.end_session([{"role": "user", "content": "x"}])
        assert sent == [] and _stored_memories(fm) == []


# --------------------------------------------------------- memory analysis --
class TestMemoryAnalysis:
    def _agent(self):
        from raven_ai_agent.api.agent import RaymondLucyAgent

        return RaymondLucyAgent("user-one")

    def test_on_asks_through_the_logged_call(self, fm, minimax_stub):
        sent, state = minimax_stub
        state["content"] = '{"importance_score": 0.9, "entities": "A", "topics": "B"}'
        out = self._agent()._analyze_memory_content("a fact")
        assert out == {"importance_score": 0.9, "entities": "A", "topics": "B"}
        assert len(sent) == 1 and sent[0]["json"]["model"] == "MiniMax-M3"

    def test_off_sends_nothing_and_gives_neutral_metadata(self, fm, minimax_stub):
        sent, _ = minimax_stub
        agent = self._agent()
        fm._t473_state["enabled"] = 0
        out = agent._analyze_memory_content("a fact")
        assert out == {"importance_score": 0.5, "entities": "", "topics": ""}
        assert sent == []

    def test_provider_error_writes_its_row(self, fm, minimax_stub):
        sent, state = minimax_stub
        state["status"] = 500
        out = self._agent()._analyze_memory_content("a fact")
        assert out["importance_score"] == 0.5
        rows = _rows(fm, "AI provider error (minimax)")
        assert len(rows) == 1 and "status: HTTP 500" in rows[0]["message"]

    def test_no_raw_sdk_call_is_left(self):
        with open(
            os.path.join(ROOT, "raven_ai_agent", "api", "memory_manager.py")
        ) as f:
            assert "chat.completions.create" not in f.read()


# --------------------------------------------------------------- CRM jobs --
class TestCrmJobs:
    @pytest.mark.parametrize("value", [0, None])
    def test_digest_off_reads_and_posts_nothing(self, fm, value):
        fm._t473_state["enabled"] = value
        from raven_ai_agent.skills.crm_agent.agents import pipeline_summarizer

        with patch.object(
            pipeline_summarizer.PipelineSummarizerAgent, "run_now"
        ) as run:
            pipeline_summarizer.run_daily_digest()
        assert not run.called and not fm.get_all.called and not fm.log_error.called

    def test_digest_on_runs(self, fm):
        from raven_ai_agent.skills.crm_agent.agents import pipeline_summarizer

        with patch.object(
            pipeline_summarizer.PipelineSummarizerAgent, "run_now"
        ) as run:
            pipeline_summarizer.run_daily_digest()
        assert run.call_count == 1

    def test_digest_unreadable_switch_is_one_row(self, fm):
        fm._t473_state["raise"] = True
        from raven_ai_agent.skills.crm_agent.agents import pipeline_summarizer

        with patch.object(
            pipeline_summarizer.PipelineSummarizerAgent, "run_now"
        ) as run:
            pipeline_summarizer.run_daily_digest()
        assert not run.called and len(fm.log_error.call_args_list) == 1

    @pytest.mark.parametrize("value", [0, None])
    def test_scan_off_reads_and_moves_nothing(self, fm, value):
        fm._t473_state["enabled"] = value
        from raven_ai_agent.skills.crm_agent.agents import opportunity_mover

        with patch.object(opportunity_mover.OpportunityMoverAgent, "scan") as scan:
            opportunity_mover.scan_stalled_opportunities()
        assert not scan.called and not fm.get_all.called

    def test_scan_on_runs(self, fm):
        from raven_ai_agent.skills.crm_agent.agents import opportunity_mover

        with patch.object(opportunity_mover.OpportunityMoverAgent, "scan") as scan:
            opportunity_mover.scan_stalled_opportunities()
        assert scan.call_count == 1

    def test_scan_unreadable_switch_is_one_row(self, fm):
        fm._t473_state["raise"] = True
        from raven_ai_agent.skills.crm_agent.agents import opportunity_mover

        with patch.object(opportunity_mover.OpportunityMoverAgent, "scan") as scan:
            opportunity_mover.scan_stalled_opportunities()
        assert not scan.called and len(fm.log_error.call_args_list) == 1
