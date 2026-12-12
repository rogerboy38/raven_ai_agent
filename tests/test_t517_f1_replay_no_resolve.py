"""TASKS-517 F1 (VM3 m1): a confirmed replay acts only on the planned document.

A bare ``confirm`` replays the stored plan's canonical command. Before, the
replay resolved the order name again; if the planned order was deleted inside
the window, a partial or fuzzy lookup (``_find_sales_order_intelligent`` step
4, ``utils/doc_resolver.py`` LIKE, the router's / task validator's / sales
handler's prefix LIKE) could act on ANOTHER order holding the same number.
Now, on the replay of a stored plan (``chat_guard.replaying()``), the command
takes the planned name and requires that exact document to exist
(``chat_guard.planned``); otherwise it answers ``PLANNED_GONE`` and nothing is
written (the plan was used up when taken). A typed command (``!`` included)
resolves as before.

Here: plan on X, delete X, another order Y with the same four-digit number
present (every resolver would now answer Y): the confirm writes nothing, Y is
untouched, the answer is the refusal, the resolver is not called. And a
confirm whose planned document still exists acts on exactly it (names with
spaces and a tilde: see also tests/test_t511_d1_confirm_spaced_names.py).

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

import json
import types
from unittest.mock import MagicMock

import pytest

from t501_fakes import AUTHOR
from test_t511_d1_confirm_spaced_names import (  # noqa: F401  (w is a fixture)
    AGENTS,
    SPACED,
    TYPED,
    _confirm,
    _rights,
    chat,
    pending,
    w,
)

OTHER = "SO-00226-ZT502 Other Customer"  # holds the same number
TILDE = "SO-00226-ZT501 Inv~ented Customer"


def _cg():
    from raven_ai_agent.api import chat_guard

    return chat_guard


def _delete(world, name=SPACED):
    world.existing.discard(("Sales Order", name))
    world.docs.pop(("Sales Order", name), None)


def _other(world):
    world.add("Sales Order", OTHER, docstatus=0, items=[])
    for pt in ("read", "submit", "write"):
        world.allow("Sales Order", pt, OTHER)


# ------------------------------------------------- the three agent replays ----

def _resolver(who, agent, monkeypatch, answer):
    """Point the command's resolver at ``answer``; the mock, to count calls."""
    mock = MagicMock(return_value=answer)
    if who == "fu":
        monkeypatch.setattr(agent, "_find_sales_order_intelligent", mock)
    elif who == "mfg":
        from raven_ai_agent.agents import manufacturing_agent as ma

        monkeypatch.setattr(ma, "resolve_document_name_safe", lambda dt, n: mock(n))
    else:
        from raven_ai_agent.agents import workflow_orchestrator as wo

        monkeypatch.setattr(wo, "resolve_document_name_safe", lambda dt, n: mock(n))
    return mock


CASES = [
    ("fu", f"delivery for {TYPED}", "create_delivery_note"),
    ("fu", f"invoice {TYPED}", "create_sales_invoice"),
    ("fu", f"submit so {TYPED}", "submit_sales_order"),
    ("mfg", f"create wo from so {TYPED}", "create_work_order_from_so"),
    ("wf", f"run {TYPED}", "run_full_cycle"),
]


@pytest.mark.parametrize("who,text,write", CASES)
def test_a_deleted_planned_order_is_not_replaced_by_another(w, monkeypatch, who, text, write):  # noqa: F811
    agent, m = AGENTS[who](w, monkeypatch)
    chat(agent.process_command, text)
    assert len(pending(w)) == 1
    _delete(w)
    _other(w)
    resolver = _resolver(who, agent, monkeypatch, OTHER)
    out = _confirm(agent)
    assert _cg().PLANNED_GONE in str(out)
    assert not any(x.called for x in m.values()) and w.writes == []
    assert not resolver.called and pending(w) == []
    assert ("Sales Order", OTHER) in w.existing


@pytest.mark.parametrize("who,text,write", CASES)
def test_a_planned_order_that_exists_is_acted_on_without_resolving(w, monkeypatch, who, text, write):  # noqa: F811
    agent, m = AGENTS[who](w, monkeypatch)
    chat(agent.process_command, text)
    _other(w)
    resolver = _resolver(who, agent, monkeypatch, OTHER)
    _confirm(agent)
    assert m[write].call_args.args[0] == SPACED and not resolver.called


def test_the_wo_plan_replay_takes_the_whole_planned_name(w, monkeypatch):  # noqa: F811
    agent, _m = AGENTS["mfg"](w, monkeypatch)
    run = MagicMock(return_value="planned")
    monkeypatch.setattr(agent, "_run_wo_plan", run)
    chat(agent.process_command, f"wo plan {TYPED} each 5")
    canonical = json.loads(pending(w)[0])["canonical"]
    assert canonical == f"wo plan {_cg().name_token(SPACED)}: each 5"
    _delete(w)
    _other(w)
    resolver = _resolver("mfg", agent, monkeypatch, OTHER)
    assert _cg().PLANNED_GONE in str(_confirm(agent))
    assert not run.called and not resolver.called and w.writes == []


def test_the_workflow_create_so_replay_needs_the_planned_quotation(w, monkeypatch):  # noqa: F811
    from raven_ai_agent.agents import workflow_orchestrator as wo

    qtn, other_qtn = "SAL-QTN-2026-00226", "SAL-QTN-2026-00226-1"
    agent, m = AGENTS["wf"](w, monkeypatch)
    for q in (qtn, other_qtn):
        w.add("Quotation", q)
        w.allow("Quotation", "read", q)
    w.allow("Sales Order", "create")
    monkeypatch.setattr(wo, "resolve_document_name_safe", lambda dt, n: n if (dt, n) in w.existing else None)
    chat(agent.process_command, f"create so from {qtn}")
    w.existing.discard(("Quotation", qtn))
    resolver = MagicMock(return_value=other_qtn)
    monkeypatch.setattr(wo, "resolve_document_name_safe", lambda dt, n: resolver(n))
    assert _cg().PLANNED_GONE in str(_confirm(agent))
    assert not m["create_so_from_quotation"].called and not resolver.called


def test_a_typed_bang_command_resolves_as_before(w, monkeypatch):  # noqa: F811
    """Not a replay: a typed ``!`` command keeps its resolver (unchanged)."""
    agent, m = AGENTS["fu"](w, monkeypatch)
    resolver = _resolver("fu", agent, monkeypatch, SPACED)
    chat(agent.process_command, f"!invoice {TYPED}")
    resolver.assert_any_call(TYPED)
    m["create_sales_invoice"].assert_called_once_with(SPACED, from_dn=True)


@pytest.mark.parametrize("who,text,write", CASES)
def test_a_tilde_name_still_replays_exactly(w, monkeypatch, who, text, write):  # noqa: F811
    import sys

    import test_t511_d1_confirm_spaced_names as d1

    monkeypatch.setattr(d1, "SPACED", TILDE)
    agent, m = d1.AGENTS[who](w, monkeypatch)
    chat(agent.process_command, text)
    resolver = _resolver(who, agent, monkeypatch, OTHER)
    _confirm(agent)
    assert m[write].call_args.args[0] == TILDE and not resolver.called
    assert sys.modules["test_t511_d1_confirm_spaced_names"].SPACED == TILDE


# ---------------------------------------------------------- legacy router ----

def _router_world(world, monkeypatch, answer):
    from raven_ai_agent.api import command_router, workflows

    _rights(world)
    world.allow("Delivery Note", "submit")
    world.allow("Work Order", "create")
    resolver = MagicMock(side_effect=lambda token: answer)
    monkeypatch.setattr(command_router.CommandRouterMixin, "_resolve_so", staticmethod(resolver))
    done = []
    for meth in ("create_delivery_note_from_sales_order", "submit_sales_order",
                 "create_work_orders_from_sales_order"):
        monkeypatch.setattr(workflows.WorkflowExecutor, meth,
                            lambda self, so, confirm=False, meth=meth: done.append((meth, so)) or
                            {"success": True, "message": "ok"})
    return resolver, done


def _router_replay(text=None):
    from test_t501_a1_workflow_executor import _Router

    cg = _cg()
    with cg.chat_scope(AUTHOR, "CH-1", "bot", bot="sales_order_bot"):
        if text is not None:
            return _Router().execute_workflow_command(text, channel_id="CH-1")
        msg, _p, reply = cg.entry(AUTHOR, "CH-1", "bot", "confirm")
        assert reply is None
        return _Router().execute_workflow_command(msg, channel_id="CH-1")


ROUTER = [
    f"delivery note from sales order {TYPED}",
    f"submit sales order {TYPED}",
    f"work orders from sales order {TYPED}",
]


@pytest.mark.parametrize("text", ROUTER)
def test_router_replay_of_a_deleted_order_writes_nothing(w, monkeypatch, text):  # noqa: F811
    resolver, done = _router_world(w, monkeypatch, SPACED)
    _router_replay(text)
    assert len(pending(w)) == 1
    _delete(w)
    _other(w)
    resolver.side_effect = lambda token: OTHER
    calls = resolver.call_count
    out = _router_replay()
    assert out == {"success": False, "error": _cg().PLANNED_GONE}
    assert done == [] and resolver.call_count == calls and pending(w) == []


@pytest.mark.parametrize("text", ROUTER)
def test_router_replay_acts_on_the_planned_order(w, monkeypatch, text):  # noqa: F811
    resolver, done = _router_world(w, monkeypatch, SPACED)
    _router_replay(text)
    calls = resolver.call_count
    _other(w)
    resolver.side_effect = lambda token: OTHER
    _router_replay()
    assert [so for _m, so in done] == [SPACED] and resolver.call_count == calls


# --------------------------------------------------------- task validator ----

def _tv(world, monkeypatch, answer):
    import raven_ai_agent.agents.task_validator as tvm

    _rights(world)
    world.allow("Sales Order", "write", SPACED)
    monkeypatch.setattr(tvm, "DataQualityScannerSkill", MagicMock())
    resolver = MagicMock(side_effect=lambda text: types.SimpleNamespace(group=lambda n=0: answer))
    monkeypatch.setattr(tvm, "_resolve_so_name", resolver)
    tv = tvm.TaskValidator()
    sync = MagicMock(side_effect=lambda so, confirm=False: {"success": True, "message": f"Sync Plan {so}"})
    fix = MagicMock(return_value={"success": True, "message": "fixed"})
    monkeypatch.setattr(tv, "_sync_so_from_quotation", sync)
    monkeypatch.setattr(tv, "_handle_fix", fix)
    return tv, resolver, sync, fix


def _tv_replay(tv):
    cg = _cg()
    with cg.chat_scope(AUTHOR, "CH-1", "bot", bot=None):
        msg, _p, reply = cg.entry(AUTHOR, "CH-1", "bot", "confirm")
        assert reply is None
        return tv.handle(msg)


@pytest.mark.parametrize("text", [f"sync so {TYPED}", f"fix {TYPED}"])
def test_validator_replay_of_a_deleted_order_writes_nothing(w, monkeypatch, text):  # noqa: F811
    tv, resolver, sync, fix = _tv(w, monkeypatch, SPACED)
    chat(tv.handle, text)
    assert len(pending(w)) == 1
    _delete(w)
    _other(w)
    resolver.side_effect = lambda t: types.SimpleNamespace(group=lambda n=0: OTHER)
    calls, sync_calls = resolver.call_count, sync.call_count
    out = _tv_replay(tv)
    assert out == {"success": False, "error": _cg().PLANNED_GONE}
    assert resolver.call_count == calls and sync.call_count == sync_calls and not fix.called


@pytest.mark.parametrize("text", [f"sync so {TYPED}", f"fix {TYPED}"])
def test_validator_replay_acts_on_the_planned_order(w, monkeypatch, text):  # noqa: F811
    tv, resolver, sync, fix = _tv(w, monkeypatch, SPACED)
    chat(tv.handle, text)
    calls = resolver.call_count
    _other(w)
    _tv_replay(tv)
    assert resolver.call_count == calls
    if text.startswith("sync"):
        assert sync.call_args == ((SPACED,), {"confirm": True})
    else:
        fix.assert_called_once_with(SPACED, "Sales Order")


# ----------------------------------------------------------- sales handler ----

def _handler_world(world, answer):
    _rights(world)
    world.allow("Material Request", "create")
    world.docs[("Sales Order", SPACED)].update(
        delivery_date=None, customer="C-1",
        items=[types.SimpleNamespace(item_code="FG-1", qty=5, warehouse="WH", delivered_qty=0,
                                     rate=1, name="row-1")])
    world.like = answer

    def get_value(dt, name=None, field=None, *a, **k):
        if dt == "Sales Order" and isinstance(name, dict):
            world.like_calls = getattr(world, "like_calls", 0) + 1
            return world.like
        if dt == "Bin":
            return 0
        return world._get_value(dt, name, field, *a, **k)
    world.db.get_value.side_effect = get_value


def _handler(text=None):
    from test_t501_a4_chat_writes import _router

    cg = _cg()
    with cg.chat_scope(AUTHOR, "CH-1", "bot", bot=None):
        if text is None:
            text, _p, reply = cg.entry(AUTHOR, "CH-1", "bot", "confirm")
            assert reply is None
        return _router(None).execute_workflow_command(text, channel_id="CH-1")


def test_handler_plan_stores_the_order_it_named(w):  # noqa: F811
    _handler_world(w, SPACED)
    out = _handler(f"create material request {TYPED}")
    assert out["requires_confirmation"] is True
    args = json.loads(pending(w)[0])["args"]
    assert args == {"handler": "_handle_sales_commands", "so": SPACED}


def test_handler_replay_of_a_deleted_order_writes_nothing(w):  # noqa: F811
    _handler_world(w, SPACED)
    _handler(f"create material request {TYPED}")
    _delete(w)
    _other(w)
    w.like, calls = OTHER, w.like_calls
    out = _handler()
    assert out == {"success": False, "error": _cg().PLANNED_GONE}
    assert w.writes == [] and w.like_calls == calls and pending(w) == []


def test_handler_replay_acts_on_the_planned_order(w):  # noqa: F811
    _handler_world(w, SPACED)
    _handler(f"create material request {TYPED}")
    _other(w)
    w.like, calls = OTHER, w.like_calls
    _handler()
    assert [(a, d) for a, d, *_r in w.writes] == [("insert", "Material Request")]
    assert w.like_calls == calls


# ------------------------------------------------------------- the marker ----

def test_the_replay_mark_lives_only_inside_its_scope(w, monkeypatch):  # noqa: F811
    cg = _cg()
    agent, _m = AGENTS["fu"](w, monkeypatch)
    chat(agent.process_command, f"invoice {TYPED}")
    with cg.chat_scope(AUTHOR, "CH-1", "bot", bot=None):
        cg.entry(AUTHOR, "CH-1", "bot", "confirm")
        assert cg.replaying() is not None
        cg.drop(AUTHOR, "CH-1")
        assert cg.replaying() is None
    assert cg.replaying() is None
    chat(agent.process_command, f"invoice {TYPED}")
    with cg.chat_scope(AUTHOR, "CH-1", "bot", bot=None):
        cg.entry(AUTHOR, "CH-1", "bot", "confirm")
    with cg.chat_scope(AUTHOR, "CH-1", "bot", bot=None):
        assert cg.replaying() is None  # ended with its scope


def test_planned_outside_a_replay_uses_the_resolver():
    cg = _cg()
    assert cg.planned("Sales Order", TYPED, lambda n: SPACED) == SPACED
    assert cg.planned("Sales Order", TYPED, lambda n: None) == TYPED
    assert cg.planned("Sales Order", TYPED) == TYPED


def test_the_refusal_sentence_is_bilingual_and_names_nothing():
    en, es = _cg().PLANNED_GONE.split(" / ")
    assert "no longer exists" in en and "nothing was changed" in en
    assert "ya no existe" in es and "no se cambió nada" in es


def test_a_mark_set_outside_a_scope_is_not_a_replay_there(w, monkeypatch):  # noqa: F811
    """A taker outside a chat scope (the pre-processor route loop takes
    before its scope): outside chat, ``planned`` still resolves (kills M21)."""
    cg = _cg()
    agent, _m = AGENTS["fu"](w, monkeypatch)
    chat(agent.process_command, f"invoice {TYPED}")
    assert cg.take(AUTHOR, "CH-1", "bot") is not None
    try:
        assert cg.replaying() is None
        assert cg.planned("Sales Order", TYPED, lambda n: SPACED) == SPACED
    finally:
        cg.drop(AUTHOR, "CH-1")


# ------------------------------------------- second read: the opportunity ----

CUST_A, CUST_B = "CUST-A", "CUST-B"


def _opp_world(world, monkeypatch):
    from raven_ai_agent.api import ai_settings

    monkeypatch.setattr(ai_settings, "crm_off_sentence", lambda: None)
    world.add("Customer", CUST_A)
    world.add("Customer", CUST_B)
    world.allow("Opportunity", "create")
    world.like = CUST_A

    def get_value(dt, name=None, field=None, *a, **k):
        if dt == "Customer" and isinstance(name, dict):
            world.like_calls = getattr(world, "like_calls", 0) + 1
            return world.like
        return world._get_value(dt, name, field, *a, **k)
    world.db.get_value.side_effect = get_value


def _opp_rows(world):
    import frappe

    return [c.args[0]["party_name"] for c in frappe.get_doc.call_args_list
            if c.args and isinstance(c.args[0], dict) and c.args[0].get("doctype") == "Opportunity"]


def test_opportunity_plan_stores_the_customer_it_named(w, monkeypatch):  # noqa: F811
    _opp_world(w, monkeypatch)
    out = _handler("create opportunity for Invented")
    assert out["requires_confirmation"] is True and CUST_A in out["preview"]
    assert json.loads(pending(w)[0])["args"] == {"handler": "_handle_sales_commands", "customer": CUST_A}


def test_opportunity_replay_acts_on_the_planned_customer(w, monkeypatch):  # noqa: F811
    _opp_world(w, monkeypatch)
    _handler("create opportunity for Invented")
    w.like, calls = CUST_B, w.like_calls  # the lookup now answers another customer
    _handler()
    assert _opp_rows(w) == [CUST_A] and w.like_calls == calls
    assert [(a, d) for a, d, *_r in w.writes] == [("insert", "Opportunity")]


def test_opportunity_replay_of_a_deleted_customer_writes_nothing(w, monkeypatch):  # noqa: F811
    _opp_world(w, monkeypatch)
    _handler("create opportunity for Invented")
    w.existing.discard(("Customer", CUST_A))
    w.like = CUST_B
    out = _handler()
    assert out == {"success": False, "error": _cg().PLANNED_GONE}
    assert _opp_rows(w) == [] and w.writes == [] and pending(w) == []


# --------------------------------------- second read: empty name, old mark ----

@pytest.mark.parametrize("name", [None, ""])
def test_a_replay_with_no_stored_name_is_refused(w, monkeypatch, name):  # noqa: F811
    """An empty stored name matched ``exists`` answering None (None == None)."""
    cg = _cg()
    agent, _m = AGENTS["fu"](w, monkeypatch)
    chat(agent.process_command, f"invoice {TYPED}")
    with cg.chat_scope(AUTHOR, "CH-1", "bot", bot=None):
        cg.entry(AUTHOR, "CH-1", "bot", "confirm")
        assert cg.replaying() is not None
        with pytest.raises(cg.ChatRefused) as refused:
            cg.planned("Customer", name)
        assert str(refused.value) == cg.PLANNED_GONE


def test_a_take_that_finds_nothing_clears_an_earlier_mark(w, monkeypatch):  # noqa: F811
    """Kills U4: a take that finds no plan, after one that found a plan in the
    same scope, leaves no replay mark."""
    cg = _cg()
    agent, _m = AGENTS["fu"](w, monkeypatch)
    chat(agent.process_command, f"invoice {TYPED}")
    with cg.chat_scope(AUTHOR, "CH-1", "bot", bot=None):
        assert cg.take(AUTHOR, "CH-1", "bot") is not None
        assert cg.replaying() is not None
        assert cg.take(AUTHOR, "CH-1", "bot") is None
        assert cg.replaying() is None
