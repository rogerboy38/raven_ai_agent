"""TASKS-501 I1: the @ai pre-processor posts each of its replies the same
way the main V1 path does: through the answering Raven Bot, or else as a
Raven Message that names that bot. This covers the COA/DQS results, their
plans and the H4 NOTHING_DONE. Once a pre-processor skill has answered, or
a pre-route plan was taken, the message ends there. Only the skill call is
caught, and NOTHING_DONE is said only when the skill did not run or did not
answer. A reply that fails to post changes nothing else.

The fake Raven here behaves like the site: a bot message with no bot is
saved and then raises "Raven User None not found".

DB-free (tests/conftest.py, tests/t501_fakes.py); no network, no provider.
"""

from unittest.mock import MagicMock

import pytest

from test_t501_h3_pre_scopes import ACTED, _cg, pre  # noqa: F401  (fixture)


@pytest.fixture()
def site(pre, monkeypatch):  # noqa: F811
    """Bot-less bot messages raise after the save; the main @ai router is a
    spy."""
    from raven_ai_agent.api import agent as agent_mod

    pre.botless = []
    real = pre.frappe.get_doc.side_effect

    def get_doc(*a, **k):
        d = real(*a, **k)
        if a and isinstance(a[0], dict) and a[0].get("doctype") == "Raven Message":
            fields = a[0]
            if fields.get("is_bot_message") and not fields.get("bot"):
                def insert(*_a, **_k):
                    pre.botless.append(fields.get("text"))
                    raise RuntimeError("Raven User None not found")
                d.insert = insert
        return d

    pre.frappe.get_doc.side_effect = get_doc
    pre.main = []

    class Main:
        def process_query(self, *a, **k):
            pre.main.append(a)
            return {"success": True, "response": "MAIN ROUTER"}

    monkeypatch.setattr(agent_mod, "RaymondLucyAgent", lambda *a, **k: Main())
    return pre


def _say(w, text):
    before = len(w.chat.sent)
    w.chat.say(text)
    return w.chat.sent[before:]


def test_a_plan_is_posted_once_by_the_bot_and_nothing_falls_through(site):
    out = _say(site, "@ai scan SO-00752")
    assert len(out) == 1 and "PLAN pre write" in out[0]
    assert site.botless == [] and site.main == [] and "MAIN ROUTER" not in str(site.chat.sent)


def test_a_confirmation_with_the_scanner_on_acts_and_says_so_once(site):
    _say(site, "@ai scan SO-00752")
    out = _say(site, "@ai confirm")
    assert ACTED == ["scan SO-00752"] and out == ["acted"]
    assert _cg().NOTHING_DONE not in str(site.chat.sent) and site.botless == [] and site.main == []


def test_a_confirmation_with_the_scanner_off_says_nothing_done_once(site, monkeypatch):
    from raven_ai_agent.skills import framework

    _say(site, "@ai scan SO-00752")
    monkeypatch.setattr(framework, "disabled_skill_codes", lambda: {framework.norm_skill_code("data-quality-scanner")})
    out = _say(site, "@ai confirm")
    assert out == [_cg().NOTHING_DONE] and ACTED == [] and site.botless == [] and site.main == []


def test_a_reply_that_fails_to_post_changes_nothing_else(site, monkeypatch):
    from raven_ai_agent.api import agent as agent_mod

    _say(site, "@ai scan SO-00752")
    broken = MagicMock()
    broken.send_message.side_effect = RuntimeError("post failed")
    monkeypatch.setattr(agent_mod, "_answering_bot", lambda *a, **k: broken)
    site.chat.say("@ai confirm")
    assert ACTED == ["scan SO-00752"] and site.main == [] and site.botless == []
    assert all(c.kwargs.get("text") != _cg().NOTHING_DONE for c in broken.send_message.call_args_list)
    assert broken.send_message.call_count == 1


def test_without_a_bot_the_row_names_the_reply_bot(site, monkeypatch):
    from raven_ai_agent.api import agent as agent_mod

    monkeypatch.setattr(agent_mod, "_answering_bot", lambda *a, **k: None)
    site.chat.say("@ai scan SO-00752")
    rows = [k for (a, dt, _n, k) in site.writes if a == "insert" and dt == "Raven Message"]
    assert site.botless == [] and site.main == []
    named = [d for d in site.frappe.get_doc.call_args_list
             if d.args and isinstance(d.args[0], dict) and d.args[0].get("doctype") == "Raven Message"]
    assert named and named[-1].args[0]["bot"] and rows
