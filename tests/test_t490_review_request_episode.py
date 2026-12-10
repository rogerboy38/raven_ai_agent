"""TASKS-490 review 4: one retry episode per web request.

Outside the chat hook (which opens its own episode with the progress line)
and Pipeline V2's job, a whitelisted function called in a web request had
no outer episode, so each ``retry.call`` opened its own and every provider
call got a fresh 90 s budget. The whitelisted functions that reach a
provider are now wrapped in ``retry.one_episode``: their provider calls in
one request share one deadline.

No network, no provider: the provider calls are ``retry.call`` on a stub;
the clock is fake.
"""

import ast
import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "raven_ai_agent")

# Every whitelisted function that reaches a provider in the request itself
# (not through frappe.enqueue). raven_v2_functions.search_memories is named
# by the review; at this head it reads AI Memory rows only.
WRAPPED = {
    "api/agent.py": {"process_message"},
    "api/agent_v2.py": {"process_message_v2", "route_to_skill"},
    "api/raven_v2_functions.py": {"search_memories"},
    "api/intent_resolver.py": {"resolve_intent_message"},
    "api/consolidation_agent.py": {"consolidate_all_users"},
    "api/po_extractor.py": {"extract_po_from_attachment"},
    "utils/vector_store.py": {
        "vector_search",
        "store_with_embedding",
        "backfill_embeddings",
    },
    "api/enhanced_search.py": {"semantic_search_api"},
    "api/openai_webhook.py": {"handler"},
}


def _decorated(rel):
    with open(os.path.join(PKG, rel), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    out = {}
    for n in tree.body:
        if isinstance(n, ast.FunctionDef):
            out[n.name] = [ast.unparse(d) for d in n.decorator_list]
    return out


@pytest.mark.parametrize("rel", sorted(WRAPPED))
def test_the_provider_reaching_whitelisted_functions_open_one_episode(rel):
    decs = _decorated(rel)
    for name in WRAPPED[rel]:
        d = decs[name]
        assert "retry.one_episode" in d, (rel, name)
        # under @frappe.whitelist(): the whitelisted object is the wrapper
        assert any("whitelist" in x for x in d[: d.index("retry.one_episode")])


def test_the_chat_hook_keeps_its_own_episode():
    # handle_raven_message's episode carries the progress line; an outer
    # episode would be joined and the line lost.
    assert "retry.one_episode" not in _decorated("api/agent.py")["handle_raven_message"]


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture()
def web(monkeypatch):
    """A web request (frappe.local.request set, no job), a fake clock."""
    import frappe

    from raven_ai_agent.api import retry

    clock = _Clock()
    monkeypatch.setattr(
        retry, "time", SimpleNamespace(monotonic=clock, sleep=lambda s: None)
    )
    monkeypatch.setattr(
        frappe, "local", SimpleNamespace(request=object()), raising=False
    )
    monkeypatch.setattr(frappe, "job", None, raising=False)
    monkeypatch.setattr(
        frappe, "get_roles", lambda *a, **k: ["AI Agent User"], raising=False
    )
    monkeypatch.setattr(
        frappe, "session", SimpleNamespace(user="u@example.invalid"), raising=False
    )
    monkeypatch.setattr(
        frappe.db, "get_single_value", MagicMock(return_value=1), raising=False
    )
    return SimpleNamespace(retry=retry, clock=clock)


def _two_provider_calls(web, seen):
    """What a request's agent does: two provider calls, 30 s apart."""

    def answer(attempt):
        seen.append(attempt.read)
        return "ok"

    web.retry.call(answer, retries=0)
    web.clock.now += 30
    web.retry.call(answer, retries=0)
    return {"success": True, "response": "stub"}


def test_one_episode_shares_the_deadline(web):
    seen = []

    @web.retry.one_episode
    def endpoint():
        return _two_provider_calls(web, seen)

    endpoint()
    assert seen == [web.retry.REQUEST_BUDGET, web.retry.REQUEST_BUDGET - 30]
    assert web.retry.current_episode() is None  # closed after the request


def test_without_it_each_call_had_its_own_budget(web):
    # The finding: no outer episode, a fresh budget per call.
    seen = []
    _two_provider_calls(web, seen)
    assert seen == [web.retry.REQUEST_BUDGET, web.retry.REQUEST_BUDGET]


def test_process_message_shares_the_deadline(web):
    from raven_ai_agent.api import agent as agent_mod

    seen = []
    with patch("raven_ai_agent.api.agent.RaymondLucyAgent") as v1:
        v1.return_value.process_query.side_effect = lambda *a, **k: (
            _two_provider_calls(web, seen)
        )
        with patch(
            "raven_ai_agent.api.ai_settings.api_switched_off", return_value=None
        ):
            out = agent_mod.process_message("show my orders")
    assert out["response"] == "stub"
    assert seen == [web.retry.REQUEST_BUDGET, web.retry.REQUEST_BUDGET - 30]


def test_process_message_v2_shares_the_deadline(web):
    from raven_ai_agent.api import agent_v2

    seen = []
    with patch("raven_ai_agent.api.agent_v2.RaymondLucyAgentV2") as v2:
        v2.return_value.process_query.side_effect = lambda *a, **k: (
            _two_provider_calls(web, seen)
        )
        with patch(
            "raven_ai_agent.api.ai_settings.api_switched_off", return_value=None
        ):
            agent_v2.process_message_v2("show my orders")
    assert seen == [web.retry.REQUEST_BUDGET, web.retry.REQUEST_BUDGET - 30]


def test_the_wrapper_keeps_the_signature():
    # Frappe validates a whitelisted call's arguments from the signature.
    import inspect

    from raven_ai_agent.api import agent as agent_mod

    params = list(inspect.signature(agent_mod.process_message).parameters)
    assert params == ["message", "conversation_history"]
    assert sys.modules["raven_ai_agent.api.retry"].one_episode


def test_the_deadline_counts_from_the_request_not_the_first_call(web):
    # The budget is chosen at the first attempt (nothing is read from frappe
    # before the role check), but the deadline runs from the episode's start.
    seen = []

    @web.retry.one_episode
    def endpoint():
        web.clock.now += 10  # the role check, settings, a DB read...
        return _two_provider_calls(web, seen)

    endpoint()
    assert seen == [web.retry.REQUEST_BUDGET - 10, web.retry.REQUEST_BUDGET - 40]


def test_opening_the_episode_reads_nothing_from_frappe(web, monkeypatch):
    import frappe

    monkeypatch.setattr(frappe, "local", None, raising=False)  # would raise

    @web.retry.one_episode
    def endpoint():
        return "refused before any provider call"

    assert endpoint() == "refused before any provider call"


def test_in_a_job_the_episode_has_the_job_budget(web, monkeypatch):
    import frappe

    monkeypatch.setattr(frappe, "job", object(), raising=False)
    seen = []

    @web.retry.one_episode
    def endpoint():
        return _two_provider_calls(web, seen)

    endpoint()
    assert seen == [web.retry.JOB_BUDGET, web.retry.JOB_BUDGET - 30]
