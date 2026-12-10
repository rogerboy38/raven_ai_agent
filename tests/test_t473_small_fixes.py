"""TASKS-473 F.5: four small user-facing fixes.

(2) Frappe's own "Failed to decrypt key ..." message does not reach the
    poster: the entry its ``frappe.throw`` queued in
    ``frappe.local.message_log`` is taken out again; only the bilingual reply
    shows.
(3) "Raven Bot iot not found": "@iot" routes as "iot", and the reply bot
    was looked up as a Raven Bot named "iot", which does not exist; Frappe's
    get_doc threw (and queued that message) before the code fell back to
    iot_sensor_bot. The reply bot is now looked up by its Raven Bot name,
    and a missing bot leaves no message for the poster.
(5) Pipeline V2: one ref per request, shared by every row a provider failure
    writes; after the first failure (here the semantic stage) no later stage
    asks a provider again, and the poster sees that ref.
(8) Switched on, the whitelisted vector APIs answer in English and Spanish
    when embeddings have no provider (OpenAI not the default or fallback, or
    no key) instead of raising; unreadable settings give the E.4 answer.

DB-free (tests/conftest.py mocks frappe). MiniMax is the real provider class
with ``httpx.Client`` replaced by a stub. No test opens a socket.
"""

from unittest.mock import MagicMock

import httpx
import pytest


@pytest.fixture(autouse=True)
def _author_holds_the_agent_role(monkeypatch):
    """TASKS-475e ruling 1: the chat messages in this file come from an
    AI Agent User (doc.owner), so they pass the role check and are routed."""
    import frappe

    monkeypatch.setattr(
        frappe, "get_roles", lambda *a, **k: ["AI Agent User"], raising=False
    )


KEY = "sk-cp-SMALL-FIX-8888"
DECRYPT_TEXT = "Failed to decrypt key AI Agent Settings.minimax_api_key"


class SettingsDoc:
    def __init__(self, broken=(), **fields):
        self.fields = {
            "default_provider": "MiniMax",
            "fallback_provider": "",
            "max_tokens": 2000,
            **fields,
        }
        self.secrets = {"minimax_api_key": KEY}
        self.broken = set(broken)

    def get(self, fieldname, default=None):
        if fieldname in self.secrets:
            return "*" * 8
        return self.fields.get(fieldname, default)

    def get_password(self, fieldname, raise_exception=True):
        if fieldname in self.broken:
            # What Frappe's decrypt does: frappe.throw -> msgprint, then raise.
            import frappe

            frappe.local.message_log.append(
                {"message": DECRYPT_TEXT, "indicator": "red", "raise_exception": 1}
            )
            raise frappe.ValidationError(DECRYPT_TEXT)
        return self.secrets[fieldname]


@pytest.fixture()
def fm(monkeypatch):
    import frappe
    import requests

    state = {"enabled": 1, "v2": 0}

    def gsv(doctype, field, *a, **kw):
        return {
            "enabled": state["enabled"],
            "agent_pipeline_v2_enabled": state["v2"],
            "pipeline_ack_enabled": 0,
        }.get(field)

    monkeypatch.setattr(
        frappe, "logger", MagicMock(return_value=MagicMock()), raising=False
    )
    monkeypatch.setattr(frappe, "log_error", MagicMock(name="log_error"), raising=False)
    monkeypatch.setattr(
        frappe, "get_single", MagicMock(return_value=SettingsDoc()), raising=False
    )
    monkeypatch.setattr(frappe, "get_doc", MagicMock(name="get_doc"), raising=False)
    monkeypatch.setattr(frappe, "enqueue", MagicMock(name="enqueue"), raising=False)
    monkeypatch.setattr(frappe, "flags", MagicMock(), raising=False)
    monkeypatch.setattr(frappe, "conf", {}, raising=False)
    monkeypatch.setattr(frappe.db, "get_single_value", MagicMock(side_effect=gsv))
    monkeypatch.setattr(frappe.db, "commit", MagicMock())
    monkeypatch.setattr(frappe.db, "exists", MagicMock(return_value=True))
    monkeypatch.setattr(
        frappe.local, "message_log", [{"message": "earlier note"}], raising=False
    )

    def no_requests(*a, **kw):
        raise AssertionError("requests was called")

    for verb in ("get", "post", "put", "request"):
        monkeypatch.setattr(requests, verb, no_requests)
    frappe._t473_state = state
    return frappe


@pytest.fixture()
def minimax_stub(monkeypatch):
    from raven_ai_agent.providers import minimax

    sent = []
    state = {"status": 200}

    class Client:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, headers=None, json=None):
            sent.append({"url": url, "json": json})
            req = httpx.Request("POST", "http://provider.invalid/v1/chat/completions")
            if state["status"] != 200:
                return httpx.Response(state["status"], json={"error": "x"}, request=req)
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "stub answer"}}]},
                request=req,
            )

    monkeypatch.setattr(minimax.httpx, "Client", Client)
    return sent, state


def _send(text):
    from raven_ai_agent.api import agent as agent_mod

    doc = MagicMock()
    doc.name = "MSG-1"
    doc.text = f"<p>{text}</p>"
    doc.is_bot_message = 0
    doc.channel_id = "chan-1"
    doc.owner = "user-one"
    agent_mod.handle_raven_message_internal(doc, "after_insert")


def _replies(fm):
    out = [
        c.kwargs.get("text")
        for c in fm.get_doc.return_value.send_message.call_args_list
    ]
    for c in fm.get_doc.call_args_list:
        if (
            c.args
            and isinstance(c.args[0], dict)
            and c.args[0].get("doctype") == "Raven Message"
        ):
            out.append(c.args[0]["text"])
    return out


def _rows(fm, title_part):
    return [
        c.kwargs
        for c in fm.log_error.call_args_list
        if title_part in str(c.kwargs.get("title", ""))
    ]


# ------------------------------------------------------------------- (2) --
class TestDecryptMessageDoesNotReachThePoster:
    @pytest.mark.parametrize(
        "text", ["@ai write one sentence", "@iot ask what a DHT22 is"]
    )
    def test_only_the_bilingual_reply_shows(self, fm, minimax_stub, text):
        sent, _ = minimax_stub
        fm.get_single.return_value = SettingsDoc(broken={"minimax_api_key"})
        _send(text)
        assert fm.local.message_log == [{"message": "earlier note"}]
        replies = _replies(fm)
        assert len(replies) == 1
        assert "could not be read" in replies[0] and "No se pudo leer" in replies[0]
        assert DECRYPT_TEXT not in replies[0]
        assert len(_rows(fm, "AI Agent Settings could not be read")) == 1
        assert sent == []

    def test_load_settings_trims_only_what_the_read_added(self, fm):
        from raven_ai_agent.api import ai_settings

        fm.get_single.return_value = SettingsDoc(broken={"minimax_api_key"})
        with pytest.raises(ai_settings.AISettingsUnavailable) as err:
            ai_settings.load_settings()
        assert err.value.where == "minimax_api_key"
        assert fm.local.message_log == [{"message": "earlier note"}]

    def test_a_good_read_leaves_the_log_alone(self, fm):
        from raven_ai_agent.api import ai_settings

        fm.local.message_log.append({"message": "later note"})
        settings = ai_settings.load_settings()
        assert settings["minimax_api_key"] == KEY
        assert len(fm.local.message_log) == 2

    def test_no_message_log_is_no_error(self, fm, monkeypatch):
        from raven_ai_agent.api import ai_settings

        monkeypatch.setattr(fm.local, "message_log", None, raising=False)
        fm.get_single.return_value = SettingsDoc(broken={"minimax_api_key"})
        with pytest.raises(ai_settings.AISettingsUnavailable):
            ai_settings.load_settings()


# ------------------------------------------------------------------- (3) --
class _Bots:
    """frappe.get_doc with Frappe's behaviour for a missing Raven Bot."""

    def __init__(self, fm, existing=("iot_sensor_bot", "sales_order_bot")):
        self.fm = fm
        self.existing = set(existing)
        self.asked = []
        self.bots = {}

    def __call__(self, *args, **kwargs):
        if len(args) == 2 and args[0] == "Raven Bot":
            name = args[1]
            self.asked.append(name)
            if name not in self.existing:
                self.fm.local.message_log.append(
                    {"message": f"Raven Bot {name} not found", "indicator": "red"}
                )
                raise self.fm.DoesNotExistError(f"Raven Bot {name} not found")
            return self.bots.setdefault(name, MagicMock(name=f"bot:{name}"))
        return MagicMock(name="doc")

    def sent_by(self):
        return {
            name: [c.kwargs.get("text") for c in bot.send_message.call_args_list]
            for name, bot in self.bots.items()
            if bot.send_message.called
        }


class TestIotRepliesComeFromTheIotBot:
    def test_iot_reply_is_sent_by_iot_sensor_bot_and_no_bot_iot_is_asked(
        self, fm, minimax_stub
    ):
        bots = _Bots(fm)
        fm.get_doc = MagicMock(side_effect=bots)
        _send("@iot ask what a DHT22 measures")
        assert "iot" not in bots.asked
        assert bots.sent_by() == {"iot_sensor_bot": ["stub answer"]}
        assert fm.local.message_log == [{"message": "earlier note"}]

    def test_a_missing_named_bot_leaves_no_message_for_the_poster(self, fm):
        bots = _Bots(fm)
        fm.get_doc = MagicMock(side_effect=bots)
        from unittest.mock import patch

        with patch("raven_ai_agent.agents.executive_agent.ExecutiveAgent") as ex:
            ex.return_value.process_command.return_value = "stub answer"
            _send("@executive")
        assert bots.asked[:2] == ["executive", "iot_sensor_bot"]
        assert bots.sent_by() == {"iot_sensor_bot": ["stub answer"]}
        assert fm.local.message_log == [{"message": "earlier note"}]

    def test_no_bot_at_all_inserts_the_reply_as_iot_sensor_bot(self, fm, minimax_stub):
        bots = _Bots(fm, existing=())
        fm.get_doc = MagicMock(side_effect=bots)
        from unittest.mock import patch

        with patch("raven_ai_agent.api.agent.publish_message_created_event"):
            _send("@iot ask what a DHT22 measures")
        inserted = [
            c.args[0]
            for c in fm.get_doc.call_args_list
            if c.args
            and isinstance(c.args[0], dict)
            # TASKS-490 A7: the @iot call's audit row is a dict too
            and c.args[0].get("doctype") == "Raven Message"
        ]
        assert [d["bot"] for d in inserted] == ["iot_sensor_bot"]
        assert fm.local.message_log == [{"message": "earlier note"}]

    def test_v2_reply_bot_lookup_leaves_no_message_either(self, fm):
        bots = _Bots(fm, existing=("iot_sensor_bot",))
        fm.get_doc = MagicMock(side_effect=bots)
        from raven_ai_agent.api import pipeline_v2

        bot = pipeline_v2._get_reply_bot_doc()
        assert bot is bots.bots["iot_sensor_bot"]
        assert bots.asked == ["sales_order_bot", "iot_sensor_bot"]
        assert fm.local.message_log == [{"message": "earlier note"}]


# ------------------------------------------------------------------- (5) --
QUERY = "what is the weather of the plant today"


def _v2_ready(fm, **fields):
    fm.get_single.return_value = SettingsDoc(**fields)
    fm.get_roles = MagicMock(return_value=[])
    fm.get_all = MagicMock(return_value=[])
    fm.get_list = MagicMock(return_value=[])


def _refs(fm):
    rows = _rows(fm, "AI provider error")
    return rows, [r["message"].split("ref: ")[1].split("\n")[0] for r in rows]


def _semantic_asks(query, provider):
    """What the Coordinator does in the semantic stage: one chat call."""
    provider.chat(messages=[{"role": "user", "content": query}])
    return None


class TestV2OneRefPerFailure:
    def _route(self, semantic):
        from unittest.mock import patch

        from raven_ai_agent.api import dispatcher

        with (
            patch(
                "raven_ai_agent.api.multi_agent_router.handle_multi_agent_command",
                return_value=None,
            ),
            patch("raven_ai_agent.api.multi_agent_router.semantic_route", semantic),
        ):
            return dispatcher.route(QUERY, "user-one")

    def test_a_404_in_the_semantic_stage_stops_there_with_one_ref(
        self, fm, minimax_stub
    ):
        sent, state = minimax_stub
        state["status"] = 404
        _v2_ready(fm)
        res = self._route(_semantic_asks)
        rows, refs = _refs(fm)
        assert len(sent) == 1, "the provider was asked again after the first failure"
        assert len(rows) == 1 and "status: HTTP 404" in rows[0]["message"]
        assert res["success"] is False and res["stage"] == "semantic_pipeline"
        assert res["error_ref"] == refs[0] and f"`{refs[0]}`" in res["response"]
        assert "No se pudo" in res["response"] or "no pudo" in res["response"]

    def test_default_and_fallback_failing_share_the_ref_the_user_sees(
        self, fm, minimax_stub
    ):
        from unittest.mock import patch

        sent, state = minimax_stub
        state["status"] = 404
        _v2_ready(fm, fallback_provider="OpenAI")
        fm.get_single.return_value.secrets["openai_api_key"] = "sk-openai-FB-9999"
        err = RuntimeError("server")
        err.status_code = 500
        client = MagicMock()
        client.chat.completions.create.side_effect = err
        # OpenAI is the fallback, so the memory search builds its embeddings
        # client too: a stub as well, or the real SDK would try the network.
        embed = MagicMock(name="embeddings-client")
        embed.embeddings.create.side_effect = RuntimeError("stub: no embeddings")
        with (
            patch(
                "raven_ai_agent.providers.openai_provider.OpenAI", return_value=client
            ),
            patch("raven_ai_agent.utils.vector_store.OpenAI", return_value=embed),
        ):
            res = self._route(lambda q, p: None)
        rows, refs = _refs(fm)
        # TASKS-473b point 2: the failing embedding (memory search) writes its
        # own row, with the same ref; the chat rows are the provider ones.
        chat = [r for r in rows if "model: text-embedding-3-small" not in r["message"]]
        assert [r["title"] for r in chat] == [
            "AI provider error (minimax)",
            "AI provider error (openai)",
        ]
        assert len(rows) - len(chat) == 1
        assert len(set(refs)) == 1 and res["error_ref"] == refs[0]
        assert f"`{refs[0]}`" in res["response"]
        assert len(sent) == 1 and client.chat.completions.create.call_count == 1

    def test_the_job_shows_the_poster_that_ref(self, fm, minimax_stub):
        from unittest.mock import patch

        from raven_ai_agent.api import pipeline_v2

        sent, state = minimax_stub
        state["status"] = 404
        _v2_ready(fm)
        with (
            patch(
                "raven_ai_agent.api.multi_agent_router.handle_multi_agent_command",
                return_value=None,
            ),
            patch(
                "raven_ai_agent.api.multi_agent_router.semantic_route", _semantic_asks
            ),
        ):
            pipeline_v2.process_command("req-1", "MSG-1", "chan-1", QUERY, "user-one")
        rows, refs = _refs(fm)
        assert len(rows) == 1 and len(sent) == 1
        replies = _replies(fm)
        assert len(replies) == 1 and f"`{refs[0]}`" in replies[0]

    def test_after_a_failure_process_query_asks_no_provider(self, fm, minimax_stub):
        sent, _ = minimax_stub
        _v2_ready(fm)
        from raven_ai_agent.api.agent_v2 import RaymondLucyAgentV2

        agent = RaymondLucyAgentV2("user-one")
        # an earlier stage's call failed on the default and the fallback
        agent.provider_failures.append("HTTP 404")
        agent.provider_exhausted.append("HTTP 404")
        res = agent.process_query(QUERY)
        assert sent == [] and res["error_ref"] == agent.error_ref
        assert f"`{agent.error_ref}`" in res["response"]

    def test_a_good_answer_is_untouched(self, fm, minimax_stub):
        sent, _ = minimax_stub
        _v2_ready(fm)
        res = self._route(lambda q, p: None)
        assert res["success"] is True and "stub answer" in res["response"]
        assert len(sent) == 1 and not _rows(fm, "AI provider error")


# ------------------------------------------------------------------- (8) --
VECTOR_APIS = {
    "vector_search": lambda vs: vs.vector_search("user-one", "a query"),
    "store_with_embedding": lambda vs: vs.store_with_embedding("user-one", "a fact"),
    "backfill_embeddings": lambda vs: vs.backfill_embeddings("user-one"),
    "find_duplicate_memories": lambda vs: vs.find_duplicate_memories("user-one"),
}


@pytest.fixture()
def openai_clients(monkeypatch):
    from raven_ai_agent.utils import vector_store

    built = []

    def fake_openai(**kw):
        client = MagicMock(name="openai-client")
        client.embeddings.create.return_value = MagicMock(
            data=[MagicMock(embedding=[0.1, 0.2])]
        )
        built.append((kw, client))
        return client

    monkeypatch.setattr(vector_store, "OpenAI", fake_openai)
    return built


class TestVectorApisAnswerWhenNotConfigured:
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

    @pytest.mark.parametrize("api", sorted(VECTOR_APIS))
    @pytest.mark.parametrize(
        "fields",
        [
            {"default_provider": "MiniMax"},
            {"default_provider": "DeepSeek"},
            {"default_provider": "OpenAI", "_no_key": True},
        ],
    )
    def test_bilingual_answer_no_raise_no_client(self, fm, openai_clients, api, fields):
        fields = dict(fields)
        no_key = fields.pop("_no_key", False)
        doc = SettingsDoc(**fields)
        if no_key:
            doc.secrets = {}
        fm.get_single.return_value = doc
        from raven_ai_agent.utils import vector_store as vs

        out = VECTOR_APIS[api](vs)
        assert out == {
            "success": False,
            "error": "VECTOR_PROVIDER_NOT_CONFIGURED",
            "response": vs.VECTOR_NOT_CONFIGURED_REPLY,
        }
        assert " / " in out["response"] and "búsqueda vectorial" in out["response"]
        assert openai_clients == [] and not fm.log_error.called

    @pytest.mark.parametrize("api", sorted(VECTOR_APIS))
    def test_unreadable_settings_answer_with_one_row(self, fm, openai_clients, api):
        fm.get_single.return_value = SettingsDoc(broken={"minimax_api_key"})
        from raven_ai_agent.utils import vector_store as vs

        out = VECTOR_APIS[api](vs)
        assert out["success"] is False and out["error"] == "AI_SETTINGS_UNREADABLE"
        assert len(_rows(fm, "AI Agent Settings could not be read")) == 1
        assert fm.local.message_log == [{"message": "earlier note"}]
        assert openai_clients == []

    def test_openai_as_set_still_searches(self, fm, openai_clients):
        doc = SettingsDoc(default_provider="OpenAI")
        doc.secrets["openai_api_key"] = "sk-openai-VEC-1212"
        fm.get_single.return_value = doc
        from raven_ai_agent.utils import vector_store as vs

        assert vs.vector_search("user-one", "a query") == []
        assert len(openai_clients) == 1
        assert openai_clients[0][1].embeddings.create.call_count == 1

    def test_the_store_still_raises_a_value_error_for_other_callers(self, fm):
        from raven_ai_agent.utils import vector_store as vs

        with pytest.raises(ValueError):
            vs.VectorStore()


class TestV2SecondariesCarryTheRef:
    def test_the_fallback_secondary_is_logged_with_the_request_ref(self, fm):
        from unittest.mock import patch

        from raven_ai_agent.api.agent_v2 import RaymondLucyAgentV2
        from raven_ai_agent.api.llm_call import LoggedProvider

        with patch("raven_ai_agent.api.agent_v2.get_provider") as gp:
            a = RaymondLucyAgentV2.__new__(RaymondLucyAgentV2)
            a.settings = {
                "default_provider": "minimax",
                "fallback_provider": "deepseek",
            }
            a.provider = MagicMock()
            a.provider.name = "minimax"
            a.error_ref = "ref-one"
            a.provider_failures = []
            out = a._collect_secondary_providers()
        assert list(out) == ["deepseek"] and isinstance(out["deepseek"], LoggedProvider)
        assert out["deepseek"].ref == "ref-one"
        assert out["deepseek"].failures is a.provider_failures
        assert out["deepseek"]._inner is gp.return_value
