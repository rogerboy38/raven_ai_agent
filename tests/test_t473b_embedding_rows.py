"""TASKS-473b point 2: one embedding failure writes ONE logged row.

``utils.vector_store.VectorStore._embed`` is the call site of every embedding
request. A failure writes one Error Log row there, E.5 style (provider,
model, status, the request's ref when there is one, the exception class; no
key, no text), AFTER the OpenAI SDK has made its own retries: one failure is
one row, not one per SDK retry. The SDK's ``max_retries`` is left as it is.

The whitelisted vector APIs answer with the bilingual provider sentence and
the row's ref instead of raising (an exception would be logged a second time
by Frappe). The agent's memory search keeps falling back to keywords; on V2
the row carries the request's ``error_ref``.

The SDK tests use the REAL ``openai.OpenAI`` client over an
``httpx.MockTransport`` (no socket, no name lookup) so its own retry loop
runs; the other tests stub the client.
"""

import os
from unittest.mock import MagicMock

import httpx
import openai
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY = "sk-openai-EMBED-ROWS-9999"
TEXT = "the confidential question text 4711"
TITLE = "AI provider error (openai)"
MODEL = "text-embedding-3-small"


@pytest.fixture()
def fm(monkeypatch):
    import frappe

    monkeypatch.setattr(
        frappe, "logger", MagicMock(return_value=MagicMock()), raising=False
    )
    monkeypatch.setattr(frappe, "log_error", MagicMock(name="log_error"), raising=False)
    monkeypatch.setattr(frappe, "get_list", MagicMock(return_value=[]), raising=False)
    monkeypatch.setattr(frappe.db, "set_value", MagicMock(), raising=False)
    monkeypatch.setattr(frappe.db, "commit", MagicMock(), raising=False)
    # TASKS-490 review 3: provider_retries is read from the raw Singles row;
    # unset is None there (the default 3 applies)
    monkeypatch.setattr(
        frappe.db, "get_value", MagicMock(return_value=None), raising=False
    )
    return frappe


def _rows(fm):
    return [c.kwargs for c in fm.log_error.call_args_list]


def _assert_clean(row):
    text = f"{row.get('title')}\n{row.get('message')}"
    assert KEY not in text and TEXT not in text
    assert "Bearer" not in text and "provider.invalid" not in text


@pytest.fixture()
def real_sdk(monkeypatch):
    """vector_store.OpenAI builds the real SDK client over a mock transport.

    ``state["answer"]`` is a status code, an exception class to raise, or
    "bad" for a 200 the code cannot read. ``hits`` counts the attempts.
    """
    from raven_ai_agent.utils import vector_store

    state = {"answer": 500}
    hits = []

    def handler(request):
        hits.append(request)
        answer = state["answer"]
        if isinstance(answer, type) and issubclass(answer, Exception):
            raise answer("transport says no", request=request)
        if answer == "bad":
            return httpx.Response(200, json={"object": "list"})
        if answer == 200:
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "data": [{"object": "embedding", "index": 0, "embedding": [0.1]}],
                    "model": MODEL,
                    "usage": {"prompt_tokens": 1, "total_tokens": 1},
                },
            )
        # retry-after-ms keeps the SDK's own retry wait short
        return httpx.Response(
            answer, json={"error": {"message": "no"}}, headers={"retry-after-ms": "1"}
        )

    def factory(api_key=None, **kw):
        return openai.OpenAI(
            api_key=api_key,
            base_url="http://provider.invalid/v1",
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
            # TASKS-490 A5: what build_client asks (max_retries=0)
            max_retries=kw.get("max_retries", 2),
        )

    monkeypatch.setattr(vector_store, "OpenAI", factory)
    return state, hits


def _store(ref=None):
    from raven_ai_agent.utils.vector_store import VectorStore

    return VectorStore(api_key=KEY, ref=ref)


class TestOneRowPerFailureNotPerRetry:
    @pytest.mark.parametrize("status", [500, 429, 503])
    def test_a_retried_status_is_one_row(self, fm, real_sdk, status):
        from raven_ai_agent.utils.vector_store import EmbeddingFailed

        state, hits = real_sdk
        state["answer"] = status
        with pytest.raises(EmbeddingFailed) as ei:
            _store().get_embedding(TEXT)
        # TASKS-490 A5: an HTTP answer is never retried (the SDK's own
        # retries are off, api/retry.py does not retry a status)
        assert len(hits) == 1
        rows = _rows(fm)
        assert len(rows) == 1
        assert rows[0]["title"] == TITLE
        msg = rows[0]["message"]
        assert "provider: openai\n" in msg and f"model: {MODEL}\n" in msg
        assert f"status: HTTP {status}\n" in msg
        assert f"ref: {ei.value.ref}\n" in msg
        _assert_clean(rows[0])
        assert ei.value.status == f"HTTP {status}"

    def test_a_status_the_sdk_does_not_retry_is_one_row(self, fm, real_sdk):
        from raven_ai_agent.utils.vector_store import EmbeddingFailed

        state, hits = real_sdk
        state["answer"] = 401
        with pytest.raises(EmbeddingFailed):
            _store().get_embedding(TEXT)
        assert len(hits) == 1
        rows = _rows(fm)
        assert len(rows) == 1 and "status: HTTP 401\n" in rows[0]["message"]

    @pytest.mark.parametrize(
        "exc, status",
        [(httpx.ConnectError, "error"), (httpx.ReadTimeout, "timeout")],
    )
    def test_a_transport_failure_retried_is_one_row(
        self, fm, real_sdk, exc, status, monkeypatch
    ):
        from raven_ai_agent.api import retry
        from raven_ai_agent.utils.vector_store import EmbeddingFailed

        monkeypatch.setattr(retry.time, "sleep", lambda s: None)  # TASKS-490 A5

        state, hits = real_sdk
        state["answer"] = exc
        with pytest.raises(EmbeddingFailed):
            _store().get_embedding(TEXT)
        # TASKS-490 A5: 1 + provider_retries (default 3) through api/retry.py
        assert len(hits) == 4
        rows = _rows(fm)
        assert len(rows) == 1 and f"status: {status}\n" in rows[0]["message"]
        _assert_clean(rows[0])

    def test_an_answer_that_cannot_be_read_is_one_row(self, fm, real_sdk):
        from raven_ai_agent.utils.vector_store import EmbeddingFailed

        state, hits = real_sdk
        state["answer"] = "bad"
        with pytest.raises(EmbeddingFailed):
            _store().get_embedding(TEXT)
        rows = _rows(fm)
        assert len(rows) == 1 and "status: parse error\n" in rows[0]["message"]

    def test_a_batch_failure_is_one_row(self, fm, real_sdk):
        from raven_ai_agent.utils.vector_store import EmbeddingFailed

        state, _ = real_sdk
        with pytest.raises(EmbeddingFailed):
            _store().get_embeddings_batch([TEXT, TEXT + " two", TEXT + " three"])
        assert len(_rows(fm)) == 1

    def test_success_writes_no_row(self, fm, real_sdk):
        state, hits = real_sdk
        state["answer"] = 200
        assert _store().get_embedding(TEXT) == [0.1]
        assert len(hits) == 1 and not fm.log_error.called

    def test_the_exception_keeps_no_sdk_message(self, fm, real_sdk):
        from raven_ai_agent.utils.vector_store import EmbeddingFailed

        with pytest.raises(EmbeddingFailed) as ei:
            _store().get_embedding(TEXT)
        assert ei.value.__cause__ is None and ei.value.__suppress_context__
        assert KEY not in str(ei.value) and TEXT not in str(ei.value)


class TestTheRef:
    def test_the_callers_ref_is_on_the_row(self, fm, real_sdk):
        from raven_ai_agent.utils.vector_store import EmbeddingFailed

        with pytest.raises(EmbeddingFailed) as ei:
            _store(ref="req-ref-0001").get_embedding(TEXT)
        assert ei.value.ref == "req-ref-0001"
        assert "ref: req-ref-0001\n" in _rows(fm)[0]["message"]

    def test_without_a_ref_each_failure_gets_its_own(self, fm, real_sdk):
        from raven_ai_agent.utils.vector_store import EmbeddingFailed

        store = _store()
        refs = []
        for _ in range(2):
            with pytest.raises(EmbeddingFailed) as ei:
                store.get_embedding(TEXT)
            refs.append(ei.value.ref)
        assert len(set(refs)) == 2 and all(refs)
        assert len(_rows(fm)) == 2


def _failing_client():
    client = MagicMock(name="openai-client")
    err = RuntimeError(f"echo {TEXT} {KEY}")
    err.status_code = 500
    client.embeddings.create.side_effect = err
    return client


class TestTheAgentsMemorySearch:
    def _mixin(self, monkeypatch):
        from raven_ai_agent.api.memory_manager import MemoryMixin
        from raven_ai_agent.utils import vector_store

        monkeypatch.setattr(vector_store, "OpenAI", lambda **kw: _failing_client())
        m = MemoryMixin()
        m.user = "user-one"
        m.settings = {
            "default_provider": "openai",
            "openai_api_key": KEY,
            "confidence_threshold": 0.7,
        }
        return m

    def test_failure_is_one_row_with_the_ref_and_keywords_answer(self, fm, monkeypatch):
        m = self._mixin(monkeypatch)
        out = m.search_memories(TEXT, ref="v2-ref-0002")
        assert out == []
        assert fm.get_list.called, "the keyword search did not run"
        rows = _rows(fm)
        assert len(rows) == 1 and "ref: v2-ref-0002\n" in rows[0]["message"]
        _assert_clean(rows[0])

    def test_v1_call_without_a_ref_still_one_row(self, fm, monkeypatch):
        m = self._mixin(monkeypatch)
        m.search_memories(TEXT)
        assert len(_rows(fm)) == 1


class TestV2PassesItsRef:
    def _v2(self):
        from raven_ai_agent.api.agent_v2 import RaymondLucyAgentV2

        a = RaymondLucyAgentV2.__new__(RaymondLucyAgentV2)
        a.user = "user-one"
        a.error_ref = "v2-ref-0003"
        return a

    def test_the_memory_retriever_passes_error_ref(self, monkeypatch):
        from raven_ai_agent.api import agent

        seen = []

        class V1:
            def __init__(self, user):
                pass

            def search_memories(self, query, limit=5, ref=None):
                seen.append(ref)
                return []

        monkeypatch.setattr(agent, "RaymondLucyAgent", V1)
        assert self._v2()._memory_retriever("q", k=3) == []
        assert seen == ["v2-ref-0003"]

    def test_process_query_passes_error_ref(self):
        import ast

        with open(os.path.join(ROOT, "raven_ai_agent", "api", "agent_v2.py")) as f:
            tree = ast.parse(f.read())
        calls = [
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == "search_memories"
        ]
        assert len(calls) == 2
        for call in calls:
            refs = [kw for kw in call.keywords if kw.arg == "ref"]
            assert refs and "error_ref" in ast.unparse(refs[0].value)


class TestTheApisAnswer:
    @pytest.fixture()
    def api(self, fm, monkeypatch):
        from raven_ai_agent.api import ai_settings
        from raven_ai_agent.utils import vector_store

        # TASKS-475c ruling 3: the caller holds the agent role.
        monkeypatch.setattr(
            fm, "get_roles", MagicMock(return_value=["AI Agent User"]), raising=False
        )
        monkeypatch.setattr(ai_settings, "api_switched_off", lambda: None)
        monkeypatch.setattr(
            ai_settings,
            "load_settings",
            lambda: {"default_provider": "openai", "openai_api_key": KEY},
        )
        monkeypatch.setattr(vector_store, "OpenAI", lambda **kw: _failing_client())
        fm.get_list.return_value = [MagicMock(name="m1", content=TEXT)]
        return vector_store

    @pytest.mark.parametrize(
        "call",
        [
            lambda vs: vs.vector_search("user-one", TEXT),
            lambda vs: vs.store_with_embedding("user-one", TEXT),
            lambda vs: vs.backfill_embeddings("user-one"),
        ],
        ids=["vector_search", "store_with_embedding", "backfill_embeddings"],
    )
    def test_failure_is_one_row_and_the_bilingual_answer(self, fm, api, call):
        out = call(api)
        rows = _rows(fm)
        assert len(rows) == 1 and rows[0]["title"] == TITLE
        _assert_clean(rows[0])
        assert out["success"] is False and out["error"] == "PROVIDER_ERROR"
        assert f"ref: {out['error_ref']}\n" in rows[0]["message"]
        assert out["error_ref"] in out["response"]
        assert "could not process" in out["response"]
        assert "no pudo procesar" in out["response"]
        assert TEXT not in out["response"] and KEY not in out["response"]
