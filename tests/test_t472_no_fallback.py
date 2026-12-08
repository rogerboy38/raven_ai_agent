"""TASKS-472 E.4: no silent fallback.

If AI Agent Settings cannot load (a read that raises, a provider name unset or
unknown, a stored secret of a provider in use that fails to decrypt), the agent
stops: one Error Log row (title, field, exception class; no secret) and one
reply in English and Spanish, with no routing and no provider call. Keys never
come from site config or the environment, and no provider is used but
default_provider / fallback_provider as set.

DB-free (tests/conftest.py mocks frappe). Every provider client constructor is
replaced by a tripwire, so a provider that is even built fails the test.
"""

from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture(autouse=True)
def _author_holds_the_agent_role(monkeypatch):
    """TASKS-475e ruling 1: the chat messages in this file come from an
    AI Agent User (doc.owner), so they pass the role check and are routed."""
    import frappe

    monkeypatch.setattr(
        frappe, "get_roles", lambda *a, **k: ["AI Agent User"], raising=False
    )


SECRET = "sk-cp-THIS-MUST-NOT-LEAK-0000"


class SettingsDoc:
    """AI Agent Settings as frappe.get_single returns it: Password fields hold
    masked stars; get_password decrypts, or raises for a broken ciphertext."""

    def __init__(self, fields=None, secrets=None, broken=()):
        self.fields = {
            "enabled": 1,
            "default_provider": "MiniMax",
            "fallback_provider": "",
            "minimax_model": "MiniMax-M3",
            "max_tokens": 2000,
        }
        self.fields.update(fields or {})
        self.secrets = dict(
            secrets if secrets is not None else {"minimax_api_key": SECRET}
        )
        self.broken = set(broken)
        self.password_reads = []

    def get(self, fieldname, default=None):
        if fieldname in self.secrets or fieldname in self.broken:
            return "*" * 10
        return self.fields.get(fieldname, default)

    def get_password(self, fieldname, raise_exception=True):
        self.password_reads.append(fieldname)
        if fieldname in self.broken:
            import frappe

            # frappe.utils.password.decrypt throws ValidationError; the text is
            # made to carry the secret so the test can prove it is not logged.
            raise frappe.ValidationError(
                f"Failed to decrypt key AI Agent Settings.{fieldname} {SECRET}"
            )
        return self.secrets[fieldname]


@pytest.fixture()
def fm(monkeypatch):
    import frappe

    frappe.logger = MagicMock(return_value=MagicMock())
    frappe.conf = {
        "openai_api_key": "sk-site-config",
        "minimax_api_key": "site-config-minimax",
        "MINIMAX_GROUP_ID": "999",
        "ollama_base_url": "http://127.0.0.9:1/v1",
    }
    for k, v in {
        "OPENAI_API_KEY": "sk-env",
        "RAVEN_OPENAI_API_KEY": "sk-env2",
        "MINIMAX_API_KEY": "env-minimax",
        "MINIMAX_CP_KEY": "env-cp",
        "RAVEN_MINIMAX_CP_KEY": "env-cp2",
    }.items():
        monkeypatch.setenv(k, v)
    frappe.get_doc = MagicMock(name="get_doc")
    frappe.enqueue = MagicMock(name="enqueue")
    frappe.delete_doc = MagicMock()
    frappe.log_error = MagicMock(name="log_error")
    frappe.db.commit = MagicMock()
    frappe.flags = MagicMock()

    def gsv(doctype, field, *a, **kw):
        return {
            "enabled": 1,
            "agent_pipeline_v2_enabled": 0,
            "pipeline_ack_enabled": 0,
        }.get(field)

    frappe.db.get_single_value = MagicMock(side_effect=gsv)
    return frappe


@pytest.fixture()
def tripwire(monkeypatch):
    """Any provider client built is recorded; the test asserts none was."""
    from raven_ai_agent.providers import deepseek, minimax, ollama, openai_provider

    built = []

    class Trip:
        def __init__(self, *a, **kw):
            built.append(kw.get("base_url") or "client")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, *a, **kw):
            built.append("POST")
            raise AssertionError("a provider was called")

    monkeypatch.setattr(minimax.httpx, "Client", Trip)
    for mod in (openai_provider, deepseek, ollama):
        monkeypatch.setattr(mod, "OpenAI", Trip)
    return built


def _msg(text):
    doc = MagicMock()
    doc.name = "MSG-1"
    doc.text = f"<p>{text}</p>"
    doc.is_bot_message = 0
    doc.channel_id = "chan-1"
    doc.owner = "user-one"
    return doc


def _posted(fm):
    out = []
    for c in fm.get_doc.call_args_list:
        if (
            c.args
            and isinstance(c.args[0], dict)
            and c.args[0].get("doctype") == "Raven Message"
        ):
            out.append(c.args[0]["text"])
    for c in fm.get_doc.return_value.send_message.call_args_list:
        out.append(c.kwargs.get("text"))
    return out


def _assert_one_row_no_secret(fm, field=None, cls=None):
    assert fm.log_error.call_count == 1, fm.log_error.call_args_list
    kw = fm.log_error.call_args.kwargs
    assert kw["title"] == "AI Agent Settings could not be read"
    for leak in (SECRET, "Failed to decrypt", "sk-site-config", "sk-env"):
        assert leak not in kw["message"] and leak not in kw["title"]
    if field:
        assert f"field: {field}" in kw["message"]
    if cls:
        assert f"exception: {cls}" in kw["message"]
    return kw["message"].split("ref: ")[1].split("\n")[0]


def _hook(fm, text):
    from raven_ai_agent.api import agent as agent_mod

    with (
        patch("raven_ai_agent.api.agent.RaymondLucyAgent") as v1,
        patch("raven_ai_agent.agents.iot_agent.IoTAgent") as iot,
        patch("raven_ai_agent.skills.router.SkillRouter") as router,
        patch("raven_ai_agent.api.pipeline_v2.dispatch") as dispatch,
    ):
        agent_mod.handle_raven_message_internal(_msg(text), "after_insert")
    return [m for m in (v1, iot, router, dispatch) if m.called]


BROKEN_CASES = [
    (
        "decrypt",
        dict(broken=("minimax_api_key",), secrets={}),
        "minimax_api_key",
        "ValidationError",
    ),
    # TASKS-475b ruling 2: minimax_cp_key is no longer read, so its broken
    # ciphertext stops nothing (tests/test_t475b_r2_ghost_fields.py).
    ("no-default", dict(fields={"default_provider": ""}), "default_provider", None),
    (
        "unknown-default",
        dict(fields={"default_provider": "Gemini"}),
        "default_provider",
        None,
    ),
    (
        "unknown-fallback",
        dict(fields={"fallback_provider": "Gemini"}),
        "fallback_provider",
        None,
    ),
    (
        "fallback-decrypt",
        dict(fields={"fallback_provider": "OpenAI"}, broken=("openai_api_key",)),
        "openai_api_key",
        "ValidationError",
    ),
]


class TestSettingsFailureStops:
    @pytest.mark.parametrize(
        "text",
        ["@ai what are my open orders", "@iot ask hello", "@ai help", "@executive"],
    )
    @pytest.mark.parametrize(
        "case,doc_kw,field,cls", BROKEN_CASES, ids=[c[0] for c in BROKEN_CASES]
    )
    def test_one_row_bilingual_reply_no_provider(
        self, fm, tripwire, text, case, doc_kw, field, cls
    ):
        fm.get_single = MagicMock(return_value=SettingsDoc(**doc_kw))
        reached = _hook(fm, text)
        assert reached == [], "routing ran although the settings did not load"
        assert tripwire == [], "a provider client was built"
        assert not fm.enqueue.called
        ref = _assert_one_row_no_secret(fm, field, cls)
        texts = _posted(fm)
        assert len(texts) == 1
        assert "The AI settings could not be read" in texts[0]
        assert "No se pudo leer la configuración de IA" in texts[0]
        assert ref in texts[0]
        assert SECRET not in texts[0]

    def test_get_single_raising_stops_the_same_way(self, fm, tripwire):
        fm.get_single = MagicMock(side_effect=RuntimeError("cannot load"))
        assert _hook(fm, "@ai what are my open orders") == []
        _assert_one_row_no_secret(fm, "AI Agent Settings", "RuntimeError")
        assert len(_posted(fm)) == 1 and tripwire == []

    def test_switched_off_with_broken_settings_is_silent(self, fm, tripwire):
        fm.db.get_single_value = MagicMock(return_value=0)
        fm.get_single = MagicMock(
            return_value=SettingsDoc(broken=("minimax_api_key",), secrets={})
        )
        assert _hook(fm, "@ai what are my open orders") == []
        assert not fm.log_error.called and _posted(fm) == [] and tripwire == []


class TestLoaderReadsOnlyWhatIsSet:
    def test_an_unused_providers_broken_key_is_not_read(self, fm):
        from raven_ai_agent.api import ai_settings

        doc = SettingsDoc(broken=("openai_api_key", "deepseek_api_key"))
        fm.get_single = MagicMock(return_value=doc)
        out = ai_settings.load_settings()
        assert out["default_provider"] == "minimax" and out["minimax_api_key"] == SECRET
        assert "openai_api_key" not in out and "deepseek_api_key" not in out
        assert set(doc.password_reads) <= {"minimax_api_key", "minimax_cp_key"}

    def test_loader_reads_no_site_config_and_no_env(self, fm):
        from raven_ai_agent.api import ai_settings

        fm.get_single = MagicMock(return_value=SettingsDoc(secrets={}))
        out = ai_settings.load_settings()
        assert out.get("minimax_api_key") is None and out.get("openai_api_key") is None
        assert out["minimax_group_id"] is None

    def test_only_ai_agent_settings_is_read(self, fm):
        from raven_ai_agent.api.agent import RaymondLucyAgent
        from raven_ai_agent.api import ai_settings

        fm.get_single = MagicMock(side_effect=RuntimeError("cannot load"))
        with pytest.raises(ai_settings.AISettingsUnavailable):
            RaymondLucyAgent._get_settings(RaymondLucyAgent.__new__(RaymondLucyAgent))
        assert [c.args[0] for c in fm.get_single.call_args_list] == [
            "AI Agent Settings"
        ]


class TestNoKeyFromSiteConfigOrEnv:
    @pytest.mark.parametrize(
        "provider,settings",
        [
            ("minimax", {"minimax_api_key": None, "minimax_cp_key": None}),
            ("openai", {"openai_api_key": None}),
            ("deepseek", {"deepseek_api_key": None}),
        ],
    )
    def test_a_provider_without_a_settings_key_is_not_built(
        self, fm, tripwire, provider, settings
    ):
        from raven_ai_agent.providers import get_provider

        with pytest.raises(ValueError):
            get_provider(provider, dict(settings))
        assert tripwire == []

    def test_resolve_secret_takes_the_settings_value_only(self, fm):
        from raven_ai_agent.providers._secrets import resolve_secret

        assert (
            resolve_secret({"openai_api_key": "sk-settings"}, db_field="openai_api_key")
            == "sk-settings"
        )
        assert (
            resolve_secret(
                {"openai_api_key": "*****"}, db_field="openai_api_key", required=False
            )
            is None
        )

    def test_minimax_group_id_is_not_taken_from_site_config(self, fm, tripwire):
        from raven_ai_agent.providers.minimax import MiniMaxProvider

        assert MiniMaxProvider({"minimax_api_key": "k"}).group_id == "0"

    def test_ollama_without_a_base_url_is_not_built(self, fm, tripwire):
        from raven_ai_agent.providers.ollama import OllamaProvider

        with pytest.raises(ValueError):
            OllamaProvider({"ollama_base_url": None})
        assert tripwire == []


class TestNoProviderButTheOnesSet:
    def _agent(self, settings):
        from raven_ai_agent.api.agent import RaymondLucyAgent

        with patch.object(RaymondLucyAgent, "_get_settings", lambda self: settings):
            return RaymondLucyAgent("user-one")

    def test_a_default_that_cannot_be_built_does_not_become_openai(self, fm, tripwire):
        a = self._agent(
            {
                "default_provider": "minimax",
                "fallback_provider": "",
                "openai_api_key": "sk-x",
                "minimax_api_key": None,
            }
        )
        assert a.provider is None and a.provider_name == ""
        assert tripwire == []

    def test_the_fallback_as_set_is_used(self, fm, tripwire):
        from raven_ai_agent.providers.openai_provider import OpenAIProvider

        a = self._agent(
            {
                "default_provider": "minimax",
                "fallback_provider": "openai",
                "openai_api_key": "sk-x",
                "minimax_api_key": None,
                "model": None,
            }
        )
        assert (
            isinstance(a.provider._inner, OpenAIProvider)
            and a.provider_name == "openai"
        )
        assert (
            a.provider.default_model == "gpt-4o-mini"
        )  # OpenAI's own default, OpenAI being set

    def test_v2_override_outside_the_set_is_ignored(self, fm, tripwire):
        fm.get_single = MagicMock(return_value=SettingsDoc())
        with (
            patch("raven_ai_agent.api.agent_v2.get_provider") as gp,
            patch("raven_ai_agent.api.agent_v2.CostMonitor"),
            patch("raven_ai_agent.api.agent_v2.get_router"),
        ):
            from raven_ai_agent.api.agent_v2 import RaymondLucyAgentV2

            RaymondLucyAgentV2("user-one", provider_override="openai")
        assert [c.args[0] for c in gp.call_args_list] == ["minimax"]

    def test_v2_secondaries_are_the_fallback_only(self, fm):
        with patch("raven_ai_agent.api.agent_v2.get_provider") as gp:
            from raven_ai_agent.api.agent_v2 import RaymondLucyAgentV2

            a = RaymondLucyAgentV2.__new__(RaymondLucyAgentV2)
            a.settings = {
                "default_provider": "minimax",
                "fallback_provider": "deepseek",
            }
            a.provider = MagicMock()
            a.provider.name = "minimax"
            out = a._collect_secondary_providers()
        assert list(out) == ["deepseek"]
        assert [c.args[0] for c in gp.call_args_list] == ["deepseek"]

    def test_memory_search_sends_nothing_to_openai_unless_it_is_set(self, fm):
        from raven_ai_agent.api.memory_manager import MemoryMixin

        m = MemoryMixin()
        m.settings = {
            "default_provider": "minimax",
            "fallback_provider": "",
            "openai_api_key": "sk-x",
        }
        assert m._embedding_key() == ""
        m.settings = {
            "default_provider": "minimax",
            "fallback_provider": "openai",
            "openai_api_key": "sk-x",
        }
        assert m._embedding_key() == "sk-x"


class TestOtherEntryPoints:
    @pytest.fixture(autouse=True)
    def _agent_role(self, monkeypatch):
        # TASKS-475c ruling 3: the caller of these whitelisted APIs holds the
        # agent role (the role rules are in test_t475c_r3_whitelist_lock.py).
        import frappe

        monkeypatch.setattr(
            frappe,
            "get_roles",
            MagicMock(return_value=["AI Agent User"]),
            raising=False,
        )

    def test_process_message_api(self, fm, tripwire):
        from raven_ai_agent.api import agent as agent_mod

        fm.get_single = MagicMock(
            return_value=SettingsDoc(broken=("minimax_api_key",), secrets={})
        )
        out = agent_mod.process_message("show my orders")
        assert out["error"] == "AI_SETTINGS_UNREADABLE"
        assert out["error_ref"] == _assert_one_row_no_secret(
            fm, "minimax_api_key", "ValidationError"
        )
        assert "No se pudo leer" in out["response"] and tripwire == []

    def test_pipeline_job_with_unloadable_settings(self, fm, tripwire):
        from raven_ai_agent.api import pipeline_v2

        fm.get_single = MagicMock(
            return_value=SettingsDoc(broken=("minimax_api_key",), secrets={})
        )
        pipeline_v2.process_command(
            request_id="r1",
            message_name="MSG-1",
            channel_id="chan-1",
            query="what are my open orders",
            user="user-one",
            ack_name=None,
        )
        ref = _assert_one_row_no_secret(fm, "minimax_api_key", "ValidationError")
        texts = _posted(fm)
        assert len(texts) == 1 and ref in texts[0] and "No se pudo leer" in texts[0]
        assert tripwire == []
