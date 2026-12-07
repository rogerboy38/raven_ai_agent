"""TASKS-473, findings of the second read.

(1) Pipeline V2: when the default provider fails in the semantic stage or
    the intelligence pre-step, the same call is asked of the fallback
    provider within that stage, with the request's one ref. Only when both
    fail does the request stop, with the failure reply and that ref.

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
        assert rows and {r["title"] for r in rows} == {"AI provider error (minimax)"}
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
        assert len(rows) == 2 and set(refs) == {agent.error_ref}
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

    def test_without_a_fallback_a_failure_is_exhausted_at_once(self, fm):
        default = MagicMock(default_model="MiniMax-M3")
        default.chat.side_effect = _server_error()
        exhausted = []
        p, _ = self._chain(default, None, exhausted)
        with pytest.raises(RuntimeError):
            p.chat(messages=[])
        assert exhausted == ["HTTP 500"]
