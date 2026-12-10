"""TASKS-473b, added ruling of 7 Dec: the relay refuses a body it cannot read.

``api/openai_webhook.handler`` passes ``frappe.request.get_data()`` (BYTES on
a real werkzeug request) to ``frappe.parse_json``, which parses only ``str``
(Frappe 16.17.5). Before this rule the bytes came back unparsed,
``data.get("prompt")`` raised AttributeError inside the provider ``try`` and
the relay wrote a false "AI provider error (openai relay)" row and answered
502.

The rule: a body the relay cannot read as a JSON object with a prompt (bytes
not parsed, invalid JSON, not an object, no prompt) answers HTTP 400
``{"status": "refused", "reason": "bad request"}``: no key read, no provider
call, no Error Log row at all. The bytes are NOT decoded, so a real request
is refused here and never reaches the provider.

The provider row stays for real provider failures only. Those paths need a
body ``parse_json`` can read, so their tests below (and in
``test_t473b_relay_row.py`` / ``test_t473_relay_and_flag.py``) replace
``parse_json`` with a shim that reads bytes. On a real request those paths
are unreachable now.

The switch (503) still comes first and a bad signature is refused (401 since
TASKS-475 G.3).
DB-free; ``requests.post`` is a stub. No test opens a socket.
"""

import hashlib
import hmac

import t490_std_webhook as std
import json
from unittest.mock import MagicMock

import pytest
import requests

SECRET = "relay-refusal-secret-3141"
KEY = "sk-relay-REFUSAL-2718"
PROMPT = "the relay refusal prompt 1618"
TITLE = "AI provider error (openai relay)"
BAD_REQUEST = {"status": "refused", "reason": "bad request"}


def frappe_16_parse_json(val):
    """Frappe 16.17.5's ``frappe.parse_json`` (frappe/__init__.py), verbatim
    in behaviour: only a ``str`` is parsed; a dict becomes a ``_dict``;
    anything else (bytes included) comes back as it was. The suite's frappe
    is a fake without ``parse_json``, so the fixture installs this one."""
    if isinstance(val, str):
        val = json.loads(val)
    if isinstance(val, dict):
        val = dict(val)
    return val


def _sign(payload):
    # TASKS-490 A4: the relay is signed the Standard Webhooks way now.
    return std.sign(payload)


@pytest.fixture()
def fm(monkeypatch):
    """Frappe as the relay sees it; ``parse_json`` behaves as Frappe 16.17.5's."""
    import frappe

    state = {"enabled": 1}
    payload = json.dumps({"prompt": PROMPT}).encode()
    request = MagicMock(name="request")
    request.get_data.return_value = payload
    key_doc = MagicMock(name="third_party_api")
    key_doc.get_password.return_value = KEY

    def gsv(doctype, field, *a, **kw):
        return {"enabled": state["enabled"]}.get(field)

    monkeypatch.setattr(
        frappe, "logger", MagicMock(return_value=MagicMock()), raising=False
    )
    monkeypatch.setattr(frappe, "log_error", MagicMock(name="log_error"), raising=False)
    monkeypatch.setattr(frappe.db, "get_single_value", MagicMock(side_effect=gsv))
    monkeypatch.setattr(frappe.local, "response", {}, raising=False)
    monkeypatch.setattr(frappe.local, "message_log", [], raising=False)
    monkeypatch.setattr(frappe, "request", request, raising=False)
    monkeypatch.setattr(
        frappe,
        "get_conf",
        MagicMock(return_value=MagicMock(webhook_secret=std.WHSEC)),
        raising=False,
    )
    monkeypatch.setattr(
        frappe,
        "get_request_header",
        std.header_mock(payload),
        raising=False,
    )
    monkeypatch.setattr(frappe, "cache", std.FakeCache(), raising=False)
    monkeypatch.setattr(
        frappe, "get_doc", MagicMock(return_value=key_doc), raising=False
    )
    monkeypatch.setattr(frappe, "parse_json", frappe_16_parse_json, raising=False)
    frappe._t473b_state = state
    return frappe


def _body(fm, payload):
    """Send ``payload`` (bytes) as the request body, correctly signed."""
    fm.request.get_data.return_value = payload
    fm.get_request_header.headers = _sign(payload)


@pytest.fixture()
def reads_bytes(fm, monkeypatch):
    """A parse_json that reads bytes (Frappe's does not): reaches past the body check."""
    monkeypatch.setattr(fm, "parse_json", json.loads, raising=False)
    return fm


@pytest.fixture()
def relay(monkeypatch):
    from raven_ai_agent.api import openai_webhook

    post = MagicMock(name="requests.post")
    post.return_value.status_code = 200
    post.return_value.json.return_value = {"choices": []}
    monkeypatch.setattr(openai_webhook.requests, "post", post)
    return openai_webhook, post


def _assert_refused(fm, post, out):
    assert out == BAD_REQUEST
    assert fm.local.response["http_status_code"] == 400
    assert not post.called, "the provider was called"
    assert not fm.get_doc.called, "the relay key was read"
    assert not fm.log_error.called, fm.log_error.call_args_list


class TestARealRequestIsRefused:
    def test_frappe_parse_json_leaves_bytes_unparsed(self, fm):
        # The premise of the ruling (Frappe 16.17.5): bytes are not parsed.
        raw = json.dumps({"prompt": PROMPT}).encode()
        assert fm.parse_json(raw) is raw
        assert fm.parse_json(raw.decode()) == {"prompt": PROMPT}

    def test_bytes_of_a_valid_json_prompt_are_a_bad_request(self, fm, relay):
        mod, post = relay
        out = mod.handler()
        _assert_refused(fm, post, out)
        assert fm.request.get_data.called, "the body was not read"

    @pytest.mark.parametrize(
        "payload",
        [b"{not json", b'["a", "b"]', b"{}", b'{"prompt": null}', b""],
        ids=["invalid", "list", "no-prompt", "null-prompt", "empty"],
    )
    def test_any_bytes_body_is_a_bad_request(self, fm, relay, payload):
        mod, post = relay
        _body(fm, payload)
        _assert_refused(fm, post, mod.handler())


class TestABodyThatParsesButIsNoPromptObject:
    @pytest.mark.parametrize(
        "payload",
        [
            b"{not json",
            b'["a", "b"]',
            b'"a string"',
            b"42",
            b"null",
            b"{}",
            b'{"text": "no prompt key"}',
            b'{"prompt": null}',
            b'{"prompt": ""}',
        ],
        ids=[
            "invalid",
            "list",
            "string",
            "number",
            "null",
            "empty-object",
            "missing-prompt",
            "null-prompt",
            "empty-prompt",
        ],
    )
    def test_is_a_bad_request(self, reads_bytes, relay, payload):
        mod, post = relay
        _body(reads_bytes, payload)
        _assert_refused(reads_bytes, post, mod.handler())

    def test_parse_json_raising_anything_is_a_bad_request(self, fm, relay, monkeypatch):
        mod, post = relay
        monkeypatch.setattr(
            fm, "parse_json", MagicMock(side_effect=ValueError("bad")), raising=False
        )
        _assert_refused(fm, post, mod.handler())


class TestOrderAndOtherPathsUnchanged:
    @pytest.mark.parametrize("value", [0, "0"])
    def test_switched_off_is_still_503_first(self, fm, relay, value):
        mod, post = relay
        fm._t473b_state["enabled"] = value
        out = mod.handler()
        assert out == {"status": "refused", "reason": "AI agent switched off"}
        assert fm.local.response["http_status_code"] == 503
        assert not fm.request.get_data.called
        assert not post.called and not fm.log_error.called

    def test_a_bad_signature_is_still_refused_by_the_check(self, fm, relay):
        # TASKS-475 G.3: refused with 401 and a plain status (it used to
        # raise through frappe.throw); still no row and no provider call.
        mod, post = relay
        fm.get_request_header.headers["webhook-signature"] = "v1," + "0" * 44
        out = mod.handler()
        assert out == {"status": "refused", "reason": "invalid signature"}
        assert fm.local.response["http_status_code"] == 401
        assert not post.called and not fm.log_error.called

    def test_a_readable_prompt_object_is_relayed(self, reads_bytes, relay):
        mod, post = relay
        out = mod.handler()
        assert out == {"choices": []}
        assert post.call_count == 1
        assert post.call_args.kwargs["json"]["messages"] == [
            {"role": "user", "content": PROMPT}
        ]
        assert not reads_bytes.log_error.called


class TestRealProviderFailuresKeepTheirRow:
    """Reachable only through a parse_json that reads bytes (not on a real request)."""

    def _one_row(self, fm, status):
        rows = [c.kwargs for c in fm.log_error.call_args_list]
        assert len(rows) == 1, rows
        assert rows[0]["title"] == TITLE
        assert f"status: {status}\n" in rows[0]["message"]
        return rows[0]["message"].split("ref: ")[1].split("\n")[0]

    def test_a_401_json_answer_is_one_row_and_the_body(self, reads_bytes, relay):
        mod, post = relay
        body = {"error": {"message": "provider says no", "code": 401}}
        post.return_value.status_code = 401
        post.return_value.json.return_value = body
        assert mod.handler() == body
        self._one_row(reads_bytes, "HTTP 401")
        assert post.call_count == 1

    def test_a_connection_error_is_one_row_and_502(self, reads_bytes, relay):
        mod, post = relay
        post.side_effect = requests.ConnectionError("to provider.invalid")
        out = mod.handler()
        ref = self._one_row(reads_bytes, "error")
        assert out == {"status": "failed", "reason": "AI provider error", "ref": ref}
        assert reads_bytes.local.response["http_status_code"] == 502
