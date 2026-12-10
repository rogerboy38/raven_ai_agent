"""TASKS-475e ruling 8: ``@ai`` routes wherever it stands in the message.

``api/agent.py``: ``@ai`` moved from the mentions read at the start
(``_START_MENTIONS``, now ``@payment`` only) to the ones read anywhere
(``_BOT_MENTIONS``), with the same matcher and boundary rule as the bot
handles (``_MENTION_RE``): not inside a word or an e-mail-shaped text
(``x@ai.com``, ``name@ai``, ``@aircraft``, ``@ai-bot``, ``@ai.invalid``).

The query passed on is the text with every ``@ai`` mention (and the spaces
after it) removed, stripped (``_ai_query``), as the bot handles' text is
passed on without the handle; "@ai payment ..." anywhere still goes to the
payment agent with "@ai payment" removed. When a message mentions @ai and a
bot handle, @ai's branch is taken, as it is the first branch of the routing
(the bot handles among themselves were already first-match in that order).

Ruling 1 holds for a mid-message @ai: an author without the role gets the
no-access reply. DB-free; every agent, router and provider is a stub.
"""

from contextlib import ExitStack
from unittest.mock import patch

import pytest
from test_t475e_r1_chat_role import AGENTS, CHAT_REFUSAL, _msg, _replies, fm  # noqa: F401


def _run(fm, text, roles=("AI Agent User",), v2=0):  # noqa: F811
    from raven_ai_agent.api import agent as agent_mod

    fm._r1["state"]["roles"] = list(roles)
    fm._r1["state"]["v2"] = v2
    with ExitStack() as stack:
        mocks = {n: stack.enter_context(patch(t)) for n, t in AGENTS.items()}
        for n in ("followup", "rnd", "executive", "mfg", "payment", "workflow"):
            mocks[n].return_value.process_command.return_value = "stub answer"
        mocks["iot"].return_value.process_command.return_value = {
            "success": True,
            "response": "stub answer",
        }
        mocks["router"].return_value.route.return_value = {
            "handled": True,
            "response": "stub answer",
            "skill": "stub",
        }
        mocks["scanner"].return_value.handle.return_value = {
            "handled": True,
            "response": "stub scan",
        }
        agent_mod.handle_raven_message_internal(_msg(text), "after_insert")
    return mocks


def _reached(mocks):
    return {n for n, m in mocks.items() if m.called}


ANYWHERE = [
    ("please @ai what are my open orders", "please what are my open orders"),
    ("@ai what are my open orders", "what are my open orders"),
    ("what are my open orders @ai", "what are my open orders"),
    ("ok @AI, list my orders", "ok , list my orders"),
    ("(@ai) list my orders", "() list my orders"),
    ("Hi team\n@ai list my orders", "Hi team\nlist my orders"),
    ("@ai list @ai my orders", "list my orders"),
]

NOT_ADDRESSED = [
    "mail x@ai.com about it",
    "name@ai",
    "write to @ai.invalid",
    "x.@ai status",
    "@aircraft parts",
    "@ai-bot status",
    "@ai_x status",
    "ai list my orders",
    "said@ai",
]


class TestTheGate:
    @pytest.mark.parametrize("text,_q", ANYWHERE)
    def test_addressed_anywhere(self, text, _q):
        from raven_ai_agent.api.agent import _agent_addressed

        assert _agent_addressed(text) is True

    @pytest.mark.parametrize("text", NOT_ADDRESSED)
    def test_boundary_rule_kept(self, text):
        from raven_ai_agent.api.agent import _agent_addressed

        assert _agent_addressed(text) is False

    def test_html_paragraphs(self):
        from raven_ai_agent.api.agent import _agent_addressed, _message_plain_text

        assert _agent_addressed(_message_plain_text("<p>Hi team</p><p>@ai status</p>"))

    @pytest.mark.parametrize("text,query", ANYWHERE)
    def test_the_query_is_the_text_without_the_handle(self, text, query):
        from raven_ai_agent.api.agent import _ai_query

        assert _ai_query(text) == query

    def test_payment_stays_a_start_mention(self):
        from raven_ai_agent.api.agent import _agent_addressed

        assert _agent_addressed("@payment ACC-PAY-0001")
        assert not _agent_addressed("hello @payment")


class TestRouting:
    @pytest.mark.parametrize("text,query", ANYWHERE)
    def test_routed_with_the_query(self, fm, text, query):  # noqa: F811
        mocks = _run(fm, text)
        assert _reached(mocks) == {"router"}
        mocks["router"].return_value.route.assert_called_once_with(query)

    def test_v2_dispatch_gets_the_query(self, fm):  # noqa: F811
        mocks = _run(fm, "please @ai what are my open orders", v2=1)
        assert _reached(mocks) == {"v2_dispatch"}
        kw = mocks["v2_dispatch"].call_args.kwargs
        assert "query" not in kw  # TASKS-493 A3: the worker reads the text again
        from raven_ai_agent.api.agent import _ai_query, _message_plain_text

        assert _ai_query(_message_plain_text("please @ai what are my open orders")) == (
            "please what are my open orders"
        )

    def test_mid_message_scan_goes_to_the_scanner(self, fm):  # noqa: F811
        mocks = _run(fm, "team, @ai scan SO-00123")
        assert _reached(mocks) == {"scanner"}
        assert mocks["scanner"].return_value.handle.call_args.args[0] == (
            "team, scan SO-00123"
        )

    def test_mid_message_payment(self, fm):  # noqa: F811
        mocks = _run(fm, "hey @ai payment ACC-PAY-0001")
        assert "payment" in _reached(mocks)
        mocks["payment"].return_value.process_command.assert_called_once_with(
            "hey ACC-PAY-0001"
        )

    def test_ai_wins_over_a_bot_handle(self, fm):  # noqa: F811
        mocks = _run(fm, "@executive summary, cc @ai")
        assert _reached(mocks) == {"router"}
        assert not mocks["executive"].called

    @pytest.mark.parametrize("text", NOT_ADDRESSED)
    def test_not_routed_and_nothing_read(self, fm, text):  # noqa: F811
        mocks = _run(fm, text)
        assert _reached(mocks) == set()
        assert _replies(fm) == []
        fm.db.get_single_value.assert_not_called()
        assert fm._r1["state"]["role_reads"] == []

    def test_mid_message_ai_needs_the_role(self, fm):  # noqa: F811
        mocks = _run(fm, "please @ai what are my open orders", roles=())
        assert _reached(mocks) == set()
        assert [r[2] for r in _replies(fm)] == [CHAT_REFUSAL]
