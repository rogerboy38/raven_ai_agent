"""TASKS-473b point 1: embeddings only go through a provider as set.

An embedding is requested only through OpenAI, and only when OpenAI is the
``default_provider`` or the ``fallback_provider`` in AI Agent Settings, with
the key decrypted from there. Never a key from site config or the
environment. These tests pin that; no behaviour changes.

The paths that request an embedding: ``utils.vector_store.VectorStore`` (the
only ``embeddings.create`` that has a caller). It is built either without a
key (it reads AI Agent Settings through ``ai_settings.load_settings``) or with
``MemoryMixin._embedding_key()`` (the settings' key, or "" when OpenAI is not
in use). ``OpenAIProvider.embed`` has no caller.

DB-free (tests/conftest.py mocks frappe). The OpenAI SDK class is replaced in
``utils.vector_store``; no test opens a socket.
"""

import ast
import os
import re
from unittest.mock import MagicMock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "raven_ai_agent")
SETTINGS_KEY = "sk-openai-SETTINGS-1111"
ENV_KEY = "sk-openai-ENV-2222"
CONF_KEY = "sk-openai-CONF-3333"


class SettingsDoc:
    def __init__(self, **fields):
        self.fields = {
            "default_provider": "MiniMax",
            "fallback_provider": "",
            **fields,
        }
        self.secrets = {
            "minimax_api_key": "sk-cp-MM-4444",
            "openai_api_key": SETTINGS_KEY,
        }

    def get(self, fieldname, default=None):
        if fieldname in self.secrets:
            return "*" * 8
        return self.fields.get(fieldname, default)

    def get_password(self, fieldname, raise_exception=True):
        return self.secrets[fieldname]


@pytest.fixture()
def env(monkeypatch):
    """Keys in the environment and in site config, which must never be used."""
    import frappe

    monkeypatch.setenv("OPENAI_API_KEY", ENV_KEY)
    conf = {"openai_api_key": CONF_KEY}
    monkeypatch.setattr(frappe, "conf", conf, raising=False)
    monkeypatch.setattr(frappe, "get_conf", MagicMock(return_value=conf), raising=False)
    monkeypatch.setattr(
        frappe, "get_site_config", MagicMock(return_value=conf), raising=False
    )
    monkeypatch.setattr(
        frappe, "logger", MagicMock(return_value=MagicMock()), raising=False
    )
    monkeypatch.setattr(frappe, "log_error", MagicMock(name="log_error"), raising=False)
    monkeypatch.setattr(frappe, "get_single", MagicMock(), raising=False)
    monkeypatch.setattr(frappe, "get_list", MagicMock(return_value=[]), raising=False)
    return frappe


@pytest.fixture()
def sdk(monkeypatch):
    """The OpenAI class as vector_store sees it: records each construction."""
    from raven_ai_agent.utils import vector_store

    built = []

    def factory(*a, **kw):
        built.append(kw)
        client = MagicMock(name="openai-client")
        client.embeddings.create.return_value = MagicMock(
            data=[MagicMock(embedding=[1.0, 0.0])]
        )
        return client

    monkeypatch.setattr(vector_store, "OpenAI", factory)
    return built


def _settings(env, **fields):
    env.get_single.return_value = SettingsDoc(**fields)


class TestVectorStoreReadsTheSettings:
    @pytest.mark.parametrize(
        "default, fallback",
        [
            ("MiniMax", ""),
            ("MiniMax", "DeepSeek"),
            ("Claude", "Ollama"),
            ("DeepSeek", ""),
        ],
    )
    def test_openai_not_in_use_builds_no_client(self, env, sdk, default, fallback):
        from raven_ai_agent.utils import vector_store

        _settings(env, default_provider=default, fallback_provider=fallback)
        with pytest.raises(vector_store.VectorStoreUnavailable):
            vector_store.VectorStore()
        assert sdk == []

    @pytest.mark.parametrize(
        "default, fallback", [("OpenAI", ""), ("MiniMax", "OpenAI"), ("openai", "")]
    )
    def test_openai_in_use_gets_the_settings_key_only(
        self, env, sdk, default, fallback
    ):
        from raven_ai_agent.utils import vector_store

        _settings(env, default_provider=default, fallback_provider=fallback)
        vector_store.VectorStore()
        assert len(sdk) == 1
        assert sdk[0]["api_key"] == SETTINGS_KEY
        assert ENV_KEY not in repr(sdk) and CONF_KEY not in repr(sdk)

    def test_an_empty_key_is_refused_before_the_sdk_could_read_the_env(self, env, sdk):
        from raven_ai_agent.utils import vector_store

        with pytest.raises(vector_store.VectorStoreUnavailable):
            vector_store.VectorStore(api_key="")
        assert sdk == []

    @pytest.mark.parametrize("default, fallback", [("minimax", ""), ("claude", "")])
    def test_a_key_in_the_settings_is_not_enough_without_openai_in_use(
        self, env, sdk, monkeypatch, default, fallback
    ):
        # The store checks the providers itself: even if the settings carried
        # an OpenAI key while OpenAI is not in use, no client is built.
        from raven_ai_agent.api import ai_settings
        from raven_ai_agent.utils import vector_store

        monkeypatch.setattr(
            ai_settings,
            "load_settings",
            lambda: {
                "default_provider": default,
                "fallback_provider": fallback,
                "openai_api_key": SETTINGS_KEY,
            },
        )
        with pytest.raises(vector_store.VectorStoreUnavailable):
            vector_store.VectorStore()
        assert sdk == []

    def test_settings_that_do_not_load_build_no_client(self, env, sdk):
        from raven_ai_agent.api import ai_settings
        from raven_ai_agent.utils import vector_store

        _settings(env, default_provider="")
        with pytest.raises(ai_settings.AISettingsUnavailable):
            vector_store.VectorStore()
        assert sdk == []


class TestTheAgentsEmbeddingKey:
    def _mixin(self, **settings):
        from raven_ai_agent.api.memory_manager import MemoryMixin

        m = MemoryMixin()
        m.user = "user-one"
        m.settings = {"confidence_threshold": 0.7, **settings}
        return m

    @pytest.mark.parametrize(
        "default, fallback", [("minimax", ""), ("minimax", "deepseek"), ("claude", "")]
    )
    def test_not_in_use_is_empty_and_search_builds_no_client(
        self, env, sdk, default, fallback
    ):
        m = self._mixin(
            default_provider=default,
            fallback_provider=fallback,
            openai_api_key=SETTINGS_KEY,
        )
        assert m._embedding_key() == ""
        m.search_memories("what did I say")
        assert sdk == []
        assert env.get_list.called, "the keyword search did not run"

    @pytest.mark.parametrize(
        "default, fallback", [("openai", ""), ("minimax", "openai")]
    )
    def test_in_use_is_the_settings_key(self, env, sdk, default, fallback):
        m = self._mixin(
            default_provider=default,
            fallback_provider=fallback,
            openai_api_key=SETTINGS_KEY,
        )
        assert m._embedding_key() == SETTINGS_KEY
        m.search_memories("what did I say")
        assert [b["api_key"] for b in sdk] == [SETTINGS_KEY]


def _package_sources():
    for base, _dirs, files in os.walk(PKG):
        if os.sep + "tests" in base or base.endswith("tests"):
            continue
        for name in files:
            if name.endswith(".py"):
                path = os.path.join(base, name)
                with open(path, encoding="utf-8") as f:
                    yield os.path.relpath(path, ROOT), f.read()


class TestEveryEmbeddingPath:
    def test_embeddings_are_requested_in_two_files_only(self):
        files = sorted(
            rel for rel, text in _package_sources() if "embeddings.create" in text
        )
        assert files == [
            "raven_ai_agent/providers/openai_provider.py",
            "raven_ai_agent/utils/vector_store.py",
        ]

    def test_the_provider_embed_method_has_no_caller(self):
        callers = [rel for rel, text in _package_sources() if ".embed(" in text]
        assert callers == []

    def test_every_vector_store_is_built_from_the_settings(self):
        calls = []
        for rel, text in _package_sources():
            for node in ast.walk(ast.parse(text)):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "VectorStore"
                ):
                    calls.append((rel, ast.unparse(node)))
        assert calls, "no VectorStore construction found"
        for rel, src in calls:
            assert src in (
                "VectorStore()",
                "VectorStore(api_key=self._embedding_key())",
            ), f"{rel}: {src}"

    def test_vector_store_reads_no_env_and_no_site_config(self):
        with open(os.path.join(PKG, "utils", "vector_store.py")) as f:
            text = f.read()
        for needle in (
            "os.environ",
            "getenv",
            "frappe.conf",
            "get_conf",
            "get_site_config",
        ):
            assert needle not in text, needle
        # the settings read is the strict one, never a raw doc attribute
        assert re.search(r"ai_settings\.load_settings\(\)", text)
        assert not re.search(r"=\s*settings\.openai_api_key", text)
