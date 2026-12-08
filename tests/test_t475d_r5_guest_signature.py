"""TASKS-475d ruling 5: the two unsigned guest handlers refuse unless signed.

``api/raven_webhook_handler.py``: ``handle_webhook`` and
``handle_sales_order_webhook`` stay ``allow_guest=True``. Their first
statement asks ``_unsigned_refusal()``, which reuses the OpenAI relay's own
code (``api/openai_webhook.py``: ``_webhook_secret``, ``_signature_ok``,
``_refuse``), in this order:

1. no ``webhook_secret`` in the site config (absent, None, blank, not a
   string): 503 ``{"status": "refused", "reason": "webhook not
   configured"}``; nothing else read (no body, no header);
2. an ``X-Signature`` header that is not the HMAC-SHA256 hex of the raw body
   under that secret (missing, empty, wrong, another body's, another
   secret's): 401 ``{"status": "refused", "reason": "invalid signature"}``,
   compared with ``hmac.compare_digest``;
3. only then the handler's existing body.

A refusal writes no Error Log row (neither ``frappe.log_error`` nor the
app's ``error_rows``), shows no message and does not read the JSON body.
A signed request to ``handle_sales_order_webhook`` reaches its body, whose
first call ``verify_webhook()`` is not defined anywhere: a NameError (HTTP
500 on a site), as before this ruling for every caller.

DB-free (tests/conftest.py mocks frappe); no socket is opened.
"""

import ast
import hashlib
import hmac
import json
import os
from unittest.mock import MagicMock

import pytest

SECRET = "guest-handler-secret-5150"
BODY = json.dumps({"name": "SO-1", "workflow_state": "Draft"}).encode()
NOT_CONFIGURED = {"status": "refused", "reason": "webhook not configured"}
UNSIGNED = {"status": "refused", "reason": "invalid signature"}
HANDLERS = ["handle_webhook", "handle_sales_order_webhook"]
SRC = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "raven_ai_agent",
    "api",
    "raven_webhook_handler.py",
)


def _sign(payload=BODY, secret=SECRET):
    return hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()


class Conf(dict):
    def __getattr__(self, name):
        return self.get(name)


@pytest.fixture()
def fw(monkeypatch):
    import frappe

    from raven_ai_agent.api import error_rows

    request = MagicMock(name="request")
    request.get_data.return_value = BODY
    request.get_json.return_value = json.loads(BODY)
    headers = {"X-Signature": _sign()}
    order = []

    def get_request_header(name, default=None):
        order.append(("header", name))
        return headers.get(name, default)

    request.get_data.side_effect = lambda *a, **k: order.append("body") or BODY
    conf = Conf(webhook_secret=SECRET)

    def get_conf():
        order.append("conf")
        return conf

    monkeypatch.setattr(frappe, "request", request, raising=False)
    monkeypatch.setattr(
        frappe, "get_conf", MagicMock(side_effect=get_conf), raising=False
    )
    monkeypatch.setattr(
        frappe,
        "get_request_header",
        MagicMock(side_effect=get_request_header),
        raising=False,
    )
    monkeypatch.setattr(frappe.local, "response", {}, raising=False)
    monkeypatch.setattr(frappe.local, "message_log", [], raising=False)
    for name in ("log_error", "msgprint", "throw", "get_doc", "get_all", "enqueue"):
        monkeypatch.setattr(frappe, name, MagicMock(name=name), raising=False)
    monkeypatch.setattr(error_rows, "log_error", MagicMock(name="error_rows.log_error"))
    frappe._r5 = dict(
        request=request, headers=headers, conf=conf, order=order, rows=error_rows
    )
    return frappe


def _handler(name):
    from raven_ai_agent.api import raven_webhook_handler

    return getattr(raven_webhook_handler, name)


def _no_row(fw):
    assert not fw.log_error.called and not fw._r5["rows"].log_error.called
    assert not fw.msgprint.called and not fw.throw.called
    assert fw.local.message_log == []
    assert not fw._r5["request"].get_json.called, "the body was read"
    assert not fw.get_doc.called and not fw.enqueue.called


@pytest.mark.parametrize("name", HANDLERS)
class TestRefusals:
    @pytest.mark.parametrize("secret", [None, "", "   ", 42, b"bytes-secret"])
    def test_no_secret_is_503_and_nothing_else_is_read(self, fw, name, secret):
        fw._r5["conf"].clear()
        if secret is not None:
            fw._r5["conf"]["webhook_secret"] = secret
        out = _handler(name)()
        assert out == NOT_CONFIGURED
        assert fw.local.response["http_status_code"] == 503
        assert fw._r5["order"] == ["conf"]  # no body, no header
        _no_row(fw)

    @pytest.mark.parametrize(
        "signature",
        [
            None,
            "",
            "0" * 64,
            _sign(b"another body"),
            _sign(secret="another-secret"),
            _sign().upper(),
            _sign() + " ",
        ],
    )
    def test_a_missing_or_wrong_signature_is_401(self, fw, name, signature):
        if signature is None:
            fw._r5["headers"].clear()
        else:
            fw._r5["headers"]["X-Signature"] = signature
        out = _handler(name)()
        assert out == UNSIGNED
        assert fw.local.response["http_status_code"] == 401
        _no_row(fw)

    def test_secret_absent_answers_503_even_with_a_signature(self, fw, name):
        fw._r5["conf"].clear()
        assert _handler(name)() == NOT_CONFIGURED
        assert fw.local.response["http_status_code"] == 503


class TestSigned:
    def test_handle_webhook_runs_its_body(self, fw):
        out = _handler("handle_webhook")()
        assert out == {"success": True, "message": "Webhook processed"}
        assert fw._r5["request"].get_json.called
        assert "http_status_code" not in fw.local.response
        order = fw._r5["order"]
        assert order[:3] == ["conf", "body", ("header", "X-Signature")]

    def test_handle_sales_order_webhook_reaches_its_undefined_call(self, fw):
        with pytest.raises(NameError) as exc:
            _handler("handle_sales_order_webhook")()
        assert "verify_webhook" in str(exc.value)
        assert "http_status_code" not in fw.local.response

    @pytest.mark.parametrize("name", HANDLERS)
    def test_the_compare_is_constant_time(self, fw, monkeypatch, name):
        from raven_ai_agent.api import openai_webhook

        spy = MagicMock(side_effect=hmac.compare_digest)
        monkeypatch.setattr(openai_webhook.hmac, "compare_digest", spy)
        fw._r5["headers"]["X-Signature"] = "0" * 64
        assert _handler(name)() == UNSIGNED
        assert spy.call_count == 1


class TestShape:
    def _tree(self):
        return ast.parse(open(SRC, encoding="utf-8").read())

    @pytest.mark.parametrize("name", HANDLERS)
    def test_guest_and_the_gate_first(self, name):
        [fn] = [
            n
            for n in self._tree().body
            if isinstance(n, ast.FunctionDef) and n.name == name
        ]
        [dec] = fn.decorator_list
        assert any(
            k.arg == "allow_guest" and k.value.value is True for k in dec.keywords
        )
        first, second = fn.body[0], fn.body[1]
        assert ast.unparse(first) == "refused = _unsigned_refusal()"
        assert ast.unparse(second) == ("if refused is not None:\n    return refused")

    def test_the_relay_code_is_reused_not_copied(self):
        from raven_ai_agent.api import openai_webhook, raven_webhook_handler

        assert raven_webhook_handler._relay is openai_webhook
        src = open(SRC, encoding="utf-8").read()
        assert "hmac" not in src and "hashlib" not in src
        tree = self._tree()
        [gate] = [
            n
            for n in tree.body
            if isinstance(n, ast.FunctionDef) and n.name == "_unsigned_refusal"
        ]
        text = ast.unparse(gate)
        for used in (
            "_relay._webhook_secret()",
            "_relay._signature_ok(",
            "_relay._refuse(",
        ):
            assert used in text

    def test_the_two_other_guest_functions_are_not_in_this_ruling(self):
        for n in self._tree().body:
            if isinstance(n, ast.FunctionDef) and n.name in (
                "handle",
                "create_installation_project",
            ):
                assert "_unsigned_refusal" not in ast.unparse(n)
