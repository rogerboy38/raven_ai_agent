"""TASKS-501 F4: on V1 the pending command is keyed by the handle the author
typed, not by the bot that replies (@ai and @iot both reply as
iot_sensor_bot): "@iot confirm" cannot confirm a plan queued by "@ai …".

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

import pytest

from t501_fakes import V1Chat, World

WO = "MFG-WO-00777"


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


def test_ai_and_iot_are_two_routes():
    from raven_ai_agent.api.agent import typed_route

    assert typed_route("@ai submit wo MFG-WO-1") == typed_route("@ai confirm") == "v1:ai"
    assert typed_route("@iot confirm") == "v1:iot" != typed_route("@ai confirm")
    assert typed_route("@iot_sensor_bot confirm") != typed_route("@ai confirm")  # G7: aliases share one


def test_iot_confirm_does_not_confirm_an_ai_plan(w, monkeypatch):
    from raven_ai_agent.api import chat_guard

    chat = V1Chat(w, monkeypatch)
    assert "confirm" in chat.say(f"@ai submit wo {WO}") and w.submitted == []
    assert chat.say("@iot confirm") == chat_guard.NOTHING_TO_CONFIRM and w.submitted == []
    # TASKS-501 G9: the confirmation for another route dropped the plan
    assert chat.say("@ai confirm") == chat_guard.NOTHING_TO_CONFIRM and w.submitted == []
