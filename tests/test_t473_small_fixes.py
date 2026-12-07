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

DB-free (tests/conftest.py mocks frappe). MiniMax is the real provider class
with ``httpx.Client`` replaced by a stub. No test opens a socket.
"""

from unittest.mock import MagicMock

import httpx
import pytest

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
    agent_mod.handle_raven_message(doc, "after_insert")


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
            if c.args and isinstance(c.args[0], dict)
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
