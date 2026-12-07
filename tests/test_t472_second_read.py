"""TASKS-472, second read: the findings fixed after the first build.

Stubs only. Nothing here opens a socket: the GitHub token is a fake string,
`requests` is a tripwire and every provider client is a recording stub.
"""

import inspect
import sys
import types
from unittest.mock import MagicMock

import pytest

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
    monkeypatch.setattr(frappe, "logger", MagicMock(return_value=MagicMock()), raising=False)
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
        monkeypatch.setattr(frappe, "conf", {"bug_reporter_github_token": FAKE_PAT}, raising=False)
        assert _both() == (FAKE_PAT, FAKE_PAT)

    def test_decrypted_field_is_the_last_source_and_never_raises(self, clean_token_env, monkeypatch):
        _, pw, calls = clean_token_env
        monkeypatch.setattr(
            pw,
            "get_decrypted_password",
            lambda d, n, f, raise_exception=True: calls.append((d, n, f, raise_exception)) or FAKE_PAT,
        )
        assert _both() == (FAKE_PAT, FAKE_PAT)
        assert calls == [("AI Agent Settings", "AI Agent Settings", "bug_reporter_github_token", False)] * 2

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

    def test_env_and_site_config_do_not_reach_a_provider(self, clean_token_env, monkeypatch):
        frappe, pw, calls = clean_token_env
        for name in ("GITHUB_TOKEN", "OPENAI_API_KEY", "RAVEN_OPENAI_API_KEY", "MINIMAX_API_KEY"):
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
        assert resolve_secret({"openai_api_key": "sk-set"}, db_field="openai_api_key") == "sk-set"
        assert calls == []  # no quiet database read either

    def test_no_provider_module_imports_the_bug_reporter_token(self):
        import pathlib

        import raven_ai_agent.providers as providers

        for path in pathlib.Path(providers.__file__).parent.glob("*.py"):
            text = path.read_text()
            assert "bug_reporter" not in text and "resolve_github_token" not in text, path.name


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
    reading = MagicMock(device_name="dev-7", temperature="41.5", humidity="90", battery_level="10")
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
    agent_mod.handle_raven_message(doc, "after_insert")


def _bot_replies(fm):
    return fm.get_doc.return_value.send_message.call_args_list


class TestSensorAlertReachesNoAgent:
    def test_the_real_alert_text_reaches_no_provider_and_gets_no_reply(self, fm, minimax_stub):
        sent, _ = minimax_stub
        text = _alert_text_from_the_sensor_code(fm)
        assert text.startswith("IoT ALERT from dev-7:\n  ")
        bot = MagicMock(name="bot")
        fm.get_doc = MagicMock(return_value=bot)
        fm.get_single = MagicMock(side_effect=AssertionError("settings read for an alert"))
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
            side_effect=lambda dt, f, *a, **k: {"enabled": 1, "agent_pipeline_v2_enabled": 1}.get(f)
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
            "iot alert from dev-7:\n  HIGH TEMP: 41.0C on dev-7",  # not the exact case
            "@iot IoT ALERT from dev-7:\n  HIGH TEMP: 41.0C on dev-7",  # addressed to @iot
            "IoT ALERT from dev-7: what does it mean?",  # no alert line
            "Please explain this IoT ALERT from dev-7:\n  HIGH TEMP",  # not at the start
        ],
    )
    def test_only_the_exact_alert_sentence_is_excluded(self, fm, minimax_stub, text):
        sent, _ = minimax_stub
        _send(text)
        assert len(sent) == 1, text

    def test_the_exclusion_sits_in_the_gate_not_in_the_routing(self):
        from raven_ai_agent.api import agent as agent_mod

        assert agent_mod._agent_addressed("IoT ALERT from dev-7:\n  HIGH TEMP: 41.0C on dev-7") is False
        assert agent_mod._agent_addressed("IoT ALERT from dev-7: is it hot?") is True
        assert agent_mod._agent_addressed("@iot status") is True
