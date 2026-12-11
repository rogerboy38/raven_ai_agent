"""TASKS-501 G3: process_message_v2 and route_to_skill are two routes
("api-v2:process", "api-v2:skill") on one channel ("api-v2"): a plan made
through one entry is not replayed by a confirmation on the other, which
answers "nothing to confirm" (as on V1, a confirmation for another route
leaves that route's plan in place, chat_guard.take).

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

import pytest

from test_t501_f1_v2_api_scope import SO, _entries, w  # noqa: F401  (fixture)


@pytest.mark.parametrize("plan,confirm", [(0, 1), (1, 0)])
def test_a_plan_is_confirmed_only_through_its_own_entry(w, plan, confirm):  # noqa: F811
    from raven_ai_agent.api import chat_guard

    entries = _entries()
    out = entries[plan](f"submit sales order {SO}")
    assert "confirm" in out["response"] and w.calls == []
    assert entries[confirm]("confirm")["response"] == chat_guard.NOTHING_TO_CONFIRM
    assert w.calls == []


def test_the_two_routes(w):  # noqa: F811
    from raven_ai_agent.api import agent_v2

    assert (agent_v2.API_V2_PROCESS, agent_v2.API_V2_SKILL) == ("api-v2:process", "api-v2:skill")
