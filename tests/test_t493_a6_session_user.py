"""TASKS-493 A6 (VM3 H): the search and memory functions use the session user
unless the caller is a System Manager.

``utils/vector_store``: ``vector_search``, ``store_with_embedding``,
``backfill_embeddings``, ``find_duplicate_memories``; ``api/enhanced_search``:
``enhanced_search``, ``semantic_search_api``. For a caller holding AI Agent
User (not System Manager) the ``user`` argument is ignored (no error) and
the session user is used; ``store_with_embedding`` can no longer file a row
under another user's name. A System Manager's ``user`` is used as given
(``backfill_embeddings`` with none: every user, as before).

The store and the search class are replaced by recorders; the switch and the
settings checks are stubbed. DB-free, no provider, no network.
"""

import types
from unittest.mock import MagicMock

import pytest

ME, OTHER = "agent-user-493", "other-user-493"


@pytest.fixture()
def fx(monkeypatch):
    import frappe

    from raven_ai_agent.api import enhanced_search
    from raven_ai_agent.utils import vector_store

    roles = {"now": ["AI Agent User"]}
    monkeypatch.setattr(frappe, "get_roles", MagicMock(side_effect=lambda *a: roles["now"]), raising=False)
    monkeypatch.setattr(frappe, "session", types.SimpleNamespace(user=ME), raising=False)
    store = MagicMock(name="store")
    store.update_missing_embeddings.return_value = 0
    monkeypatch.setattr(vector_store, "_switched_off", lambda: None)
    monkeypatch.setattr(vector_store, "_store_or_answer", lambda: (store, None))
    monkeypatch.setattr(enhanced_search, "_switched_off", lambda: None)
    made = []

    class _Search:
        def __init__(self, user=None):
            made.append(user)

        def search_with_scoring(self, *a, **k):
            return []

        def semantic_search(self, *a, **k):
            return []

    monkeypatch.setattr(enhanced_search, "EnhancedSearch", _Search)
    return types.SimpleNamespace(roles=roles, store=store, made=made, vs=vector_store, es=enhanced_search)


def _calls(fx):
    return {
        "vector_search": (lambda u: fx.vs.vector_search(u, "q", 3), lambda: fx.store.search_similar.call_args.args[0]),
        "store_with_embedding": (
            lambda u: fx.vs.store_with_embedding(u, "a fact"),
            lambda: fx.store.store_memory_with_embedding.call_args.args[0],
        ),
        "backfill_embeddings": (
            lambda u: fx.vs.backfill_embeddings(u),
            lambda: fx.store.update_missing_embeddings.call_args.args[0],
        ),
        "find_duplicate_memories": (
            lambda u: fx.vs.find_duplicate_memories(u),
            lambda: fx.store.find_duplicates.call_args.args[0],
        ),
        "enhanced_search": (lambda u: fx.es.enhanced_search(u, "q"), lambda: fx.made[-1]),
        "semantic_search_api": (lambda u: fx.es.semantic_search_api(u, "q"), lambda: fx.made[-1]),
    }


NAMES = [
    "vector_search",
    "store_with_embedding",
    "backfill_embeddings",
    "find_duplicate_memories",
    "enhanced_search",
    "semantic_search_api",
]


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("given", [OTHER, None, ""])
def test_an_agent_user_gets_the_session_user(fx, name, given):
    call, used = _calls(fx)[name]
    call(given)
    assert used() == ME


@pytest.mark.parametrize("name", NAMES)
def test_a_system_manager_gets_the_user_named(fx, name):
    fx.roles["now"] = ["AI Agent User", "System Manager"]
    call, used = _calls(fx)[name]
    call(OTHER)
    assert used() == OTHER


def test_a_system_manager_backfills_every_user_with_none(fx):
    fx.roles["now"] = ["System Manager"]
    fx.vs.backfill_embeddings(None)
    assert fx.store.update_missing_embeddings.call_args.args[0] is None


def test_unreadable_roles_count_as_not_a_system_manager(fx, monkeypatch):
    import frappe

    monkeypatch.setattr(frappe, "get_roles", MagicMock(side_effect=RuntimeError("x")), raising=False)
    from raven_ai_agent.api import agent_role

    assert agent_role.own_user(OTHER) == ME
