"""TASKS-501 A3 (VM3 major 3; the owner's ruling 3 on REPLY-493): CRM behind
the switch, and CRM reads under the caller's permissions.

- The 18 whitelisted tools under ``skills/crm_agent/tools`` answer one
  bilingual sentence ("CRM agent is off. / El agente CRM está apagado.")
  and touch nothing unless ``enabled`` and ``crm_hooks_enabled`` are both
  1; so do the CRM chat skill's commands, the chat opportunity commands of
  the sales handler, the executive sales view's pipeline and the chat
  context's Lead / Opportunity / Contact reads.
- With the switch on: the four readers go through ``frappe.get_list`` (the
  caller's DocPerm and user permissions) with ``limit`` capped at 100;
  ``find_duplicates`` keeps only Contacts the caller may read; the deal
  coach, the follow-up writer and the lead enricher check read on what they
  load; the follow-up writer takes no ``like`` pattern from the user; the
  chat digest reads with the author's permissions and posts nowhere; the
  chat stage move checks write first.
- ``planner.plan`` has no provider path; ``CRMAgentBase.llm`` still returns "".

DB-free fakes; no provider, no socket.
"""

import ast
import inspect
import os
import sys
import types
from unittest.mock import MagicMock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "raven_ai_agent")
TOOLS = os.path.join(PKG, "skills", "crm_agent", "tools")
OFF = "CRM agent is off. / El agente CRM está apagado."


def _whitelisted():
    out = []
    for f in sorted(os.listdir(TOOLS)):
        if not f.endswith(".py"):
            continue
        tree = ast.parse(open(os.path.join(TOOLS, f), encoding="utf-8").read())
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and any(
                "whitelist" in ast.unparse(d) for d in node.decorator_list
            ):
                out.append((f[:-3], node.name))
    return out


TOOL_FNS = _whitelisted()


def test_there_are_18_whitelisted_crm_tools():
    assert len(TOOL_FNS) == 18


@pytest.fixture()
def crm(monkeypatch):
    """A fake frappe whose every read or write of a document fails the test;
    the switch values are set per test."""
    fr = sys.modules["frappe"]
    sw = {"enabled": 1, "crm_hooks_enabled": 1}
    reads = []

    def get_single_value(doctype, field, *a, **k):
        reads.append(field)
        v = sw.get(field)
        if isinstance(v, Exception):
            raise v
        return v

    touched = MagicMock(name="touched")

    def forbidden(name):
        def f(*a, **k):
            touched(name, *a)
            raise AssertionError(f"{name} with the CRM switch off")

        return f

    monkeypatch.setattr(fr.db, "get_single_value", get_single_value, raising=False)
    monkeypatch.setattr(
        fr, "get_roles", MagicMock(return_value=["AI Agent User"]), raising=False
    )
    monkeypatch.setattr(
        fr, "session", types.SimpleNamespace(user="agent-user-501"), raising=False
    )
    for name in (
        "get_doc",
        "get_all",
        "get_list",
        "new_doc",
        "sendmail",
        "enqueue",
        "has_permission",
    ):
        monkeypatch.setattr(fr, name, forbidden(name), raising=False)
    for name in ("sql", "get_value", "exists", "set_value", "commit"):
        monkeypatch.setattr(fr.db, name, forbidden("db." + name), raising=False)
    from raven_ai_agent.api import error_rows

    rows = MagicMock(name="error rows")
    monkeypatch.setattr(error_rows, "log_error", rows)
    return types.SimpleNamespace(fr=fr, sw=sw, reads=reads, touched=touched, rows=rows)


def _call(mod, fn):
    import importlib

    f = getattr(
        importlib.import_module(f"raven_ai_agent.skills.crm_agent.tools.{mod}"), fn
    )
    args = []
    for p in inspect.signature(f).parameters.values():
        if p.kind in (p.VAR_KEYWORD, p.VAR_POSITIONAL):
            continue
        if p.default is inspect._empty:
            args.append("X-501")
    return f(*args)


@pytest.mark.parametrize("mod,fn", TOOL_FNS, ids=[f"{m}.{f}" for m, f in TOOL_FNS])
@pytest.mark.parametrize("enabled,crm_hooks", [(1, 0), (0, 1), (0, 0), (None, None)])
def test_every_tool_is_off_unless_both_switches_are_on(
    crm, mod, fn, enabled, crm_hooks
):
    crm.sw.update(enabled=enabled, crm_hooks_enabled=crm_hooks)
    out = _call(mod, fn)
    assert out == {"ok": False, "error": OFF, "code": "CRM_AGENT_OFF"}
    assert not crm.touched.called and not crm.rows.called
    if not enabled:
        assert "crm_hooks_enabled" not in crm.reads  # enabled first


@pytest.mark.parametrize("mod,fn", TOOL_FNS[:3])
def test_an_unreadable_switch_is_one_row_and_the_settings_sentence(crm, mod, fn):
    crm.sw["crm_hooks_enabled"] = RuntimeError("db down")
    out = _call(mod, fn)
    assert (
        out["ok"] is False
        and out["code"] == "AI_SETTINGS_UNREADABLE"
        and out["error_ref"] in out["error"]
    )
    assert crm.rows.call_count == 1 and not crm.touched.called


def test_the_role_comes_first(crm, monkeypatch):
    from raven_ai_agent.skills.crm_agent.tools import leads

    monkeypatch.setattr(
        crm.fr, "get_roles", MagicMock(return_value=["Guest"]), raising=False
    )
    crm.sw.update(enabled=0)
    with pytest.raises(Exception) as info:
        leads.list_leads()
    assert getattr(info.value, "http_status_code", None) == 403
    assert crm.reads == []


# ------------------------------------------------------------ switch on --
@pytest.mark.parametrize(
    "mod,fn,dt",
    [
        ("leads", "list_leads", "Lead"),
        ("opportunities", "list_open_opportunities", "Opportunity"),
    ],
)
@pytest.mark.parametrize(
    "asked,used", [(10**6, 100), (20, 20), ("x", 20), (0, 20), (-5, 20), (100, 100)]
)
def test_the_lists_use_get_list_with_a_cap(crm, monkeypatch, mod, fn, dt, asked, used):
    import importlib

    gl = MagicMock(return_value=[])
    monkeypatch.setattr(crm.fr, "get_list", gl, raising=False)
    f = getattr(
        importlib.import_module(f"raven_ai_agent.skills.crm_agent.tools.{mod}"), fn
    )
    assert f(limit=asked) == []
    assert gl.call_args.args[0] == dt and gl.call_args.kwargs["limit"] == used


def test_forecast_sums_the_readable_rows_only(crm, monkeypatch):
    from raven_ai_agent.skills.crm_agent.tools import opportunities

    utils = types.ModuleType("frappe.utils")
    utils.nowdate = lambda: "2026-12-11"
    utils.add_days = lambda d, n: f"{d}+{n}"
    monkeypatch.setitem(sys.modules, "frappe.utils", utils)
    gl = MagicMock(
        return_value=[
            {"currency": "MXN", "opportunity_amount": 100, "probability": 20},
            {"currency": "MXN", "opportunity_amount": 50, "probability": None},
            {"currency": "USD", "opportunity_amount": 10, "probability": 100},
        ]
    )
    monkeypatch.setattr(crm.fr, "get_list", gl, raising=False)
    out = opportunities.forecast(period_days=30)
    assert gl.call_args.args[0] == "Opportunity"
    by = {r["currency"]: r for r in out["by_currency"]}
    assert by["MXN"]["total"] == 150 and by["MXN"]["weighted"] == 45
    assert by["USD"]["total"] == 10 and by["USD"]["weighted"] == 10


def test_find_duplicates_keeps_readable_contacts_only(crm, monkeypatch):
    from raven_ai_agent.api import agent_role
    from raven_ai_agent.skills.crm_agent.tools import contacts

    sql = MagicMock(
        return_value=[
            {"email_id": "shared-a", "dup_count": 3, "contacts": "C-1\nC-2\nC-HIDDEN"},
            {"email_id": "shared-b", "dup_count": 2, "contacts": "C-3\nC-HIDDEN"},
            {"email_id": "shared-c", "dup_count": 2, "contacts": "C-HIDDEN\nC-HIDDEN2"},
        ]
    )
    monkeypatch.setattr(crm.fr.db, "sql", sql, raising=False)
    monkeypatch.setattr(
        agent_role, "may", lambda dt, name, p: dt == "Contact" and "HIDDEN" not in name
    )
    out = contacts.find_duplicates(limit=10**6)
    assert out == [{"email_id": "shared-a", "dup_count": 2, "contacts": "C-1,C-2"}]
    assert sql.call_args.args[1] == {"limit": 100}


# ------------------------------------------------------------ chat skill --
def test_the_chat_skill_answers_the_off_sentence_and_reads_nothing(crm):
    from raven_ai_agent.skills.crm_agent.skill import CRMAgentSkill

    crm.sw["crm_hooks_enabled"] = 0
    for q in (
        "show pipeline",
        "morning brief",
        "next step OPP-0001",
        "draft follow-up for OPP-0001",
        "enrich lead LEAD-0001",
        "move OPP-0001 to Lost",
        "new lead Someone at Firm",
        "crm help",
    ):
        out = CRMAgentSkill().handle(q)
        assert out["handled"] and out["response"] == OFF, q
    assert CRMAgentSkill().handle("nothing about the agent") is None
    assert not crm.touched.called and not crm.rows.called


def test_the_chat_stage_move_needs_write(crm, monkeypatch):
    from raven_ai_agent.api import agent_role
    from raven_ai_agent.skills.crm_agent.skill import CRMAgentSkill
    from raven_ai_agent.skills.crm_agent.tools import opportunities

    mover = MagicMock()
    monkeypatch.setattr(opportunities, "move_stage_internal", mover)
    monkeypatch.setattr(agent_role, "may", lambda *a: False)
    out = CRMAgentSkill().handle("move OPP-0001 to Lost")
    assert (
        "permission" in out["response"].lower() or "permiso" in out["response"].lower()
    )
    assert not mover.called


def test_the_chat_digest_reads_as_the_author_and_posts_nowhere(crm, monkeypatch):
    from raven_ai_agent.skills.crm_agent.agents import pipeline_summarizer as ps
    from raven_ai_agent.skills.crm_agent.skill import CRMAgentSkill

    utils = types.ModuleType("frappe.utils")
    utils.nowdate = lambda: "2026-12-11"
    utils.add_days = lambda d, n: "2026-12-10"
    monkeypatch.setattr(ps, "nowdate", utils.nowdate)
    monkeypatch.setattr(ps, "add_days", utils.add_days)
    gl = MagicMock(return_value=[])
    monkeypatch.setattr(crm.fr, "get_list", gl, raising=False)
    post = MagicMock()
    monkeypatch.setattr(ps.PipelineSummarizerAgent, "_post_to_channel", post)
    monkeypatch.setattr(ps.PipelineSummarizerAgent, "_load_autonomy", lambda self: 1)
    out = CRMAgentSkill().handle("morning brief")
    assert "CRM Daily Digest" in out["response"]
    assert gl.call_count == 3 and not post.called


def test_the_scheduled_digest_still_reads_all_and_posts(monkeypatch):
    import frappe

    from raven_ai_agent.skills.crm_agent.agents import pipeline_summarizer as ps

    monkeypatch.setattr(ps, "nowdate", lambda: "2026-12-11")
    monkeypatch.setattr(ps, "add_days", lambda d, n: "2026-12-10")
    ga = MagicMock(return_value=[])
    monkeypatch.setattr(frappe, "get_all", ga, raising=False)
    post = MagicMock()
    monkeypatch.setattr(ps.PipelineSummarizerAgent, "_post_to_channel", post)
    monkeypatch.setattr(ps.PipelineSummarizerAgent, "_load_autonomy", lambda self: 1)
    ps.PipelineSummarizerAgent().run_now()
    assert ga.call_count == 3 and post.call_count == 1


@pytest.mark.parametrize("exists", [True, False])
def test_the_deal_coach_checks_read_and_answers_alike(crm, monkeypatch, exists):
    from raven_ai_agent.api import agent_role
    from raven_ai_agent.skills.crm_agent.agents.deal_coach import DealCoachAgent

    monkeypatch.setattr(agent_role, "may", lambda *a: False)
    monkeypatch.setattr(DealCoachAgent, "_load_autonomy", lambda self: 1)
    out = DealCoachAgent().next_best_action("OPP-HIDDEN" if exists else "OPP-NOPE")
    assert "not found or not readable" in out
    assert not crm.touched.called


def test_the_follow_up_writer_takes_no_like_pattern(crm, monkeypatch):
    from raven_ai_agent.api import agent_role
    from raven_ai_agent.skills.crm_agent.agents.follow_up_writer import (
        FollowUpWriterAgent,
    )

    asked = []
    monkeypatch.setattr(
        agent_role, "may", lambda dt, name, p: asked.append((dt, name, p)) or False
    )
    monkeypatch.setattr(FollowUpWriterAgent, "_load_autonomy", lambda self: 1)
    out = FollowUpWriterAgent().draft(target="%")
    assert "may read" in out
    assert asked == [("Opportunity", "%", "read"), ("Lead", "%", "read")]
    assert not crm.touched.called
    src = open(
        os.path.join(PKG, "skills", "crm_agent", "agents", "follow_up_writer.py"),
        encoding="utf-8",
    ).read()
    assert '"like"' not in src


def test_the_lead_enricher_checks_read(crm, monkeypatch):
    from raven_ai_agent.api import agent_role
    from raven_ai_agent.skills.crm_agent.agents.lead_enricher import LeadEnricherAgent

    monkeypatch.setattr(agent_role, "may", lambda *a: False)
    monkeypatch.setattr(LeadEnricherAgent, "_load_autonomy", lambda self: 1)
    out = LeadEnricherAgent().enrich("LEAD-HIDDEN")
    assert out == {
        "summary": "⚠️ Lead `LEAD-HIDDEN` not found or not readable. / "
        "Lead `LEAD-HIDDEN` no encontrado o sin permiso de lectura.",
        "applied": False,
    }
    assert not crm.touched.called


# ------------------------------------------------------------ elsewhere --
def test_planner_plan_asks_no_provider(monkeypatch):
    from raven_ai_agent.patterns.crm import planner

    boom = types.ModuleType("raven_ai_agent.providers")
    boom.__getattr__ = lambda name: (_ for _ in ()).throw(
        AssertionError("provider asked")
    )
    monkeypatch.setitem(sys.modules, "raven_ai_agent.providers", boom)
    assert planner.plan(system="s", user="u", steps=3) == ""
    src = open(
        os.path.join(PKG, "patterns", "crm", "planner.py"), encoding="utf-8"
    ).read()
    tree = ast.parse(src)
    fn = next(
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "plan"
    )
    code = ast.unparse(fn)
    assert (
        "providers" not in code and "complete(" not in code and "get_single" not in code
    )


def test_crm_llm_still_returns_nothing():
    from raven_ai_agent.skills.crm_agent.agents.base import CRMAgentBase

    assert CRMAgentBase.llm(object.__new__(CRMAgentBase), "s", "u") == ""


def test_the_chat_opportunity_commands_are_off(crm):
    from raven_ai_agent.api.handlers.sales import SalesMixin

    crm.sw["enabled"] = 0
    for q in ("show opportunities", "create opportunity for Firm"):
        out = SalesMixin()._handle_sales_commands(q, q.lower())
        assert out == {"success": True, "message": OFF}, q
    assert not crm.touched.called


def test_the_chat_context_reads_no_crm_doctype_when_off(crm):
    from raven_ai_agent.api.context_builder import ContextMixin

    crm.sw["crm_hooks_enabled"] = 0
    for dt in ("Lead", "Opportunity", "Contact", "Communication"):
        assert ContextMixin().query_doctype_with_permissions(dt, "show leads") == []
    assert not crm.touched.called


def test_the_executive_pipeline_is_off_or_read_as_the_author(crm, monkeypatch):
    from raven_ai_agent.agents.executive_agent import ExecutiveInsightsAgent

    gl = MagicMock(
        return_value=[
            {"status": "Open", "opportunity_amount": 10},
            {"status": "Open", "opportunity_amount": 5},
            {"status": "Quotation", "opportunity_amount": None},
        ]
    )
    monkeypatch.setattr(crm.fr, "get_list", gl, raising=False)
    rows = {r["status"]: r for r in ExecutiveInsightsAgent._crm_pipeline()}
    assert rows["Open"] == {"status": "Open", "count": 2, "value": 15.0}
    assert gl.call_args.args[0] == "Opportunity"
    src = open(
        os.path.join(PKG, "agents", "executive_agent.py"), encoding="utf-8"
    ).read()
    assert "tabOpportunity" not in src
    assert "crm_off_sentence()" in src
