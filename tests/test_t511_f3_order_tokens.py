"""TASKS-511 F3: the order id of a write command is held to its name shape.

The follow-up, manufacturing and workflow grammars took any trailing words
into the order token, so a question became a write plan one ``confirm``
away ("si <SO> tiene entrega?" was an invoice plan). Now the token is
``(?:SO-|SAL-ORD-)[\\w.-]+``; in the workflow grammar only its option words
follow. The bare ``si`` alias of the invoice command is dropped (``invoice``,
``factura`` and ``sales invoice`` stay). The exact commands still plan.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

from unittest.mock import MagicMock

import pytest

from test_t501_a4_chat_writes import (  # noqa: F401  (w is a fixture)
    FU_WRITES,
    MFG_WRITES,
    SO,
    _fu,
    _mfg,
    _stub_writes,
    _wf,
    _wf_rights,
    chat,
    pending,
    w,
)


def _rights(world):
    _wf_rights(world)  # Sales Order read, every step right
    world.allow("Sales Invoice", "create")
    world.allow("Delivery Note", "create")
    world.allow("Sales Order", "submit", SO)


def _fu_agent(world, monkeypatch):
    _rights(world)
    agent = _fu()
    m = _stub_writes(monkeypatch, agent, *FU_WRITES)
    monkeypatch.setattr(agent, "_find_sales_order_intelligent", MagicMock(return_value=SO))
    monkeypatch.setattr(agent, "get_so_status", MagicMock(return_value={"success": False, "error": "x"}))
    monkeypatch.setattr(agent, "get_next_steps", MagicMock(return_value={"success": False, "error": "x"}))
    return agent, m


def _mfg_agent(world, monkeypatch):
    from raven_ai_agent.agents import manufacturing_agent as ma

    _rights(world)
    monkeypatch.setattr(ma, "resolve_document_name_safe", lambda dt, name: SO, raising=False)
    agent = _mfg()
    m = _stub_writes(monkeypatch, agent, *MFG_WRITES)
    monkeypatch.setattr(agent, "get_wo_status", MagicMock(return_value={"message": "status"}))
    monkeypatch.setattr(agent, "check_materials_availability", MagicMock(return_value={"message": "m"}))
    return agent, m


def _wf_agent(world, monkeypatch):
    from raven_ai_agent.agents import workflow_orchestrator as wo

    _rights(world)
    # the site's resolver falls back to a LIKE on the digits: the plan names the order
    monkeypatch.setattr(wo, "resolve_document_name_safe", lambda dt, name: SO)
    agent = _wf()
    m = _stub_writes(monkeypatch, agent, "run_full_cycle", "create_so_from_quotation")
    monkeypatch.setattr(agent, "get_pipeline_status", MagicMock(return_value={"message": "s"}))
    return agent, m


AGENTS = {"fu": _fu_agent, "mfg": _mfg_agent, "wf": _wf_agent}

QUESTIONS = [
    ("fu", f"si {SO} tiene entrega?"),
    ("fu", f"invoice {SO} later, not now"),
    ("fu", f"dn {SO} ya salio?"),
    ("mfg", f"create wo from so {SO} when you can"),
    ("wf", f"run {SO} tomorrow maybe"),
    # VM3's other examples of the same kind
    ("fu", f"factura {SO} por favor no"),
    ("fu", f"entregar {SO} cuando?"),
    ("fu", f"submit so {SO} ? no wait"),
    # punctuation glued to the id is not part of a name (mutants F3.6/F3.7)
    ("fu", f"dn {SO}?"),
    ("mfg", f"create wo from so {SO}?"),
    ("wf", f"run {SO}?"),
]


@pytest.mark.parametrize("who,text", QUESTIONS)
def test_a_question_gives_no_write_plan(w, monkeypatch, who, text):  # noqa: F811
    agent, m = AGENTS[who](w, monkeypatch)
    chat(agent.process_command, text)
    assert pending(w) == [] and not any(x.called for x in m.values()) and w.writes == []


@pytest.mark.parametrize("who,text", QUESTIONS)
def test_a_question_with_the_prefix_does_not_act(w, monkeypatch, who, text):  # noqa: F811
    agent, m = AGENTS[who](w, monkeypatch)
    chat(agent.process_command, "!" + text)
    assert not any(x.called for x in m.values()) and w.writes == []


EXACT = [
    ("fu", f"invoice {SO}", "create_sales_invoice"),
    ("fu", f"sales invoice {SO} direct", "create_sales_invoice"),
    ("fu", f"factura {SO}", "create_sales_invoice"),
    ("fu", f"dn {SO}", "create_delivery_note"),
    ("fu", f"submit so {SO}", "submit_sales_order"),
    ("mfg", f"create wo from so {SO}", "create_work_order_from_so"),
    ("wf", f"run {SO}", "run_full_cycle"),
    ("wf", f"run {SO} skip 1,2", "run_full_cycle"),
    ("wf", f"run {SO} lot L-1", "run_full_cycle"),
]


@pytest.mark.parametrize("who,text,write", EXACT)
def test_the_exact_commands_still_plan_then_act(w, monkeypatch, who, text, write):  # noqa: F811
    agent, m = AGENTS[who](w, monkeypatch)
    out = chat(agent.process_command, text)
    assert "Plan" in str(out) and len(pending(w)) == 1 and not m[write].called
    chat(agent.process_command, "!" + text)
    assert m[write].called


@pytest.mark.parametrize("so", ["SO-00752", "SAL-ORD-2026-00012", "SO-00752.1", "SO-00752-1"])
def test_the_token_takes_a_whole_name(so):
    from raven_ai_agent.agents.sales_order_followup_agent import SalesOrderFollowupAgent
    from raven_ai_agent.api import chat_guard

    pat = dict(SalesOrderFollowupAgent.WRITE_GRAMMAR)["invoice"]
    assert chat_guard.fullmatch(pat, f"invoice {so}").group("so") == so


def test_the_bare_si_alias_is_gone():
    from raven_ai_agent.agents.sales_order_followup_agent import SalesOrderFollowupAgent
    from raven_ai_agent.api import chat_guard

    pats = [p for _, p in SalesOrderFollowupAgent.WRITE_GRAMMAR]
    assert not any(chat_guard.fullmatch(p, f"si {SO}") for p in pats)
    assert any(chat_guard.fullmatch(p, f"sales invoice {SO}") for p in pats)
