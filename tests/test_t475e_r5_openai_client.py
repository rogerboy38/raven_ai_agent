"""TASKS-475e ruling 5 (VM3 m3): no OPENAI_* variable redirects a client.

Every OpenAI SDK client the app builds goes through
``providers/openai_client.build_client``: the OpenAI chat provider and the
embeddings of ``utils/vector_store`` (OpenAI's fixed URL), DeepSeek (its
fixed URL), Ollama (``ollama_base_url`` from AI Agent Settings) and the
unused ``api/handlers/base.BaseMixin``. The key and base URL are explicit;
what the installed SDK (2.44.0) reads from the environment for omitted
arguments (organization, project, admin key, webhook secret, custom
headers) is dropped.

The tests set every ``OPENAI_*`` variable to invented values (an invented
host among them), build each client with the REAL SDK class, swap its
transport for an in-process ``httpx.MockTransport`` and make one request:
it reaches the configured host with the configured key and none of the
environment's headers. No socket is opened; no provider is reached.
"""

import ast
import json
import os

import httpx
import openai
import pytest

ENV_HOST = "env-redirect.invalid"
ENV = {
    "OPENAI_BASE_URL": f"https://{ENV_HOST}/v1",
    "OPENAI_API_BASE": f"https://{ENV_HOST}/v1",
    "OPENAI_API_KEY": "sk-from-the-environment-0000",
    "OPENAI_ADMIN_KEY": "sk-admin-from-the-environment-0000",
    "OPENAI_ORG_ID": "org-from-the-environment",
    "OPENAI_PROJECT_ID": "proj-from-the-environment",
    "OPENAI_WEBHOOK_SECRET": "whsec-from-the-environment",
    "OPENAI_CUSTOM_HEADERS": (
        "Authorization: Bearer sk-header-from-the-environment\nX-Env-Header: 1"
    ),
}
OPENAI_URL = "https://api.openai.com/v1"
KEY = "sk-configured-key-5151"
PKG = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "raven_ai_agent"
)

CHAT = {
    "id": "c1",
    "object": "chat.completion",
    "created": 0,
    "model": "m",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "stub answer"},
            "finish_reason": "stop",
        }
    ],
}
EMB = {
    "object": "list",
    "data": [{"object": "embedding", "index": 0, "embedding": [0.1, 0.2]}],
    "model": "m",
    "usage": {"prompt_tokens": 1, "total_tokens": 1},
}


@pytest.fixture()
def env(monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    import frappe

    from raven_ai_agent.providers import deepseek, ollama, openai_provider
    from raven_ai_agent.utils import vector_store

    # the REAL SDK class in every module (other tests stub it)
    for mod in (vector_store, openai_provider, deepseek, ollama):
        monkeypatch.setattr(mod, "OpenAI", openai.OpenAI)
    monkeypatch.setattr(frappe, "logger", lambda *a, **k: _Quiet(), raising=False)
    return ENV


class _Quiet:
    def __getattr__(self, name):
        return lambda *a, **k: None


def _capture(client):
    """Route the client's requests to an in-process transport; return the log."""
    seen = []

    def handler(request):
        seen.append(request)
        body = EMB if request.url.path.endswith("/embeddings") else CHAT
        return httpx.Response(200, json=body)

    client._client = httpx.Client(transport=httpx.MockTransport(handler))
    return seen


def _clean(request, host, key):
    assert request.url.host == host
    assert request.url.host != ENV_HOST
    assert request.headers["authorization"] == f"Bearer {key}"
    for h in ("openai-organization", "openai-project", "x-env-header"):
        assert h not in request.headers, h


def test_openai_provider(env):
    from raven_ai_agent.providers.openai_provider import OpenAIProvider

    p = OpenAIProvider({"openai_api_key": KEY})
    assert str(p.client.base_url).rstrip("/") == OPENAI_URL
    seen = _capture(p.client)
    assert p.chat([{"role": "user", "content": "hi"}]) == "stub answer"
    [req] = seen
    _clean(req, "api.openai.com", KEY)
    assert req.url.path == "/v1/chat/completions"


def test_vector_store_embeddings(env):
    from raven_ai_agent.utils.vector_store import VectorStore

    store = VectorStore(api_key=KEY)
    assert str(store.client.base_url).rstrip("/") == OPENAI_URL
    seen = _capture(store.client)
    assert store.get_embedding("hi") == [0.1, 0.2]
    [req] = seen
    _clean(req, "api.openai.com", KEY)
    assert req.url.path == "/v1/embeddings"


def test_deepseek(env):
    from raven_ai_agent.providers.deepseek import DeepSeekProvider

    p = DeepSeekProvider({"deepseek_api_key": KEY})
    seen = _capture(p.client)
    assert p.chat([{"role": "user", "content": "hi"}]) == "stub answer"
    [req] = seen
    _clean(req, httpx.URL(DeepSeekProvider.BASE_URL).host, KEY)


def test_ollama_uses_the_configured_url(env):
    from raven_ai_agent.providers.ollama import NO_KEY, OllamaProvider

    p = OllamaProvider({"ollama_base_url": "http://127.0.0.1:18081/v1"})
    seen = _capture(p.client)
    assert p.chat([{"role": "user", "content": "hi"}]) == "stub answer"
    [req] = seen
    _clean(req, "127.0.0.1", NO_KEY)
    assert req.url.port == 18081


def test_the_unused_base_mixin(env, monkeypatch):
    from raven_ai_agent.api.handlers import base

    monkeypatch.setattr(base, "OpenAI", openai.OpenAI)
    monkeypatch.setattr(
        base.BaseMixin, "_get_settings", lambda self: {"openai_api_key": KEY}
    )
    mixin = base.BaseMixin("user-one")
    assert str(mixin.client.base_url).rstrip("/") == OPENAI_URL
    assert mixin.client.api_key == KEY


class TestBuildClient:
    def test_env_values_are_dropped(self, env):
        from raven_ai_agent.providers.openai_client import build_client

        c = build_client(openai.OpenAI, KEY, "http://127.0.0.1:18082/v1")
        assert c.api_key == KEY
        assert c.organization is None and c.project is None
        assert c.admin_api_key is None and c.webhook_secret is None
        assert str(c.base_url) == "http://127.0.0.1:18082/v1/"
        headers = c.default_headers
        # the key goes in per request (see the request tests above)
        assert "Authorization" not in headers
        assert "X-Env-Header" not in headers

    @pytest.mark.parametrize("key", [None, "", 7])
    def test_no_key_is_refused_not_looked_up(self, env, key):
        from raven_ai_agent.providers.openai_client import build_client

        with pytest.raises(ValueError):
            build_client(openai.OpenAI, key, OPENAI_URL)

    @pytest.mark.parametrize("url", [None, "", "  "])
    def test_no_base_url_is_refused_not_looked_up(self, env, url):
        from raven_ai_agent.providers.openai_client import build_client

        with pytest.raises(ValueError):
            build_client(openai.OpenAI, KEY, url)

    def test_the_sdk_would_have_used_the_environment(self, env):
        """The premise, measured on the installed SDK: without the explicit
        values it takes the environment's host, key and headers."""
        c = openai.OpenAI()
        assert c.base_url.host == ENV_HOST
        assert c.api_key == ENV["OPENAI_API_KEY"]
        assert c.organization == ENV["OPENAI_ORG_ID"]
        assert c.default_headers["Authorization"].endswith(
            "header-from-the-environment"
        )
        assert openai.__version__ == "2.44.0"


def test_no_production_code_builds_a_client_another_way():
    """Every ``OpenAI(...)`` / ``AsyncOpenAI(...)`` call is build_client's."""
    hits = []
    for root, _dirs, files in os.walk(PKG):
        if "/tests" in root.replace(os.sep, "/"):
            continue
        for f in files:
            if not f.endswith(".py"):
                continue
            path = os.path.join(root, f)
            try:
                tree = ast.parse(open(path, encoding="utf-8").read())
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    fn = node.func
                    name = getattr(fn, "id", None) or getattr(fn, "attr", None)
                    if name in ("OpenAI", "AsyncOpenAI"):
                        hits.append((os.path.relpath(path, PKG), node.lineno))
    assert hits == [], json.dumps(hits)
