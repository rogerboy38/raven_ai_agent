"""TASKS-541 item 5: a reply bot named like a routing key is unusable (one error-level line per value and process);
the ai handle then answers as before. DB-free, on the TASKS-530 site fake."""

import pytest

from test_t530_ai_reply_bot import CHOSEN, _run, site  # noqa: F401  (site is the fixture)

LINE = "[AI Agent] AI Agent Settings' reply bot {} is named like a routing key: the ai handle answers as before"


def test_the_routing_keys_are_every_handle_a_mention_routes_by():
    from raven_ai_agent.api import agent

    assert agent.ROUTING_KEYS == frozenset(agent._BOT_MENTIONS) | frozenset(agent._START_MENTIONS)
    assert set(agent.HANDLE_ROUTE) | set(agent.HANDLE_ROUTE.values()) <= agent.ROUTING_KEYS
    assert set(agent._REPLY_BOT) | set(agent._REPLY_BOT.values()) <= agent.ROUTING_KEYS
    assert {"ai", "payment", "sales_order_bot", "iot", "iot_sensor_bot", "workflow"} <= agent.ROUTING_KEYS
    assert CHOSEN not in agent.ROUTING_KEYS


@pytest.mark.parametrize("name", ["sales_order_bot", "payment", "Executive", " pipeline "])
def test_a_bot_named_like_a_routing_key_is_unusable_with_one_error_line(site, monkeypatch, name):
    site.setting = name
    key = name.strip().lower()
    if key not in site.bots:  # the bot exists and is enabled: only its name makes it unusable
        site.existing.add(name)
        site.bot_user[name] = name
        site.raven_users[name] = {"enabled": 1}
        site.bots[name] = site.bots[CHOSEN]
    for _ in range(3):
        _run(site, monkeypatch, "@ai what is preventive maintenance", {})
    assert site.senders() == ["iot_sensor_bot"] * 3  # as before
    assert [e for e in site.errors if "reply bot" in e] == [LINE.format(name)]
    assert not [w for w in site.warnings if "reply bot" in w]
    assert not [r for r in site.reads if r[:2] == ("Raven Bot", name)]  # refused before any read of the bot


def test_a_usable_bot_with_another_name_still_answers(site, monkeypatch):
    site.setting = CHOSEN
    _run(site, monkeypatch, "@ai what is preventive maintenance", {})
    assert site.senders() == [CHOSEN] and not [e for e in site.errors if "reply bot" in e]


def test_a_name_that_only_contains_a_key_is_not_refused(site, monkeypatch):
    from raven_ai_agent.api import agent

    assert "maintenance_bot" not in agent.ROUTING_KEYS and "ai_helper" not in agent.ROUTING_KEYS
    site.setting = CHOSEN  # "maintenance_bot" holds "ai" inside a word: not a routing key
    _run(site, monkeypatch, "@ai hi", {})
    assert site.senders() == [CHOSEN]
