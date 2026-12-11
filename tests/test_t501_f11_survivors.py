"""TASKS-501 F11: tests for the mutants the second reader saw survive.

- the four agents' write grammar is a whole command: text around a write
  command plans nothing and stores nothing (GR1-GR4: fullmatch -> search);
- require_system_manager refuses a non-System-Manager (CG17);
- end to end, V1 (the Raven hook) and V2 (the pipeline job): "confirm
  please" confirms nothing, and a bare confirmation on another route
  replays nothing (V1a, V2a).

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

import pytest

from t501_fakes import AUTHOR, V1Chat, World

WO = "MFG-WO-00777"
SO = "SO-00752"
PE = "ACC-PAY-2026-00001"
SI = "ACC-SINV-2026-00001"


@pytest.fixture()
def w(monkeypatch):
    world = World(monkeypatch)
    world.allow("Work Order", "read", WO)
    world.allow("Work Order", "submit", WO)
    from raven_ai_agent.agents.manufacturing_agent import ManufacturingAgent

    world.submitted = []
    monkeypatch.setattr(ManufacturingAgent, "submit_work_order",
                        lambda self, wo: world.submitted.append(wo) or {"success": True, "message": "submitted"})
    return world


def _cg():
    from raven_ai_agent.api import chat_guard

    return chat_guard


def _pending(w):
    return [k for k in w.cache.data if k.startswith("raven_chat_pending:")]


def _agent(name):
    from raven_ai_agent.agents.manufacturing_agent import ManufacturingAgent
    from raven_ai_agent.agents.payment_agent import PaymentAgent
    from raven_ai_agent.agents.sales_order_followup_agent import SalesOrderFollowupAgent
    from raven_ai_agent.agents.workflow_orchestrator import WorkflowOrchestrator

    return {"mfg": ManufacturingAgent, "pay": PaymentAgent, "fu": SalesOrderFollowupAgent,
            "wf": WorkflowOrchestrator}[name](AUTHOR)


@pytest.mark.parametrize("name,text", [
    ("mfg", f"please submit wo {WO}"),
    ("mfg", f"could you finish {WO}"),
    ("pay", f"should we cancel {PE}"),
    ("pay", f"why did we pay {SI}"),
    ("fu", f"please submit so {SO}"),
    ("fu", f"tell me the invoice for {SO}"),
    ("wf", f"please run {SO}"),
    ("wf", f"can you dry run {SO}"),
])
def test_text_around_a_write_command_plans_nothing(w, name, text):
    for dt, pt in [("Sales Order", "read"), ("Sales Order", "submit"), ("Payment Entry", "read"),
                   ("Payment Entry", "cancel"), ("Sales Invoice", "read"), ("Payment Entry", "create")]:
        w.allow(dt, pt)
    agent = _agent(name)
    assert agent._write_command(False, text) is None
    with _cg().chat_scope(AUTHOR, "CH-1", "r"):
        out = agent.process_command(text)
    assert "Nothing has been changed yet" not in str(out) and not _pending(w)


@pytest.mark.parametrize("roles,ok", [(["AI Agent User"], False), (["AI Agent User", "System Manager"], True),
                                      ([], False)])
def test_require_system_manager(w, roles, ok):
    w.roles[:] = roles
    with _cg().chat_scope(AUTHOR, "CH-1", "r"):
        if ok:
            _cg().require_system_manager()
        else:
            with pytest.raises(_cg().ChatRefused):
                _cg().require_system_manager()


# ----------------------------------------------------------- V1 end to end ----

def test_v1_confirm_please_confirms_nothing(w, monkeypatch):
    chat = V1Chat(w, monkeypatch)
    chat.say(f"@manufacturing submit wo {WO}")
    monkeypatch.setattr("raven_ai_agent.agents.manufacturing_agent.ManufacturingAgent.process_command",
                        lambda self, q: "answered")
    chat.say("@manufacturing confirm please")
    assert w.submitted == []


def test_v1_another_route_replays_nothing(w, monkeypatch):
    chat = V1Chat(w, monkeypatch)
    chat.say(f"@manufacturing submit wo {WO}")
    assert chat.say("@payment confirm") == _cg().NOTHING_TO_CONFIRM and w.submitted == []
    # TASKS-501 G9: that confirmation dropped the plan
    assert chat.say("@manufacturing confirm") == _cg().NOTHING_TO_CONFIRM and w.submitted == []


# ----------------------------------------------------------- V2 end to end ----

@pytest.fixture()
def v2(w, monkeypatch):
    from raven_ai_agent.api import ai_settings, dispatcher, pipeline_v2

    monkeypatch.setattr(ai_settings, "is_enabled", lambda *a, **k: True)
    replies = []
    monkeypatch.setattr(pipeline_v2, "_insert_bot_message", lambda ch, text, bot=None: replies.append(text))
    monkeypatch.setattr(pipeline_v2, "write_audit_row", lambda *a, **k: None)

    def route(query, user):
        """V2 stage 4: the manufacturing agent, as a routed command."""
        return {"success": True, "response": str(_agent("mfg").process_command(query))}

    monkeypatch.setattr(dispatcher, "route", route)

    names = iter(range(1, 1000))

    def say(text, bot="iot_sensor_bot"):
        # TASKS-501 H5: as the Raven hook does, each message (its own name)
        # is noted as the author's latest before its job runs
        name = f"M-{next(names)}"
        _cg().note_message(AUTHOR, "CH-1", name)
        pipeline_v2.process_command(request_id="R", message_name=name, channel_id="CH-1", query=text,
                                    user=AUTHOR, bot_name=bot)
        return replies[-1]

    return say


def test_v2_confirm_please_confirms_nothing(w, v2):
    assert "confirm" in v2(f"submit wo {WO}")
    v2("confirm please")
    assert w.submitted == []
    assert v2("confirm") == _cg().NOTHING_TO_CONFIRM and w.submitted == []


def test_v2_another_route_replays_nothing_and_drops_the_plan(w, v2):
    v2(f"submit wo {WO}")
    assert v2("confirm", bot="other_bot") == _cg().NOTHING_TO_CONFIRM and w.submitted == []
    # TASKS-501 G9: that confirmation dropped the plan
    assert v2("confirm") == _cg().NOTHING_TO_CONFIRM and w.submitted == []
