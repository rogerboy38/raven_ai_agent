"""TASKS-473, findings of the second read.

(1) Pipeline V2: when the default provider fails in the semantic stage or
    the intelligence pre-step, the same call is asked of the fallback
    provider within that stage, with the request's one ref. Only when both
    fail does the request stop, with the failure reply and that ref.
(2) A mention after a paragraph break (Shift+Enter in Raven's editor makes
    a new paragraph) routes: block elements are separated by a line break
    in the routing text. The sensor alert is still refused exactly.
(3) "@iot_sensor_bot", the IoT bot's own Raven name (the mention Raven's
    @-picker inserts), routes to IoT like "@iot", in the gate and the routing.

DB-free (tests/conftest.py mocks frappe). The fixtures are those of
test_t473_small_fixes: MiniMax is the real provider class with
``httpx.Client`` replaced by a stub; the OpenAI chat SDK and the embeddings
client are patched. No test opens a socket.
"""

from unittest.mock import MagicMock, patch

import pytest

import test_t473_small_fixes as small_fixes
from test_t473_small_fixes import QUERY, _refs, _rows, _v2_ready

# the fixtures of test_t473_small_fixes
fm = small_fixes.fm
minimax_stub = small_fixes.minimax_stub


@pytest.fixture(autouse=True)
def _author_holds_the_agent_role(monkeypatch):
    """TASKS-475e ruling 1: the chat messages in this file come from an
    AI Agent User (doc.owner), so they pass the role check and are routed."""
    import frappe

    monkeypatch.setattr(
        frappe, "get_roles", lambda *a, **k: ["AI Agent User"], raising=False
    )


# ------------------------------------------------------------------- (1) --


def _openai(fm, answer=None, error=None):
    """OpenAI as the fallback, its chat client and the embeddings client."""
    _v2_ready(fm, fallback_provider="OpenAI")
    fm.get_single.return_value.secrets["openai_api_key"] = "sk-openai-SR-0000"
    client = MagicMock(name="openai-chat")
    if error is not None:
        client.chat.completions.create.side_effect = error
    else:
        client.chat.completions.create.return_value = MagicMock(
            choices=[MagicMock(message=MagicMock(content=answer))]
        )
    # OpenAI is in use, so the memory search builds its embeddings client:
    # a stub too, or the real SDK would try the network.
    embed = MagicMock(name="embeddings-client")
    embed.embeddings.create.side_effect = RuntimeError("stub: no embeddings")
    return client, embed


def _server_error():
    err = RuntimeError("server")
    err.status_code = 500
    return err


class _Stage:
    """A semantic stage that asks the provider once and keeps its answer."""

    def __init__(self):
        self.answers = []

    def __call__(self, query, provider):
        self.answers.append(
            provider.chat(messages=[{"role": "user", "content": query}])
        )
        return None


def _route_v2(semantic):
    from raven_ai_agent.api import dispatcher

    with (
        patch(
            "raven_ai_agent.api.multi_agent_router.handle_multi_agent_command",
            return_value=None,
        ),
        patch("raven_ai_agent.api.multi_agent_router.semantic_route", semantic),
    ):
        return dispatcher.route(QUERY, "user-one")


def _agent_with_planner(fm):
    """A V2 agent whose intelligence pre-step (plan) asks the provider once."""
    from raven_ai_agent.api.agent_v2 import RaymondLucyAgentV2

    agent = RaymondLucyAgentV2("user-one")
    layer = MagicMock(name="intelligence")
    layer.classify_complexity.return_value = MagicMock(label="planning")
    seen = []

    def plan(goal, context=None):
        seen.append(agent.provider.chat(messages=[{"role": "user", "content": goal}]))
        return MagicMock(is_empty=MagicMock(return_value=True))

    layer.plan.side_effect = plan
    agent.intelligence = layer
    return agent, seen


class TestV2FallbackWithinTheStage:
    def test_semantic_stage_asks_the_fallback_when_the_default_fails(
        self, fm, minimax_stub
    ):
        sent, state = minimax_stub
        state["status"] = 404
        client, embed = _openai(fm, answer="fallback answer")
        stage = _Stage()
        with (
            patch(
                "raven_ai_agent.providers.openai_provider.OpenAI", return_value=client
            ),
            patch("raven_ai_agent.utils.vector_store.OpenAI", return_value=embed),
        ):
            res = _route_v2(stage)
        # within the semantic stage: the default failed, the fallback answered
        assert stage.answers == ["fallback answer"]
        assert res["success"] is True and "fallback answer" in res["response"]
        rows, refs = _refs(fm)
        # TASKS-473b point 2: the failing embedding stub writes its own row
        # (same ref); the provider rows are the chat ones.
        chat = [r for r in rows if "model: text-embedding-3-small" not in r["message"]]
        assert chat and {r["title"] for r in chat} == {"AI provider error (minimax)"}
        assert len(set(refs)) == 1, "more than one ref for one request"

    def test_intelligence_prestep_asks_the_fallback_when_the_default_fails(
        self, fm, minimax_stub
    ):
        sent, state = minimax_stub
        state["status"] = 404
        client, embed = _openai(fm, answer="fallback answer")
        with (
            patch(
                "raven_ai_agent.providers.openai_provider.OpenAI", return_value=client
            ),
            patch("raven_ai_agent.utils.vector_store.OpenAI", return_value=embed),
        ):
            agent, seen = _agent_with_planner(fm)
            res = agent.process_query(QUERY)
        assert seen == ["fallback answer"]
        assert res["success"] is True
        rows, refs = _refs(fm)
        assert set(refs) == {agent.error_ref}

    def test_semantic_stage_stops_when_default_and_fallback_both_fail(
        self, fm, minimax_stub
    ):
        sent, state = minimax_stub
        state["status"] = 404
        client, embed = _openai(fm, error=_server_error())
        with (
            patch(
                "raven_ai_agent.providers.openai_provider.OpenAI", return_value=client
            ),
            patch("raven_ai_agent.utils.vector_store.OpenAI", return_value=embed),
        ):
            res = _route_v2(_Stage())
        rows, refs = _refs(fm)
        assert [r["title"] for r in rows] == [
            "AI provider error (minimax)",
            "AI provider error (openai)",
        ]
        assert len(set(refs)) == 1 and res["error_ref"] == refs[0]
        assert res["success"] is False and res["stage"] == "semantic_pipeline"
        assert f"`{refs[0]}`" in res["response"] and "no pudo" in res["response"]
        # stopped in the stage: stage 4 asked neither provider again
        assert len(sent) == 1 and client.chat.completions.create.call_count == 1

    def test_intelligence_prestep_stops_when_both_fail(self, fm, minimax_stub):
        sent, state = minimax_stub
        state["status"] = 404
        client, embed = _openai(fm, error=_server_error())
        with (
            patch(
                "raven_ai_agent.providers.openai_provider.OpenAI", return_value=client
            ),
            patch("raven_ai_agent.utils.vector_store.OpenAI", return_value=embed),
        ):
            agent, seen = _agent_with_planner(fm)
            res = agent.process_query(QUERY)
        rows, refs = _refs(fm)
        chat = [
            r for r in rows if "model: text-embedding-3-small" not in r["message"]
        ]  # TASKS-473b point 2
        assert len(chat) == 2 and set(refs) == {agent.error_ref}
        assert res["success"] is False and res["error_ref"] == agent.error_ref
        assert f"`{agent.error_ref}`" in res["response"]
        assert len(sent) == 1 and client.chat.completions.create.call_count == 1

    def test_a_fallback_that_cannot_be_built_stops_with_the_same_ref(
        self, fm, minimax_stub
    ):
        # OpenAI is the fallback but has no key: its "not configured" row
        # carries the request's ref, and the request stops in the stage.
        sent, state = minimax_stub
        state["status"] = 404
        _v2_ready(fm, fallback_provider="OpenAI")
        res = _route_v2(_Stage())
        rows, refs = _refs(fm)
        assert [r["title"] for r in rows] == [
            "AI provider error (minimax)",
            "AI provider error (openai)",
        ]
        assert "status: not configured" in rows[1]["message"]
        assert len(set(refs)) == 1 and res["error_ref"] == refs[0]
        assert res["stage"] == "semantic_pipeline" and len(sent) == 1

    def test_without_a_fallback_the_first_failure_still_stops(self, fm, minimax_stub):
        sent, state = minimax_stub
        state["status"] = 404
        _v2_ready(fm)
        res = _route_v2(_Stage())
        rows, refs = _refs(fm)
        assert len(rows) == 1 and len(sent) == 1
        assert res["stage"] == "semantic_pipeline" and res["error_ref"] == refs[0]


class TestFallbackProviderUnit:
    def _chain(self, default, fallback=None, exhausted=None, failures=None):
        from raven_ai_agent.api.llm_call import FallbackProvider

        factory = MagicMock(return_value=fallback)
        p = FallbackProvider(
            default,
            "minimax",
            "ref-one",
            failures if failures is not None else [],
            exhausted=exhausted if exhausted is not None else [],
            fallback_name="openai" if fallback is not None else None,
            settings={"default_provider": "minimax", "fallback_provider": "openai"},
            factory=factory,
        )
        return p, factory

    def test_the_fallback_asks_its_own_model(self, fm):
        default = MagicMock(default_model="MiniMax-M3")
        default.chat.side_effect = _server_error()
        fallback = MagicMock(default_model="gpt-x")
        fallback.chat.return_value = "ok"
        p, factory = self._chain(default, fallback)
        assert p.chat(messages=[], model="MiniMax-M3") == "ok"
        assert fallback.chat.call_args.kwargs["model"] is None
        factory.assert_called_once_with("openai", p._settings)

    def test_a_good_default_never_builds_the_fallback(self, fm):
        default = MagicMock(default_model="MiniMax-M3")
        default.chat.return_value = "fine"
        p, factory = self._chain(default, MagicMock())
        assert p.chat(messages=[]) == "fine"
        assert not factory.called

    def test_exhausted_only_when_both_fail(self, fm):
        default = MagicMock(default_model="MiniMax-M3")
        # a fresh exception per call, as a real provider raises
        default.chat.side_effect = lambda **kw: (_ for _ in ()).throw(_server_error())
        fallback = MagicMock(default_model="gpt-x")
        fallback.chat.return_value = "ok"
        exhausted, failures = [], []
        p, _ = self._chain(default, fallback, exhausted, failures)
        p.chat(messages=[])
        assert exhausted == [] and failures == ["HTTP 500"]
        fallback.chat.side_effect = TimeoutError()
        with pytest.raises(TimeoutError):
            p.chat(messages=[])
        assert exhausted == ["timeout"] and failures == ["HTTP 500"] * 2 + ["timeout"]
        assert len(_rows(fm, "AI provider error")) == 3

    def test_a_fallback_that_cannot_be_built_counts_as_not_configured(self, fm):
        from raven_ai_agent.api.llm_call import FallbackProvider

        default = MagicMock(default_model="MiniMax-M3")
        default.chat.side_effect = _server_error()
        exhausted, failures = [], []
        p = FallbackProvider(
            default,
            "minimax",
            "ref-one",
            failures,
            exhausted=exhausted,
            fallback_name="openai",
            settings={"default_provider": "minimax", "fallback_provider": "openai"},
            factory=MagicMock(side_effect=ValueError("no key")),
        )
        with pytest.raises(RuntimeError):
            p.chat(messages=[])
        assert failures == ["HTTP 500", "not configured"]
        assert exhausted == ["HTTP 500"]
        rows = _rows(fm, "AI provider error")
        assert [r["title"] for r in rows] == [
            "AI provider error (minimax)",
            "AI provider error (openai)",
        ]
        assert all("ref: ref-one" in r["message"] for r in rows)

    def test_without_a_fallback_a_failure_is_exhausted_at_once(self, fm):
        default = MagicMock(default_model="MiniMax-M3")
        default.chat.side_effect = _server_error()
        exhausted = []
        p, _ = self._chain(default, None, exhausted)
        with pytest.raises(RuntimeError):
            p.chat(messages=[])
        assert exhausted == ["HTTP 500"]


# ------------------------------------------------------------------- (2) --
# Raven's editor makes Shift+Enter a new paragraph: a mention at the start of
# a later paragraph must still be read as a mention.
from test_t473_mentions import AGENTS  # noqa: E402


def _route_html(html):
    """Run the hook on this message HTML; return the stubs reached."""
    from contextlib import ExitStack

    from raven_ai_agent.api import agent as agent_mod

    doc = MagicMock()
    doc.name = "MSG-1"
    doc.text = html
    doc.is_bot_message = 0
    doc.channel_id = "chan-1"
    doc.owner = "user-one"
    with ExitStack() as stack:
        mocks = {n: stack.enter_context(patch(t)) for n, t in AGENTS.items()}
        for name in ("followup", "rnd", "executive", "mfg", "payment", "workflow"):
            mocks[name].return_value.process_command.return_value = "stub answer"
        mocks["iot"].return_value.process_command.return_value = {
            "success": True,
            "response": "stub answer",
        }
        mocks["router"].return_value.route.return_value = {
            "handled": True,
            "response": "stub answer",
            "skill": "stub",
        }
        agent_mod.handle_raven_message_internal(doc, "after_insert")
    return {n for n, m in mocks.items() if m.called}, mocks


LATER_PARAGRAPH = [
    ("<p>Hi team</p><p>@iot status</p>", "iot"),
    ("<p>see below</p><p>@executive overview</p>", "executive"),
    ("<p>@ai</p><p>what are my open orders</p>", "router"),
    ("<p>Hi team<br>@iot status</p>", "iot"),
    ("<p>first</p><p></p><p>@mfg status</p>", "mfg"),
    ("<ul><li>one</li><li>@workflow run</li></ul>", "workflow"),
]


class TestMentionAfterAParagraphBreak:
    @pytest.mark.parametrize("html, reached", LATER_PARAGRAPH)
    def test_routes(self, fm, html, reached):
        assert _route_html(html)[0] == {reached}

    @pytest.mark.parametrize("html, _reached", LATER_PARAGRAPH)
    def test_the_gate_says_yes(self, html, _reached):
        from raven_ai_agent.api.agent import _agent_addressed, _message_plain_text

        assert _agent_addressed(_message_plain_text(html)) is True

    def test_paragraphs_are_separated_by_a_line_break(self):
        from raven_ai_agent.api.agent import _message_plain_text

        assert _message_plain_text("<p>Hi team</p><p>@iot status</p>") == (
            "Hi team\n@iot status"
        )
        # the break comes after the block, before what follows it
        assert _message_plain_text("<p>Hi team</p>@iot status") == (
            "Hi team\n@iot status"
        )

    def test_inline_elements_get_no_break(self):
        from raven_ai_agent.api.agent import _message_plain_text

        html = '<p>ask <span class="mention">@iot</span> <strong>now</strong></p>'
        assert _message_plain_text(html) == "ask @iot now"

    def test_v2_gets_the_query_of_the_later_paragraph(self, fm):
        fm._t473_state["v2"] = 1
        reached, mocks = _route_html("<p>@ai</p><p>what are my open orders</p>")
        assert reached == {"v2_dispatch"}
        kw = mocks["v2_dispatch"].call_args.kwargs
        assert "query" not in kw  # TASKS-493 A3: the worker reads the text again
        from raven_ai_agent.api.agent import _ai_query, _message_plain_text

        assert _ai_query(_message_plain_text("<p>@ai</p><p>what are my open orders</p>")) == (
            "what are my open orders"
        )

    @pytest.mark.parametrize(
        "html",
        [
            "<p>x@iot status</p>",
            "<p>Hi team</p><p>x@iot status</p>",
            "<p>write to me@iot.invalid</p>",
            "<p>Hi team</p><p>iot status</p>",
        ],
    )
    def test_still_no_mention_inside_a_word_or_a_bare_word(self, fm, html):
        assert _route_html(html)[0] == set()
        assert not fm.get_doc.called and not fm.db.get_single_value.called


ALERT = "IoT ALERT from dev-7:\n  HIGH TEMP: 41.0C on dev-7\n  LOW HUMIDITY: 12%"


class TestSensorAlertStillRefused:
    def test_the_alert_text_reads_back_exactly(self):
        # the alert is plain text (_send_raven_alert), so nothing is added
        from raven_ai_agent.api.agent import _is_sensor_alert, _message_plain_text

        assert _message_plain_text(ALERT) == ALERT
        assert _is_sensor_alert(_message_plain_text(ALERT)) is True

    @pytest.mark.parametrize(
        "text",
        [ALERT, "IoT ALERT from @iot dev-7:\n  HIGH TEMP: 41.0C on dev-7"],
    )
    def test_the_alert_routes_nothing(self, fm, text):
        assert _route_html(text)[0] == set()
        assert not fm.get_doc.called and not fm.db.get_single_value.called


# ------------------------------------------------------------------- (3) --
PICKER = (
    '<p><span class="mention" data-type="userMention" data-id="iot_sensor_bot"'
    ' data-label="iot_sensor_bot">@iot_sensor_bot</span> status</p>'
)


class TestIotSensorBotHandle:
    @pytest.mark.parametrize(
        "html",
        [
            "<p>@iot_sensor_bot status</p>",
            "<p>@IoT_Sensor_Bot status</p>",
            "<p>please ask @iot_sensor_bot status</p>",
            "<p>Hi team</p><p>@iot_sensor_bot status</p>",
            PICKER,
        ],
    )
    def test_routes_to_iot_with_the_handle_stripped(self, fm, html):
        reached, mocks = _route_html(html)
        assert reached == {"iot"}
        query = mocks["iot"].return_value.process_command.call_args.args[0]
        assert "@" not in query and "sensor_bot" not in query
        assert query.endswith("status")

    def test_alone_asks_for_help(self, fm):
        reached, mocks = _route_html("<p>@iot_sensor_bot</p>")
        assert reached == {"iot"}
        assert mocks["iot"].return_value.process_command.call_args.args[0] == "help"

    def test_the_gate_says_yes(self):
        from raven_ai_agent.api.agent import _agent_addressed, _message_plain_text

        assert _agent_addressed("@iot_sensor_bot status") is True
        assert _agent_addressed(_message_plain_text(PICKER)) is True

    @pytest.mark.parametrize(
        "text",
        [
            "@iot_sensor_bots status",
            "@iot_sensor status",
            "x@iot_sensor_bot status",
            "write to @iot_sensor_bot.invalid",
            "iot_sensor_bot status",
        ],
    )
    def test_near_misses_route_nothing(self, fm, text):
        from raven_ai_agent.api.agent import _agent_addressed

        assert _agent_addressed(text) is False
        assert _route_html(f"<p>{text}</p>")[0] == set()
        assert not fm.get_doc.called and not fm.db.get_single_value.called
