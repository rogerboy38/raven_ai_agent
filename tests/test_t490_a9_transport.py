"""TASKS-490 A9, VM3 485 m1, m2, m3: what the provider clients may take
from the environment.

- m1: the Claude client gets an explicit base URL (and no SDK retries).
- m3: every provider client trusts the certifi bundle, given explicitly:
  SSL_CERT_FILE, SSL_CERT_DIR (httpx), REQUESTS_CA_BUNDLE, CURL_CA_BUNDLE
  (requests) and SSLKEYLOGFILE change nothing in the context.
- m2: OPENAI_LOG=debug no longer leaves the SDK loggers at DEBUG once a
  client is built.

No connection is opened: clients are built (no request is sent), the
relay's ``requests.post`` is a stub, the MiniMax client is a recorder.
"""

import logging
from unittest.mock import MagicMock

import certifi
import httpx
import pytest

BAD = "/nonexistent/t490-ca"


@pytest.fixture()
def transport():
    from raven_ai_agent.providers import transport as mod

    mod.ca_context.cache_clear()
    yield mod
    mod.ca_context.cache_clear()


@pytest.fixture()
def hostile_env(monkeypatch):
    for name in (
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
    ):
        monkeypatch.setenv(name, BAD)
    monkeypatch.setenv("SSLKEYLOGFILE", BAD + "-keys")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://elsewhere.invalid")


def _ctx_of(client):
    """The SSLContext an httpx client's pool will use."""
    return client._transport._pool._ssl_context


class TestCaBundle:
    def test_the_context_trusts_certifi_only_and_ignores_the_env(
        self, transport, hostile_env
    ):
        import ssl

        ctx = transport.ca_context()
        assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
        assert ctx.keylog_filename is None
        assert ctx.cert_store_stats()["x509_ca"] > 0
        assert transport.ca_bundle() == certifi.where()

    def test_the_default_would_read_the_env(self, hostile_env):
        """The premise: without the explicit context, httpx loads SSL_CERT_FILE."""
        with pytest.raises((FileNotFoundError, OSError)):
            httpx.Client()

    def test_openai_sdk_clients_get_the_context(self, transport, hostile_env):
        import openai

        from raven_ai_agent.providers.openai_client import build_client

        client = build_client(openai.OpenAI, "k", "http://provider.invalid/v1")
        assert _ctx_of(client._client) is transport.ca_context()
        assert client.max_retries == 0

    @pytest.mark.parametrize("module", ["openai_provider", "deepseek", "ollama"])
    def test_each_sdk_provider_builds_through_it(self, transport, hostile_env, module):
        import importlib

        mod = importlib.import_module(f"raven_ai_agent.providers.{module}")
        settings = {
            "openai_api_key": "k",
            "deepseek_api_key": "k",
            "ollama_base_url": "http://ollama.invalid/v1",
        }
        cls = next(
            getattr(mod, n)
            for n in dir(mod)
            if n.endswith("Provider")
            and n != "LLMProvider"
            and isinstance(getattr(mod, n), type)
        )
        p = cls(settings)
        assert _ctx_of(p.client._client) is transport.ca_context()

    def test_minimax_client_gets_the_context(self, transport, hostile_env, monkeypatch):
        from raven_ai_agent.providers import minimax

        made = []

        def recorder(*a, **kw):
            made.append(kw)
            return "client"

        monkeypatch.setattr(httpx, "Client", recorder)
        transport.httpx_client(timeout=1.0)
        assert made == [{"verify": transport.ca_context(), "timeout": 1.0}]
        src = __import__("inspect").getsource(minimax)
        assert "httpx.Client(" not in src and src.count("transport.httpx_client(") == 3

    def test_the_relay_passes_the_certifi_path(self, transport, hostile_env):
        import inspect

        from raven_ai_agent.api import openai_webhook

        src = inspect.getsource(openai_webhook.handler)
        assert "verify=transport.ca_bundle()" in src


def test_an_sdk_without_its_default_client_gets_a_plain_one(transport, monkeypatch):
    import openai

    monkeypatch.delattr(openai, "DefaultHttpxClient")
    client = transport.openai_http_client()
    assert type(client) is httpx.Client
    assert _ctx_of(client) is transport.ca_context()


class TestClaude:
    @pytest.fixture()
    def claude(self, monkeypatch, transport, hostile_env):
        from raven_ai_agent.providers import claude as mod

        seen = {}

        def sdk(**kw):
            seen.update(kw)
            return MagicMock()

        monkeypatch.setattr(mod, "ANTHROPIC_AVAILABLE", True)
        monkeypatch.setattr(mod, "Anthropic", sdk, raising=False)
        mod.ClaudeProvider({"claude_api_key": "k"})
        return mod, seen

    def test_an_explicit_base_url(self, claude):
        mod, seen = claude
        assert seen["base_url"] == mod.ClaudeProvider.BASE_URL
        assert seen["base_url"].startswith("https://")

    def test_no_sdk_retries_and_the_certifi_context(self, claude, transport):
        _, seen = claude
        assert seen["max_retries"] == 0
        assert _ctx_of(seen["http_client"]) is transport.ca_context()


class TestOpenaiLog:
    def test_openai_log_debug_is_undone_when_a_client_is_built(
        self, monkeypatch, transport
    ):
        import openai
        from openai._utils import _logs

        from raven_ai_agent.providers.openai_client import build_client

        names = transport.SDK_LOGGERS
        before = {n: logging.getLogger(n).level for n in names}
        root_handlers = list(logging.getLogger().handlers)
        try:
            monkeypatch.setenv("OPENAI_LOG", "debug")
            _logs.setup_logging()
            assert logging.getLogger("openai").level == logging.DEBUG  # the premise
            build_client(openai.OpenAI, "k", "http://provider.invalid/v1")
            assert logging.getLogger("openai").level == logging.WARNING
            assert logging.getLogger("httpx").level == logging.WARNING
        finally:
            for n, level in before.items():
                logging.getLogger(n).setLevel(level)
            logging.getLogger().handlers[:] = root_handlers

    def test_a_level_set_higher_is_left_alone(self, transport):
        log = logging.getLogger("anthropic")
        before = log.level
        try:
            log.setLevel(logging.ERROR)
            transport.quiet_sdk_logs()
            assert log.level == logging.ERROR
        finally:
            log.setLevel(before)
