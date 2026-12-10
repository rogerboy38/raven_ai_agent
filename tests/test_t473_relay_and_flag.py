"""TASKS-473 F.3: the guest relay obeys the switch; the environment flag is gone.

``api/openai_webhook.handler`` (guest, HMAC-checked) relays a prompt to the
provider. With AI Agent Settings.enabled 0, or a switch that cannot be read,
it is refused with a plain status (HTTP 503 and ``{"status": "refused"}``)
before anything is read from the request: no signature check, no key read,
nothing relayed. Its hard-coded base URL stays as it was.

The "on" tests reach the post only through a ``parse_json`` shim that reads
bytes; since the ruling of 7 Dec a real request (bytes, which Frappe's
``parse_json`` does not parse) is refused with 400 and relays nothing.

``RAVEN_INTELLIGENCE_LAYER`` is read nowhere: the intelligence layer is on
only when AI Agent Settings.intelligence_layer_enabled is set.

DB-free; ``requests.post`` is a stub. No test opens a socket.
"""

import hashlib
import hmac

import t490_std_webhook as std
import json
import os
import re
from unittest.mock import MagicMock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "raven_ai_agent")
SECRET = "relay-test-secret"


@pytest.fixture()
def fm(monkeypatch):
    import frappe

    state = {"enabled": 1, "raise": False}

    def gsv(doctype, field, *a, **kw):
        if field == "enabled" and state["raise"]:
            raise RuntimeError("db gone")
        return {"enabled": state["enabled"]}.get(field)

    payload = json.dumps({"prompt": "hello"}).encode()
    # TASKS-490 A4: the relay is signed the Standard Webhooks way now.
    headers = std.header_mock(payload)
    request = MagicMock(name="request")
    request.get_data.return_value = payload
    key_doc = MagicMock(name="third_party_api")
    key_doc.get_password.return_value = "sk-relay-TEST-7777"

    monkeypatch.setattr(
        frappe, "logger", MagicMock(return_value=MagicMock()), raising=False
    )
    monkeypatch.setattr(frappe, "log_error", MagicMock(name="log_error"), raising=False)
    monkeypatch.setattr(frappe.db, "get_single_value", MagicMock(side_effect=gsv))
    monkeypatch.setattr(frappe.local, "response", {}, raising=False)
    monkeypatch.setattr(frappe, "request", request, raising=False)
    monkeypatch.setattr(
        frappe,
        "get_conf",
        MagicMock(return_value=MagicMock(webhook_secret=std.WHSEC)),
        raising=False,
    )
    monkeypatch.setattr(frappe, "get_request_header", headers, raising=False)
    monkeypatch.setattr(frappe, "cache", std.FakeCache(), raising=False)
    # A parse_json that reads BYTES. Frappe 16.17.5's parses only str, so on a
    # real request the relay refuses the body with 400 before any of the
    # paths below (ruling of 7 Dec, test_t473b_relay_refusal.py). This shim
    # is the only way to reach them: they are unreachable on a real request.
    monkeypatch.setattr(frappe, "parse_json", json.loads, raising=False)
    monkeypatch.setattr(
        frappe, "get_doc", MagicMock(return_value=key_doc), raising=False
    )
    frappe._t473_state = state
    return frappe


@pytest.fixture()
def relay(monkeypatch):
    from raven_ai_agent.api import openai_webhook

    post = MagicMock(name="requests.post")
    post.return_value.json.return_value = {
        "choices": [{"message": {"content": "relayed"}}]
    }
    monkeypatch.setattr(openai_webhook.requests, "post", post)
    return openai_webhook, post


def _source_url():
    with open(os.path.join(PKG, "api", "openai_webhook.py")) as f:
        m = re.search(r'requests\.post\(\s*"([^"]+)"', f.read())
    return m.group(1)


class TestRelayObeysTheSwitch:
    @pytest.mark.parametrize("value", [0, "0", None, ""])
    def test_off_is_refused_and_nothing_is_relayed(self, fm, relay, value):
        mod, post = relay
        fm._t473_state["enabled"] = value
        out = mod.handler()
        assert out == {"status": "refused", "reason": "AI agent switched off"}
        assert fm.local.response["http_status_code"] == 503
        assert not post.called
        assert not fm.request.get_data.called, "the request was read while off"
        assert not fm.get_request_header.called and not fm.get_conf.called
        assert not fm.get_doc.called, "the relay key was read while off"
        assert not fm.log_error.called

    def test_unreadable_switch_is_refused_with_no_row(self, fm, relay):
        # TASKS-490 A9 (VM3 479 m1): a guest call writes no settings row
        # (before: one row per call, through job_may_run).
        mod, post = relay
        fm._t473_state["raise"] = True
        out = mod.handler()
        assert out == {"status": "refused", "reason": "AI agent switched off"}
        assert fm.local.response["http_status_code"] == 503
        assert not post.called and not fm.request.get_data.called
        assert not fm.log_error.called

    def test_on_relays_once_to_the_unchanged_base_url(self, fm, relay):
        mod, post = relay
        out = mod.handler()
        assert out == {"choices": [{"message": {"content": "relayed"}}]}
        assert post.call_count == 1
        url = post.call_args.args[0]
        assert url == _source_url() and url.startswith("https://")
        assert post.call_args.kwargs["json"]["messages"] == [
            {"role": "user", "content": "hello"}
        ]
        assert "http_status_code" not in fm.local.response

    def test_the_base_url_line_is_unchanged_since_163d84e6(self):
        # The hard-coded base URLs stay (F.3): the relay's URL is still a
        # literal in requests.post, and the providers keep their BASE_URL.
        assert _source_url().endswith("/v1/chat/completions")
        from raven_ai_agent.providers.deepseek import DeepSeekProvider
        from raven_ai_agent.providers.minimax import MiniMaxProvider

        assert MiniMaxProvider.BASE_URL.startswith("https://")
        assert DeepSeekProvider.BASE_URL.startswith("https://")


class TestEnvironmentFlagIsGone:
    def test_no_module_reads_the_flag(self):
        hits = []
        for base, _dirs, files in os.walk(PKG):
            if os.sep + "tests" in base:
                continue
            for name in files:
                if name.endswith(".py"):
                    path = os.path.join(base, name)
                    with open(path) as f:
                        if "RAVEN_INTELLIGENCE_LAYER" in f.read():
                            hits.append(os.path.relpath(path, ROOT))
        assert hits == []

    @pytest.mark.parametrize("setting, on", [(0, False), (None, False), (1, True)])
    def test_v2_layer_follows_the_setting_only(self, monkeypatch, setting, on):
        monkeypatch.setenv("RAVEN_INTELLIGENCE_LAYER", "1")
        from raven_ai_agent.api.agent_v2 import RaymondLucyAgentV2

        agent = RaymondLucyAgentV2.__new__(RaymondLucyAgentV2)
        agent.settings = {"intelligence_layer_enabled": setting}
        assert agent._intelligence_enabled() is on

    @pytest.mark.parametrize("setting, on", [(0, False), (1, True)])
    def test_supervisor_follows_the_setting_only(self, fm, monkeypatch, setting, on):
        monkeypatch.setenv("RAVEN_INTELLIGENCE_LAYER", "1")
        fm.db.get_single_value = MagicMock(return_value=setting)
        from raven_ai_agent.api import agent_supervisor

        if not agent_supervisor._PATTERNS_AVAILABLE:
            pytest.skip("patterns not importable")
        assert agent_supervisor.is_enabled() is on
