"""TASKS-541 item 5 (+ SF-a): a reply bot whose mention the router routes is unusable (one error-level line per value
and process); the ai handle then answers as before. The fallback bot itself is today, with no line. DB-free, on the
TASKS-530 site fake."""

from unittest.mock import MagicMock

import pytest

from test_t530_ai_reply_bot import CHOSEN, _run, site  # noqa: F401  (site is the fixture)

LINE = "[AI Agent] AI Agent Settings' reply bot {} is named like a routing key: the ai handle answers as before"
ROUTED = ["sales_order_bot", "payment", "Executive", " pipeline ",  # a key itself
          "AI Helper", "iot sensor", "Executive Bot", "Mfg Assistant"]  # SF-a: a key as the first word


def _exists(site, name):
    """The bot exists with an enabled Raven User: only its name can make it unusable."""
    if name not in site.bots:
        site.existing.add(name)
        site.bot_user[name] = name
        site.raven_users[name] = {"enabled": 1}
        rec = MagicMock(name=name)
        rec.name = name
        rec.send_message.side_effect = lambda **kw: site.sent.append((name, kw)) or f"MSG-{name}"
        site.bots[name] = rec


@pytest.mark.parametrize("name", ROUTED)
def test_the_mention_of_the_name_is_routed_by_the_routers_own_patterns(name):
    from raven_ai_agent.api import agent

    assert agent._routed_as_mention(name)
    assert agent.typed_route("@" + name.strip()) != "v1:-"  # the router's own reading agrees


@pytest.mark.parametrize("name", ["AI Helper", "iot sensor", "Executive Bot", "Mfg Assistant"])
def test_the_measured_names_route_as_the_second_read_found(name):
    from raven_ai_agent.api import agent

    expected = {"AI Helper": "v1:ai", "iot sensor": "v1:iot", "Executive Bot": "v1:executive",
                "Mfg Assistant": "v1:manufacturing"}[name]
    assert agent.typed_route("@" + name) == expected


@pytest.mark.parametrize("name", ROUTED)
def test_a_bot_whose_mention_is_routed_is_unusable_with_one_error_line(site, monkeypatch, name):
    site.setting = name
    _exists(site, name)
    for _ in range(3):
        _run(site, monkeypatch, "@ai what is preventive maintenance", {})
    assert site.senders() == ["iot_sensor_bot"] * 3  # as before
    assert [e for e in site.errors if "reply bot" in e] == [LINE.format(name)]
    assert not [w for w in site.warnings if "reply bot" in w]
    assert not [r for r in site.reads if r[:2] == ("Raven Bot", name)]  # refused before any read of the bot


@pytest.mark.parametrize("name", ["maintenance_bot", "ai_helper", "Helper AI"])
def test_a_name_whose_mention_routes_nothing_is_not_refused(site, monkeypatch, name):
    from raven_ai_agent.api import agent

    assert not agent._routed_as_mention(name) and agent.typed_route("@" + name) == "v1:-"
    site.setting = name
    _exists(site, name)
    _run(site, monkeypatch, "@ai what is preventive maintenance", {})
    assert site.senders() == [name] and not [e for e in site.errors if "reply bot" in e]


@pytest.mark.parametrize("value", ["iot_sensor_bot", "IoT_Sensor_Bot "])
def test_the_fallback_bot_itself_is_today_with_no_line_and_no_read(site, monkeypatch, value):
    site.setting = value
    for text in ("@ai what is preventive maintenance", "@ai kpi dashboard of the week"):
        _run(site, monkeypatch, text, {})
    assert site.senders() == ["iot_sensor_bot", "sales_order_bot"]  # the content rules as with no setting
    assert not [e for e in site.errors + site.warnings if "reply bot" in e]
    assert not [r for r in site.reads if r[0] == "Raven Bot"]


def test_a_usable_bot_with_another_name_still_answers(site, monkeypatch):
    site.setting = CHOSEN
    _run(site, monkeypatch, "@ai what is preventive maintenance", {})
    assert site.senders() == [CHOSEN] and not [e for e in site.errors if "reply bot" in e]
