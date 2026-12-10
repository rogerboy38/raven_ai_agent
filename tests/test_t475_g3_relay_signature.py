"""TASKS-475 G.3: the relay refuses unsigned requests and a site without a secret.

VM3 (A3): with the agent on, a guest request to ``api/openai_webhook.handler``
with no ``X-Signature``, or on a site with no ``webhook_secret``, raised
(``hmac.compare_digest(None, ...)`` / ``None.encode()``): a 500 and an Error
Log row each time, whose traceback carried the request.

The rule, in the order the handler checks:

1. ``enabled`` 0 (or unreadable): 503 ``{"status": "refused", "reason":
   "AI agent switched off"}`` before anything is read (unchanged);
2. no ``webhook_secret`` set on the site: 503 ``{"status": "refused",
   "reason": "relay not configured"}``, the body and the signature not read;
3. a missing or wrong signature (TASKS-490 A4: Standard Webhooks headers,
   no longer ``X-Signature``): 401 ``{"status": "refused",
   "reason": "invalid signature"}``;
4. a body it cannot read: 400 "bad request" (unchanged);
5. then the key and the provider.

Steps 2 and 3 write no Error Log row, show no message, read no key and call
no provider; the handler returns, it never raises.

DB-free (tests/conftest.py mocks frappe). ``requests.post`` is a stub. No
test opens a socket.
"""

import ast
import hashlib
import hmac

import t490_std_webhook as std
import inspect
import json
import types
from unittest.mock import MagicMock

import pytest

SECRET = "relay-signature-secret-2207"
KEY = "sk-relay-SIGNATURE-1990"
PROMPT = "the signed relay prompt 8128"
OFF = {"status": "refused", "reason": "AI agent switched off"}
NOT_CONFIGURED = {"status": "refused", "reason": "relay not configured"}
UNSIGNED = {"status": "refused", "reason": "invalid signature"}
BAD_REQUEST = {"status": "refused", "reason": "bad request"}


def _sign(payload, key=std.KEY):
    """TASKS-490 A4: the ``webhook-signature`` value (Standard Webhooks)."""
    return std.sign(payload, key=key)["webhook-signature"]


class Conf(dict):
    """``frappe.get_conf()``: a dict whose missing keys read None as attributes."""

    def __getattr__(self, name):
        return self.get(name)


@pytest.fixture()
def fm(monkeypatch):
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
    monkeypatch.setattr(
        frappe, "throw", MagicMock(side_effect=Exception), raising=False
    )
    monkeypatch.setattr(frappe, "msgprint", MagicMock(name="msgprint"), raising=False)
    monkeypatch.setattr(frappe.db, "get_single_value", MagicMock(side_effect=gsv))
    monkeypatch.setattr(frappe.local, "response", {}, raising=False)
    monkeypatch.setattr(frappe.local, "message_log", [], raising=False)
    monkeypatch.setattr(frappe, "request", request, raising=False)
    monkeypatch.setattr(
        frappe,
        "get_conf",
        MagicMock(return_value=Conf(webhook_secret=std.WHSEC)),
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
    # a parse_json that reads bytes, so a signed request can reach the provider
    monkeypatch.setattr(frappe, "parse_json", json.loads, raising=False)
    frappe._t475_state = state
    return frappe


@pytest.fixture()
def relay(monkeypatch):
    from raven_ai_agent.api import openai_webhook

    post = MagicMock(name="requests.post")
    post.return_value.status_code = 200
    post.return_value.json.return_value = {"choices": []}
    monkeypatch.setattr(openai_webhook.requests, "post", post)
    return openai_webhook, post


def _nothing_else(fm, post):
    assert not post.called, "the provider was called"
    assert not fm.get_doc.called, "the relay key was read"
    assert not fm.log_error.called, fm.log_error.call_args_list
    assert not fm.throw.called and not fm.msgprint.called
    assert fm.local.message_log == []


# ------------------------------------------------------------ 401 ----------
class TestUnsignedIs401:
    @pytest.mark.parametrize(
        "header",
        [None, "", "v1," + "0" * 44, "v1,not-base64", "v1," + "é" * 44, 12345],
        ids=["missing", "empty", "zeros", "not-base64", "non-ascii", "not-a-string"],
    )
    def test_a_missing_or_wrong_signature(self, fm, relay, header):
        mod, post = relay
        fm.get_request_header.headers["webhook-signature"] = header
        out = mod.handler()
        assert out == UNSIGNED
        assert fm.local.response["http_status_code"] == 401
        _nothing_else(fm, post)

    def test_the_signature_of_another_body(self, fm, relay):
        mod, post = relay
        fm.get_request_header.headers["webhook-signature"] = _sign(
            b'{"prompt": "other"}'
        )
        assert mod.handler() == UNSIGNED
        _nothing_else(fm, post)

    def test_a_signature_made_with_another_secret(self, fm, relay):
        mod, post = relay
        payload = fm.request.get_data.return_value
        fm.get_request_header.headers["webhook-signature"] = _sign(
            payload, b"another-key"
        )
        assert mod.handler() == UNSIGNED
        _nothing_else(fm, post)

    # TASKS-490 A4: padding is no longer "another form" (the header is a
    # space-separated list); another version or no version is.
    @pytest.mark.parametrize("form", ["upper", "v2", "unversioned"])
    def test_the_right_signature_in_another_form_is_refused(self, fm, relay, form):
        mod, post = relay
        sig = _sign(fm.request.get_data.return_value)
        fm.get_request_header.headers["webhook-signature"] = {
            "upper": "v1," + sig[3:].upper(),
            "v2": "v2," + sig[3:],
            "unversioned": sig[3:],
        }[form]
        assert mod.handler() == UNSIGNED
        _nothing_else(fm, post)

    def test_a_body_that_is_not_bytes(self, fm, relay):
        mod, post = relay
        fm.request.get_data.return_value = None
        assert mod.handler() == UNSIGNED
        _nothing_else(fm, post)

    def test_unsigned_and_unreadable_is_401_not_400(self, fm, relay):
        mod, post = relay
        fm.request.get_data.return_value = b"not json"
        fm.get_request_header.headers = {}
        assert mod.handler() == UNSIGNED
        _nothing_else(fm, post)


# ------------------------------------------------------------ 503 ----------
class TestNoSecretIs503:
    @pytest.mark.parametrize(
        "conf",
        [
            Conf(),
            Conf(webhook_secret=None),
            Conf(webhook_secret=""),
            Conf(webhook_secret="   "),
            Conf(webhook_secret=12345),
        ],
        ids=["absent", "none", "empty", "blank", "not-a-string"],
    )
    def test_every_request_is_refused(self, fm, relay, conf):
        mod, post = relay
        fm.get_conf.return_value = conf
        out = mod.handler()
        assert out == NOT_CONFIGURED
        assert fm.local.response["http_status_code"] == 503
        assert not fm.request.get_data.called and not fm.get_request_header.called
        _nothing_else(fm, post)

    def test_a_config_that_cannot_be_read(self, fm, relay):
        mod, post = relay
        fm.get_conf.side_effect = RuntimeError("no site config")
        assert mod.handler() == NOT_CONFIGURED
        assert fm.local.response["http_status_code"] == 503
        _nothing_else(fm, post)

    def test_no_secret_comes_before_the_signature(self, fm, relay):
        mod, post = relay
        fm.get_conf.return_value = Conf()
        fm.get_request_header.headers = {}
        assert mod.handler() == NOT_CONFIGURED


# ------------------------------------------------ the rulings that stay -----
class TestTheOrder:
    @pytest.mark.parametrize("value", [0, "0"])
    def test_switched_off_is_503_before_the_secret(self, fm, relay, value):
        mod, post = relay
        fm._t475_state["enabled"] = value
        fm.get_conf.return_value = Conf()
        fm.get_request_header.headers = {}
        assert mod.handler() == OFF
        assert fm.local.response["http_status_code"] == 503
        assert not fm.get_conf.called and not fm.request.get_data.called
        _nothing_else(fm, post)

    def test_signed_but_unreadable_is_still_400(self, fm, relay):
        mod, post = relay
        body = b"[1, 2]"
        fm.request.get_data.return_value = body
        fm.get_request_header.headers["webhook-signature"] = _sign(body)
        assert mod.handler() == BAD_REQUEST
        assert fm.local.response["http_status_code"] == 400
        _nothing_else(fm, post)

    def test_signed_and_readable_is_relayed(self, fm, relay):
        mod, post = relay
        assert mod.handler() == {"choices": []}
        assert post.call_count == 1
        assert post.call_args.kwargs["json"]["messages"] == [
            {"role": "user", "content": PROMPT}
        ]
        assert not fm.log_error.called and "http_status_code" not in fm.local.response


# ------------------------------------------- constant-time compare (F3) -----
class TestTheSignatureIsComparedInConstantTime:
    """TASKS-475 second read F3: ``==`` in place of ``hmac.compare_digest``
    kept every relay test green. The decision must be compare_digest's."""

    @pytest.fixture()
    def spy(self, relay, monkeypatch):
        mod, _post = relay
        calls = []
        verdict = {"force": None}
        real = hmac.compare_digest

        def compare_digest(a, b):
            calls.append((a, b))
            if verdict["force"] is not None:
                return verdict["force"]
            return real(a, b)

        monkeypatch.setattr(mod.hmac, "compare_digest", compare_digest)
        return types.SimpleNamespace(calls=calls, verdict=verdict)

    def test_a_signed_request_is_checked_by_compare_digest(self, fm, relay, spy):
        mod, post = relay
        payload = fm.request.get_data.return_value
        assert mod.handler() == {"choices": []}
        assert spy.calls == [(_sign(payload)[3:].encode(), _sign(payload)[3:].encode())]
        assert post.call_count == 1

    def test_compare_digest_false_refuses_the_right_signature(self, fm, relay, spy):
        mod, post = relay
        spy.verdict["force"] = False
        assert mod.handler() == UNSIGNED
        assert fm.local.response["http_status_code"] == 401
        assert len(spy.calls) == 1
        _nothing_else(fm, post)

    def test_compare_digest_true_is_the_only_test_of_the_value(self, fm, relay, spy):
        """A wrong signature of the right form passes when compare_digest says
        so: no ``==`` (or other check of the value) sits beside it."""
        mod, post = relay
        spy.verdict["force"] = True
        fm.get_request_header.headers["webhook-signature"] = "v1," + "0" * 44
        assert mod.handler() == {"choices": []}
        assert len(spy.calls) == 1 and post.call_count == 1

    def test_no_equality_test_of_the_signature_in_the_source(self, relay):
        mod, _post = relay
        tree = ast.parse(inspect.getsource(mod._standard_signature_ok))
        called = {
            getattr(n.func, "attr", getattr(n.func, "id", ""))
            for n in ast.walk(tree)
            if isinstance(n, ast.Call)
        }
        assert "compare_digest" in called
        for node in ast.walk(tree):
            if isinstance(node, ast.Compare):
                assert not any(
                    isinstance(op, (ast.Eq, ast.NotEq)) for op in node.ops
                ), ast.unparse(node)
