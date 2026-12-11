"""TASKS-501 G7: handles that are aliases of one agent share one V1 route:
@iot = @iot_sensor_bot, @mfg = @manufacturing, @workflow = @orchestrator =
@pipeline. A plan made through one alias is confirmed through another.
Different agents stay different routes (@ai is not @iot, F4).

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

import pytest

from t501_fakes import V1Chat
from test_t501_f4_typed_route import WO, w  # noqa: F401  (fixture)

ALIASES = [("iot", "iot_sensor_bot"), ("manufacturing", "mfg"), ("workflow", "orchestrator"),
           ("workflow", "pipeline")]


@pytest.mark.parametrize("handle,alias", ALIASES)
def test_an_alias_is_its_agents_route(handle, alias):
    from raven_ai_agent.api.agent import typed_route

    assert typed_route(f"@{alias} confirm") == typed_route(f"@{handle} confirm") == f"v1:{handle}"


def test_other_handles_stay_apart():
    from raven_ai_agent.api.agent import typed_route

    routes = {typed_route(f"@{h} confirm") for h in ("ai", "payment", "sales_order_bot", "sales_order_follow_up",
                                                      "rnd_bot", "executive", "iot", "manufacturing", "workflow")}
    assert len(routes) == 9


def test_mfg_confirms_a_manufacturing_plan(w, monkeypatch):  # noqa: F811
    chat = V1Chat(w, monkeypatch)
    assert "confirm" in chat.say(f"@manufacturing submit wo {WO}") and w.submitted == []
    chat.say("@mfg confirm")
    assert w.submitted == [WO]
