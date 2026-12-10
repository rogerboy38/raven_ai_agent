"""TASKS-472, second read: the findings fixed after the first build.

Stubs only. Nothing here opens a socket: the GitHub token is a fake string,
`requests` is a tripwire and every provider client is a recording stub.
"""

import inspect
import sys
import types
from unittest.mock import ANY, MagicMock

import pytest


@pytest.fixture(autouse=True)
def _author_holds_the_agent_role(monkeypatch):
    """TASKS-475e ruling 1: the chat messages in this file come from an
    AI Agent User (doc.owner), so they pass the role check and are routed."""
    import frappe

    monkeypatch.setattr(
        frappe, "get_roles", lambda *a, **k: ["AI Agent User"], raising=False
    )


FAKE_PAT = "ghp_FAKE_TEST_TOKEN_0000"


# ---------------------------------------------------------------------------
# Finding 1: the bug reporter's GitHub token keeps its own sources
# ---------------------------------------------------------------------------


@pytest.fixture()
def clean_token_env(monkeypatch):
    import frappe

    for name in (
        "RAVEN_BUG_REPORTER_GITHUB_TOKEN",
        "GITHUB_TOKEN",
        "OPENAI_API_KEY",
        "RAVEN_OPENAI_API_KEY",
        "MINIMAX_API_KEY",
        "DEEPSEEK_API_KEY",
        "ANTHROPIC_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        frappe, "logger", MagicMock(return_value=MagicMock()), raising=False
    )
    monkeypatch.setattr(frappe, "conf", {}, raising=False)
    calls = []
    pw = types.ModuleType("frappe.utils.password")

    def get_decrypted_password(doctype, name, fieldname, raise_exception=True):
        calls.append((doctype, name, fieldname, raise_exception))
        return None

    pw.get_decrypted_password = get_decrypted_password
    monkeypatch.setitem(sys.modules, "frappe.utils.password", pw)
    return frappe, pw, calls


def _both():
    from raven_ai_agent.bug_reporter import setup
    from raven_ai_agent.bug_reporter.destinations import github

    return setup._get_token(), github._resolve_token()


class TestBugReporterToken:
    def test_env_github_token_is_returned_by_both(self, clean_token_env, monkeypatch):
        monkeypatch.setenv("GITHUB_TOKEN", FAKE_PAT)
        assert _both() == (FAKE_PAT, FAKE_PAT)

    def test_namespaced_env_wins_over_github_token(self, clean_token_env, monkeypatch):
        monkeypatch.setenv("GITHUB_TOKEN", "ghp_FAKE_generic")
        monkeypatch.setenv("RAVEN_BUG_REPORTER_GITHUB_TOKEN", FAKE_PAT)
        assert _both() == (FAKE_PAT, FAKE_PAT)

    def test_site_config_key_is_a_source(self, clean_token_env, monkeypatch):
        frappe, _, _ = clean_token_env
        monkeypatch.setattr(
            frappe, "conf", {"bug_reporter_github_token": FAKE_PAT}, raising=False
        )
        assert _both() == (FAKE_PAT, FAKE_PAT)

    def test_decrypted_field_is_the_last_source_and_never_raises(
        self, clean_token_env, monkeypatch
    ):
        _, pw, calls = clean_token_env
        monkeypatch.setattr(
            pw,
            "get_decrypted_password",
            lambda d, n, f, raise_exception=True: calls.append(
                (d, n, f, raise_exception)
            )
            or FAKE_PAT,
        )
        assert _both() == (FAKE_PAT, FAKE_PAT)
        assert (
            calls
            == [
                (
                    "AI Agent Settings",
                    "AI Agent Settings",
                    "bug_reporter_github_token",
                    False,
                )
            ]
            * 2
        )

    def test_masked_stars_and_nothing_set_give_none(self, clean_token_env, monkeypatch):
        monkeypatch.setenv("GITHUB_TOKEN", "********")
        assert _both() == (None, None)

    def test_the_bug_reporter_does_not_use_the_provider_helper(self):
        from raven_ai_agent.bug_reporter import setup
        from raven_ai_agent.bug_reporter.destinations import github

        for fn in (setup._get_token, github._resolve_token):
            assert "providers._secrets" not in inspect.getsource(fn)


class TestProviderSecretsStayStrict:
    """E.4 is untouched: an AI provider secret comes only from the settings dict."""

    def test_resolve_secret_takes_no_env_site_config_or_db_source(self):
        from raven_ai_agent.providers._secrets import resolve_secret

        params = set(inspect.signature(resolve_secret).parameters)
        assert not params & {"env_vars", "site_config_keys", "db_doctype"}

    def test_env_and_site_config_do_not_reach_a_provider(
        self, clean_token_env, monkeypatch
    ):
        frappe, pw, calls = clean_token_env
        for name in (
            "GITHUB_TOKEN",
            "OPENAI_API_KEY",
            "RAVEN_OPENAI_API_KEY",
            "MINIMAX_API_KEY",
        ):
            monkeypatch.setenv(name, "sk-from-env")
        monkeypatch.setattr(
            frappe,
            "conf",
            {"openai_api_key": "sk-site-config", "minimax_api_key": "sk-site-config"},
            raising=False,
        )
        from raven_ai_agent.providers._secrets import resolve_secret

        for field in ("openai_api_key", "minimax_api_key", "bug_reporter_github_token"):
            assert resolve_secret({}, db_field=field, required=False) is None
            with pytest.raises(ValueError):
                resolve_secret({field: "********"}, db_field=field)
        assert (
            resolve_secret({"openai_api_key": "sk-set"}, db_field="openai_api_key")
            == "sk-set"
        )
        assert calls == []  # no quiet database read either

    def test_no_provider_module_imports_the_bug_reporter_token(self):
        import pathlib

        import raven_ai_agent.providers as providers

        for path in pathlib.Path(providers.__file__).parent.glob("*.py"):
            text = path.read_text()
            assert (
                "bug_reporter" not in text and "resolve_github_token" not in text
            ), path.name


# ---------------------------------------------------------------------------
# Finding 2: a sensor threshold alert reaches no agent and no provider
# ---------------------------------------------------------------------------

from test_t472_iot import _send, fm, minimax_stub  # noqa: E402,F401


def _alert_text_from_the_sensor_code(frappe):
    """The exact text raven_ai_agent/api.py posts for a threshold breach."""
    from raven_ai_agent.raven_ai_agent import api as sensor_api

    inserted = []
    frappe.db.get_value = MagicMock(return_value="chan-iot")
    frappe.get_doc = MagicMock(side_effect=lambda d: inserted.append(d) or MagicMock())
    reading = MagicMock(
        device_name="dev-7", temperature="41.5", humidity="90", battery_level="10"
    )
    sensor_api._check_thresholds(reading)
    assert len(inserted) == 1 and inserted[0]["doctype"] == "Raven Message"
    return inserted[0]["text"]


def _post_raw(text):
    from raven_ai_agent.api import agent as agent_mod

    doc = MagicMock()
    doc.name = "MSG-ALERT"
    doc.text = text
    doc.is_bot_message = 0
    doc.channel_id = "chan-iot"
    doc.owner = "user-one"
    agent_mod.handle_raven_message_internal(doc, "after_insert")


def _bot_replies(fm):
    return fm.get_doc.return_value.send_message.call_args_list


class TestSensorAlertReachesNoAgent:
    def test_the_real_alert_text_reaches_no_provider_and_gets_no_reply(
        self, fm, minimax_stub
    ):
        sent, _ = minimax_stub
        text = _alert_text_from_the_sensor_code(fm)
        assert text.startswith("IoT ALERT from dev-7:\n  ")
        bot = MagicMock(name="bot")
        fm.get_doc = MagicMock(return_value=bot)
        fm.get_single = MagicMock(
            side_effect=AssertionError("settings read for an alert")
        )
        _post_raw(text)
        assert sent == []
        assert not bot.send_message.called
        assert not fm.log_error.called

    def test_alert_wrapped_in_a_paragraph_is_also_ignored(self, fm, minimax_stub):
        sent, _ = minimax_stub
        _send("IoT ALERT from dev-7:\n  HIGH TEMP: 41.0C on dev-7")
        assert sent == [] and not _bot_replies(fm) and not fm.log_error.called

    def test_alert_is_ignored_with_v2_on_too(self, fm, minimax_stub):
        sent, _ = minimax_stub
        fm.db.get_single_value = MagicMock(
            side_effect=lambda dt, f, *a, **k: {
                "enabled": 1,
                "agent_pipeline_v2_enabled": 1,
            }.get(f)
        )
        _send("IoT ALERT from dev-7:\n  LOW BATTERY: 10% on dev-7")
        assert sent == [] and not _bot_replies(fm) and not fm.enqueue.called

    def test_a_real_iot_question_still_reaches_the_stub(self, fm, minimax_stub):
        sent, _ = minimax_stub
        _send("@iot ask what does a DHT22 measure")
        assert len(sent) == 1
        assert [c.kwargs["text"] for c in _bot_replies(fm)] == ["iot stub answer"]

    @pytest.mark.parametrize(
        "text",
        [
            # TASKS-473 F.4: bare words route nothing, so each near miss
            # carries the @iot mention; the alert exclusion stays this narrow.
            "iot alert from dev-7:\n  HIGH TEMP: 41.0C on dev-7 @iot",  # not the exact case
            "@iot IoT ALERT from dev-7:\n  HIGH TEMP: 41.0C on dev-7",  # addressed to @iot
            "IoT ALERT from dev-7: what does it mean? @iot",  # no alert line
            "Please explain this IoT ALERT from dev-7:\n  HIGH TEMP @iot",  # not at the start
        ],
    )
    def test_only_the_exact_alert_sentence_is_excluded(self, fm, minimax_stub, text):
        sent, _ = minimax_stub
        _send(text)
        assert len(sent) == 1, text

    def test_the_exclusion_sits_in_the_gate_not_in_the_routing(self):
        from raven_ai_agent.api import agent as agent_mod

        assert (
            agent_mod._agent_addressed(
                "IoT ALERT from dev-7:\n  HIGH TEMP: 41.0C on dev-7"
            )
            is False
        )
        assert (
            agent_mod._agent_addressed("IoT ALERT from dev-7: is it hot? @iot") is True
        )
        # TASKS-473 F.4: without the mention the bare "IoT" addresses nobody.
        assert agent_mod._agent_addressed("IoT ALERT from dev-7: is it hot?") is False
        assert agent_mod._agent_addressed("@iot status") is True


# ---------------------------------------------------------------------------
# Finding 3: the whitelisted vector APIs honour the switch; embeddings only
# for OpenAI as set; no environment key for the multimodal client
# ---------------------------------------------------------------------------

from test_t472_iot import SettingsDoc  # noqa: E402

OPENAI_KEY = "sk-openai-SET-3333"
OPENAI_URL = "https://api.openai.com/v1"  # the SDK's own default, now explicit


def _switch(fm, enabled):
    fm.db.get_single_value = MagicMock(
        side_effect=lambda dt, f, *a, **k: {
            "enabled": enabled,
            "agent_pipeline_v2_enabled": 0,
        }.get(f)
    )


@pytest.fixture()
def openai_stub(monkeypatch, fm):
    """Both ways the code builds an OpenAI client, recorded; no socket."""
    import openai

    from raven_ai_agent.utils import vector_store

    built = []

    def make(*a, **kw):
        client = MagicMock(name="OpenAI-client")
        client.embeddings.create.return_value = MagicMock(
            data=[MagicMock(embedding=[1.0, 0.0, 0.0])]
        )
        built.append({"kwargs": kw, "client": client})
        return client

    monkeypatch.setattr(vector_store, "OpenAI", make)
    monkeypatch.setattr(openai, "OpenAI", make)
    doc = SettingsDoc(default_provider="OpenAI")
    doc.secrets["openai_api_key"] = OPENAI_KEY
    fm.get_single = MagicMock(return_value=doc)
    fm.get_doc = MagicMock(return_value=doc)
    fm.get_list = MagicMock(return_value=[])
    fm.get_all = MagicMock(return_value=[])
    fm.db.sql = MagicMock(return_value=[])
    return built


def _embedding_calls(built):
    return sum(b["client"].embeddings.create.call_count for b in built)


def _vector_api_calls():
    from raven_ai_agent.api import enhanced_search as es
    from raven_ai_agent.utils import vector_store as vs

    return {
        "vector_search": lambda: vs.vector_search("user-one", "what did we decide"),
        "store_with_embedding": lambda: vs.store_with_embedding(
            "user-one", "a fact to keep"
        ),
        "backfill_embeddings": lambda: vs.backfill_embeddings("user-one"),
        "find_duplicate_memories": lambda: vs.find_duplicate_memories("user-one"),
        "enhanced_search": lambda: es.enhanced_search("user-one", "what did we decide"),
        "semantic_search_api": lambda: es.semantic_search_api(
            "user-one", "what did we decide"
        ),
    }


VECTOR_APIS = [
    "vector_search",
    "store_with_embedding",
    "backfill_embeddings",
    "find_duplicate_memories",
    "enhanced_search",
    "semantic_search_api",
]


class TestVectorApisHonourTheSwitch:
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

    @pytest.mark.parametrize("api", VECTOR_APIS)
    def test_switched_off_no_client_no_embedding_and_the_off_answer(
        self, fm, openai_stub, api
    ):
        from raven_ai_agent.api import ai_settings

        _switch(fm, 0)
        fm.get_single = MagicMock(side_effect=AssertionError("settings read while off"))
        out = _vector_api_calls()[api]()
        assert openai_stub == [] and _embedding_calls(openai_stub) == 0
        assert out == {
            "success": False,
            "response": ai_settings.AGENT_DISABLED_REPLY,
            "error": "AI_AGENT_DISABLED",
        }
        assert not fm.log_error.called

    @pytest.mark.parametrize("api", VECTOR_APIS)
    def test_unreadable_switch_is_one_row_and_no_client(self, fm, openai_stub, api):
        fm.db.get_single_value = MagicMock(side_effect=RuntimeError("db"))
        out = _vector_api_calls()[api]()
        assert openai_stub == []
        assert out["success"] is False and fm.log_error.call_count == 1

    def test_switched_on_vector_search_asks_for_one_embedding(self, fm, openai_stub):
        _switch(fm, 1)
        from raven_ai_agent.utils import vector_store as vs

        assert vs.vector_search("user-one", "what did we decide") == []
        assert _embedding_calls(openai_stub) == 1
        # TASKS-475e ruling 5: plus the explicit base URL
        assert openai_stub[0]["kwargs"] == {
            "api_key": OPENAI_KEY,
            "base_url": OPENAI_URL,
            "max_retries": 0,  # TASKS-490 A5: api/retry.py retries
            "http_client": ANY,  # TASKS-490 A9: the certifi CA context
        }


class TestVectorStoreKeyOnlyForOpenAIAsSet:
    """R11: the OpenAI key goes to VectorStore only when OpenAI is default or fallback."""

    @pytest.mark.parametrize("default", ["MiniMax", "DeepSeek", "Claude"])
    def test_other_default_and_no_fallback_refuses_without_a_client(
        self, fm, openai_stub, default
    ):
        from raven_ai_agent.utils.vector_store import VectorStore

        doc = SettingsDoc(default_provider=default)
        doc.secrets.update(
            {
                "openai_api_key": OPENAI_KEY,
                "deepseek_api_key": "d",
                "claude_api_key": "c",
            }
        )
        fm.get_single = MagicMock(return_value=doc)
        with pytest.raises(ValueError):
            VectorStore()
        assert openai_stub == []

    def test_openai_as_fallback_gets_the_decrypted_key(self, fm, openai_stub):
        from raven_ai_agent.utils.vector_store import VectorStore

        doc = SettingsDoc(default_provider="MiniMax", fallback_provider="OpenAI")
        doc.secrets["openai_api_key"] = OPENAI_KEY
        fm.get_single = MagicMock(return_value=doc)
        VectorStore()
        assert [b["kwargs"] for b in openai_stub] == [
            # TASKS-475e ruling 5; TASKS-490 A5 max_retries=0
            {
                "api_key": OPENAI_KEY,
                "base_url": OPENAI_URL,
                "max_retries": 0,
                "http_client": ANY,  # TASKS-490 A9
            }
        ]


class TestMultimodalNoEnvironmentKey:
    """R10: MultimodalIngest takes no key from the environment."""

    @pytest.fixture()
    def env_key(self, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "sk-from-env")
        monkeypatch.setenv("OPENAI_BASE_URL", "http://provider.invalid/v1")

    def test_settings_unreadable_gives_no_client(self, fm, openai_stub, env_key):
        from raven_ai_agent.api.multimodal_ingest import MultimodalIngest

        fm.get_doc = MagicMock(side_effect=RuntimeError("settings"))
        assert MultimodalIngest("user-one").client is None
        assert openai_stub == []

    def test_no_settings_key_gives_no_client(self, fm, openai_stub, env_key):
        from raven_ai_agent.api.multimodal_ingest import MultimodalIngest

        doc = MagicMock()
        doc.get_password.return_value = None
        doc.get.return_value = None
        fm.get_doc = MagicMock(return_value=doc)
        assert MultimodalIngest("user-one").client is None
        assert openai_stub == []


# ---------------------------------------------------------------------------
# Finding 6: V2 writes the "not configured" row when no provider can be built
# ---------------------------------------------------------------------------

QUERY = "what is the weather of the plant today"


def _keyless(fm, **fields):
    doc = SettingsDoc(**fields)
    doc.secrets = {}
    fm.get_single = MagicMock(return_value=doc)
    fm.get_roles = MagicMock(return_value=[])
    fm.get_all = MagicMock(return_value=[])
    fm.get_list = MagicMock(return_value=[])
    return doc


def _rows(fm):
    return [
        (c.kwargs.get("title"), c.kwargs.get("message", ""))
        for c in fm.log_error.call_args_list
    ]


class TestV2ProviderNotBuilt:
    def test_one_not_configured_row_and_the_fixed_bilingual_reply(
        self, fm, minimax_stub
    ):
        sent, _ = minimax_stub
        _keyless(fm)
        from raven_ai_agent.api.agent_v2 import RaymondLucyAgentV2
        from raven_ai_agent.api.llm_call import (
            ProviderCallFailed,
            provider_failed_reply,
        )

        res = RaymondLucyAgentV2("user-one").process_query(QUERY)
        assert sent == []
        rows = _rows(fm)
        assert len(rows) == 1
        title, message = rows[0]
        assert title == "AI provider error (minimax)"
        assert (
            "status: not configured" in message and "exception: ValueError" in message
        )
        ref = message.split("ref: ")[1].split("\n")[0]
        assert res["success"] is False and res["provider"] == "unavailable"
        assert res["response"] == provider_failed_reply(
            ProviderCallFailed(ref, ["not configured"])
        )
        assert (
            "Detail" not in res["response"] and "minimax_api_key" not in res["response"]
        )
        assert (
            "No se pudo" not in res["response"]
            and "no está configurado" in res["response"]
        )

    def test_default_and_fallback_unbuilt_give_two_rows_with_one_ref(
        self, fm, minimax_stub
    ):
        _keyless(fm, fallback_provider="OpenAI")
        from raven_ai_agent.api.agent_v2 import RaymondLucyAgentV2

        res = RaymondLucyAgentV2("user-one").process_query(QUERY)
        rows = _rows(fm)
        assert [t for t, _ in rows] == [
            "AI provider error (minimax)",
            "AI provider error (openai)",
        ]
        refs = {m.split("ref: ")[1].split("\n")[0] for _, m in rows}
        assert len(refs) == 1 and f"`{refs.pop()}`" in res["response"]

    def test_v1_and_v2_answer_alike(self, fm, minimax_stub):
        _keyless(fm)
        from raven_ai_agent.api.agent import RaymondLucyAgent
        from raven_ai_agent.api.agent_v2 import RaymondLucyAgentV2

        v2 = RaymondLucyAgentV2("user-one").process_query(QUERY)["response"]
        v1 = RaymondLucyAgent("user-one").process_query(QUERY)["response"]
        (_, m2), (_, m1) = _rows(fm)
        ref2, ref1 = (m.split("ref: ")[1].split("\n")[0] for m in (m2, m1))
        assert v2.replace(ref2, "REF") == v1.replace(ref1, "REF")
        assert m2.replace(ref2, "REF") == m1.replace(ref1, "REF")

    def test_building_the_agent_alone_writes_no_row(self, fm, minimax_stub):
        _keyless(fm)
        from raven_ai_agent.api.agent_v2 import RaymondLucyAgentV2

        agent = RaymondLucyAgentV2("user-one")
        assert agent.provider is None and not fm.log_error.called


class TestMiniMaxNamesTheRealField:
    def test_the_not_configured_message_names_minimax_api_key(self, fm):
        from raven_ai_agent.providers import minimax

        with pytest.raises(ValueError) as exc:
            minimax.MiniMaxProvider({"minimax_model": "MiniMax-M3"})
        assert "minimax_api_key" in str(exc.value) and "minimax_cp_key" not in str(
            exc.value
        )

    def test_no_secret_lookup_names_a_field_the_doctype_lacks(self, fm, monkeypatch):
        from raven_ai_agent.providers import minimax

        fields = []
        real = minimax.resolve_secret

        def spy(settings, **kw):
            fields.append(kw["db_field"])
            return real(settings, **kw)

        monkeypatch.setattr(minimax, "resolve_secret", spy)
        with pytest.raises(ValueError):
            minimax.MiniMaxProvider({})
        assert fields and set(fields) == {"minimax_api_key"}
        # TASKS-475b ruling 2: a key stored only in a site's own
        # minimax_cp_key is no longer read
        with pytest.raises(ValueError):
            minimax.MiniMaxProvider({"minimax_cp_key": "sk-cp-TEST-6666"})
