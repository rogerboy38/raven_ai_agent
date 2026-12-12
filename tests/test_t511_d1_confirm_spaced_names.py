"""TASKS-511 D1 (site run, F3 regression): the confirm runs the planned
document when its name holds spaces.

On a real site a Sales Order name carries the customer ("SO-00226-<customer
part>"). The plan stores a canonical command with the RESOLVED name; the bare
``confirm`` replays it through the grammar. With F3's name-shape token the
replay stopped at the first space, matched nothing, consumed the plan and
wrote nothing. Now the canonical holds the resolved name percent-encoded as
one token (``chat_guard.name_token``), the token admits ``%``, and the agent
decodes it (``chat_guard.from_token``) before resolving: an exact match, the
planned document itself. The question sentences still give no plan.

Swept as well: the manufacturing ``wo plan`` canonical (same encoding), and
the router's and task validator's canonicals, whose tokens take a full name
already (tested here with a spaced name).

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

from unittest.mock import MagicMock

import pytest

from t501_fakes import AUTHOR
from test_t501_a4_chat_writes import (  # noqa: F401  (w is a fixture)
    FU_WRITES,
    MFG_WRITES,
    _fu,
    _mfg,
    _stub_writes,
    _wf,
    _wf_rights,
    chat,
    pending,
    w,
)

TYPED = "SO-00226"
SPACED = "SO-00226-ZT501 Invented Customer"


def _cg():
    from raven_ai_agent.api import chat_guard

    return chat_guard


def _resolve(name, *a):
    return SPACED if name in (TYPED, SPACED) else None


def _rights(world):
    _wf_rights(world)
    world.add("Sales Order", SPACED)
    for pt in ("read", "submit"):
        world.allow("Sales Order", pt, SPACED)
    world.allow("Sales Invoice", "create")
    world.allow("Delivery Note", "create")


def _confirm(agent, word="confirm"):
    cg = _cg()
    with cg.chat_scope(AUTHOR, "CH-1", "bot", bot=None):
        msg, _pending, reply = cg.entry(AUTHOR, "CH-1", "bot", word)
        assert reply is None, reply
        return agent.process_command(msg)


def _fu_agent(world, monkeypatch):
    _rights(world)
    agent = _fu()
    m = _stub_writes(monkeypatch, agent, *FU_WRITES)
    monkeypatch.setattr(agent, "_find_sales_order_intelligent", MagicMock(side_effect=_resolve))
    monkeypatch.setattr(agent, "get_so_status", MagicMock(return_value={"success": False, "error": "x"}))
    monkeypatch.setattr(agent, "get_next_steps", MagicMock(return_value={"success": False, "error": "x"}))
    return agent, m


def _mfg_agent(world, monkeypatch):
    from raven_ai_agent.agents import manufacturing_agent as ma

    _rights(world)
    monkeypatch.setattr(ma, "resolve_document_name_safe", lambda dt, name: _resolve(name), raising=False)
    agent = _mfg()
    m = _stub_writes(monkeypatch, agent, *MFG_WRITES)
    monkeypatch.setattr(agent, "get_wo_status", MagicMock(return_value={"message": "status"}))
    monkeypatch.setattr(agent, "check_materials_availability", MagicMock(return_value={"message": "m"}))
    return agent, m


def _wf_agent(world, monkeypatch):
    from raven_ai_agent.agents import workflow_orchestrator as wo

    _rights(world)
    world.docs[("Sales Order", SPACED)]["items"] = []
    monkeypatch.setattr(wo, "resolve_document_name_safe", lambda dt, name: _resolve(name))
    agent = _wf()
    m = _stub_writes(monkeypatch, agent, "run_full_cycle", "create_so_from_quotation")
    monkeypatch.setattr(agent, "get_pipeline_status", MagicMock(return_value={"message": "s"}))
    return agent, m


AGENTS = {"fu": _fu_agent, "mfg": _mfg_agent, "wf": _wf_agent}

CASES = [
    ("fu", f"delivery for {TYPED}", "create_delivery_note", (SPACED,), {}),
    ("fu", f"invoice {TYPED}", "create_sales_invoice", (SPACED,), {"from_dn": True}),
    ("fu", f"invoice {TYPED} direct", "create_sales_invoice", (SPACED,), {"from_dn": False}),
    ("fu", f"submit so {TYPED}", "submit_sales_order", (SPACED,), {}),
    ("mfg", f"create wo from so {TYPED}", "create_work_order_from_so", (SPACED,), {"bom": None}),
    ("wf", f"run {TYPED}", "run_full_cycle", (SPACED,),
     {"mfg_bom": None, "sales_bom": None, "skip_steps": None, "lot": None}),
]


@pytest.mark.parametrize("word", ["confirm", "confirmar"])
@pytest.mark.parametrize("who,text,write,args,kwargs", CASES)
def test_the_confirm_runs_the_planned_document(w, monkeypatch, who, text, write, args, kwargs, word):  # noqa: F811
    agent, m = AGENTS[who](w, monkeypatch)
    out = chat(agent.process_command, text)
    assert SPACED in str(out) and len(pending(w)) == 1
    _confirm(agent, word)
    m[write].assert_called_once_with(*args, **kwargs)
    assert pending(w) == []


@pytest.mark.parametrize("who,text,write,args,kwargs", CASES)
def test_the_stored_canonical_is_one_token_of_the_grammar(w, monkeypatch, who, text, write, args, kwargs):  # noqa: F811
    import json

    agent, _m = AGENTS[who](w, monkeypatch)
    chat(agent.process_command, text)
    [raw] = pending(w)
    canonical = json.loads(raw)["canonical"]
    assert " " not in canonical.split("SO-", 1)[1].split(" ")[0]  # the name is one token
    assert _cg().name_token(SPACED) in canonical
    assert _cg().from_token(_cg().name_token(SPACED)) == SPACED


def test_the_bang_form_with_the_typed_id_still_acts(w, monkeypatch):  # noqa: F811
    agent, m = _fu_agent(w, monkeypatch)
    chat(agent.process_command, f"!invoice {TYPED}")
    m["create_sales_invoice"].assert_called_once_with(SPACED, from_dn=True)


@pytest.mark.parametrize("who,text", [
    ("fu", f"si {TYPED} tiene entrega?"),
    ("fu", f"invoice {TYPED} later, not now"),
    ("fu", f"dn {TYPED} ya salio?"),
    ("mfg", f"create wo from so {TYPED} when you can"),
    ("wf", f"run {TYPED} tomorrow maybe"),
])
def test_the_questions_still_give_no_plan(w, monkeypatch, who, text):  # noqa: F811
    agent, m = AGENTS[who](w, monkeypatch)
    chat(agent.process_command, text)
    assert pending(w) == [] and not any(x.called for x in m.values())


def test_the_wo_plan_canonical_replays(w, monkeypatch):  # noqa: F811
    agent, _m = _mfg_agent(w, monkeypatch)
    run = MagicMock(return_value="planned")
    monkeypatch.setattr(agent, "_run_wo_plan", run)
    chat(agent.process_command, f"wo plan {TYPED} each 5")
    assert len(pending(w)) == 1
    _confirm(agent)
    run.assert_called_once_with(SPACED, "each 5")


def test_the_router_canonical_with_a_spaced_name_replays(w, monkeypatch):  # noqa: F811
    """The router's token takes a full name already (swept, unchanged)."""
    from raven_ai_agent.api import command_router, workflows

    _rights(w)
    w.allow("Delivery Note", "submit")
    monkeypatch.setattr(command_router.CommandRouterMixin, "_resolve_so",
                        staticmethod(lambda token: SPACED if token.startswith(TYPED) else token))
    done = []
    monkeypatch.setattr(workflows.WorkflowExecutor, "create_delivery_note_from_sales_order",
                        lambda self, so, confirm=False: done.append(so) or {"success": True, "message": "ok"})
    from test_t501_a1_workflow_executor import _route

    _route(f"delivery note from sales order {TYPED}")
    import json

    [raw] = pending(w)
    canonical = json.loads(raw)["canonical"]
    assert canonical == f"delivery note from sales order {SPACED}"
    _route("!" + canonical)
    assert done == [SPACED]


TILDE = "SO-00226-ZT501 Inv~ented Customer"  # quote() never encodes `~`


@pytest.mark.parametrize("who,text,write,args,kwargs", CASES)
def test_a_resolved_name_with_a_tilde_replays(w, monkeypatch, who, text, write, args, kwargs):  # noqa: F811
    import sys

    monkeypatch.setattr(sys.modules[__name__], "SPACED", TILDE)
    agent, m = AGENTS[who](w, monkeypatch)
    chat(agent.process_command, text)
    assert len(pending(w)) == 1 and "~" in _cg().name_token(TILDE)
    _confirm(agent)
    m[write].assert_called_once_with(TILDE, **kwargs)
    assert pending(w) == []
