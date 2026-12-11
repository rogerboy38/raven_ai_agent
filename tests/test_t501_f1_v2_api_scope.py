"""TASKS-501 F1: the two whitelisted V2 entries (process_message_v2,
route_to_skill) run the caller's command inside their chat scope (channel
and route "api-v2"): a write answers its plan only; a bare confirmation
replays that pending command once; with none, it says so.

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

from unittest.mock import MagicMock

import pytest

from t501_fakes import World

SO = "SO-00999"


@pytest.fixture()
def w(monkeypatch):
    world = World(monkeypatch)
    from raven_ai_agent.api import agent_role, agent_v2, ai_settings, command_router, workflows

    monkeypatch.setattr(agent_role, "require_agent_role", lambda: None)
    monkeypatch.setattr(ai_settings, "api_switched_off", lambda: None)
    world.calls = []
    monkeypatch.setattr(workflows.WorkflowExecutor, "submit_sales_order",
                        lambda self, so, confirm=False: world.calls.append(so) or {"success": True, "message": "done"})
    monkeypatch.setattr(command_router.CommandRouterMixin, "_resolve_so", staticmethod(lambda t: t))
    world.allow("Sales Order", "read", SO)
    world.allow("Sales Order", "submit", SO)

    class Agent:
        """Stands for RaymondLucyAgentV2: both entries reach the legacy router."""

        def __init__(self, user, provider_override=None):
            self.router = command_router.CommandRouterMixin()
            self.router.user = user
            self.router._dispatch_handlers = lambda *a, **k: None  # no legacy handler mixins here
            self.skill_router = MagicMock()
            self.skill_router.route.side_effect = lambda q, context=None: {
                "handled": True, "skill": "x", "response": str(self.router.execute_workflow_command(q))}

        def process_query(self, message, history):
            return {"success": True, "response": str(self.router.execute_workflow_command(message))}

    monkeypatch.setattr(agent_v2, "RaymondLucyAgentV2", Agent)
    return world


def _entries():
    from raven_ai_agent.api import agent_v2

    return [lambda m: agent_v2.process_message_v2(m), lambda m: agent_v2.route_to_skill(m)]


@pytest.mark.parametrize("which", [0, 1])
def test_a_write_answers_its_plan_then_one_confirmation_acts(w, which):
    from raven_ai_agent.api import chat_guard

    call = _entries()[which]
    out = call(f"submit sales order {SO}")
    assert w.calls == [] and "confirm" in out["response"]
    assert call("confirm")["success"] is True and w.calls == [SO]
    assert call("confirm")["response"] == chat_guard.NOTHING_TO_CONFIRM and w.calls == [SO]


@pytest.mark.parametrize("which", [0, 1])
def test_confirm_inside_other_text_confirms_nothing(w, which):
    call = _entries()[which]
    call(f"submit sales order {SO}")
    call("confirm please")
    assert w.calls == []


def test_the_v2_entries_do_not_replay_another_route(w):
    from raven_ai_agent.api import chat_guard
    from t501_fakes import AUTHOR

    with chat_guard.chat_scope(AUTHOR, "api-v2", "other"):
        chat_guard.gate(False, "submit_sales_order", {}, f"submit sales order {SO}", "PLAN")
    assert _entries()[0]("confirm")["response"] == chat_guard.NOTHING_TO_CONFIRM and w.calls == []
