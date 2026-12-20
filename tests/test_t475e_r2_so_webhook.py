"""TASKS-475e ruling 2 (VM3 O1): the guest ``sales_order_webhook.handler``.

``api/sales_order_webhook.py`` defined ``handler`` twice; the second
shadowed the first. The shadowed first definition (it read a "Raven Webhook
Handler" document's ``secret_key``, an ``X-Raven-Signature`` header, and
inserted a Project) is deleted. The effective one, a guest endpoint, now
starts with ``_unsigned_refusal()``:

1. its own secret, the site config's ``so_webhook_secret`` (as before),
   absent, None, empty, blank or not a string: 503 ``{"status": "refused",
   "reason": "webhook not configured"}``; nothing else read (no header, no
   body);
2. ``X-Signature`` must equal the HMAC-SHA256 hex of the raw body (its
   scheme as before), compared by the relay's ``_signature_ok``
   (``hmac.compare_digest``); missing or wrong: 401 ``{"status": "refused",
   "reason": "invalid signature"}``;
3. only then the body is parsed and processed.

Refusals go through the relay's ``_refuse``: no Error Log row, no message,
no throw, nothing created.

DB-free (tests/conftest.py mocks frappe); no socket is opened.
"""

import ast
import hashlib
import hmac
import json
import os
from unittest.mock import MagicMock

import pytest

SECRET = "so-webhook-secret-7170"
BODY = json.dumps({"event": "sales_order_submit", "name": "SO-INVENTED-1"}).encode()
NOT_CONFIGURED = {"status": "refused", "reason": "webhook not configured"}
UNSIGNED = {"status": "refused", "reason": "invalid signature"}
SRC = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "raven_ai_agent",
    "api",
    "sales_order_webhook.py",
)


def _sign(body, secret=SECRET):
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


@pytest.fixture()
def fw(monkeypatch):
    import frappe

    from raven_ai_agent.api import error_rows

    order = []
    state = {"body": BODY}
    headers = {"X-Signature": _sign(BODY)}
    conf = {"so_webhook_secret": SECRET}
    request = MagicMock(name="request")

    def get_data(*a, as_text=False, **k):
        order.append("body-text" if as_text else "body")
        return state["body"].decode() if as_text else state["body"]

    request.get_data.side_effect = get_data
    request.get_json.side_effect = lambda *a, **k: order.append("json") or {}

    def get_site_config(*a, **k):
        order.append("conf")
        if isinstance(conf.get("__raise__"), Exception):
            raise conf["__raise__"]
        return dict(conf)

    def get_request_header(name, default=None):
        order.append(("header", name))
        return headers.get(name, default)

    def parse_json(text):
        order.append("parse")
        return json.loads(text)

    monkeypatch.setattr(frappe, "request", request, raising=False)
    monkeypatch.setattr(
        frappe, "get_site_config", MagicMock(side_effect=get_site_config), raising=False
    )
    monkeypatch.setattr(
        frappe,
        "get_request_header",
        MagicMock(side_effect=get_request_header),
        raising=False,
    )
    monkeypatch.setattr(frappe, "parse_json", parse_json, raising=False)
    monkeypatch.setattr(frappe.local, "response", {}, raising=False)
    monkeypatch.setattr(frappe.local, "message_log", [], raising=False)
    for name in ("log_error", "msgprint", "throw", "get_doc", "enqueue", "get_conf"):
        monkeypatch.setattr(frappe, name, MagicMock(name=name), raising=False)
    monkeypatch.setattr(frappe.db, "commit", MagicMock(name="commit"))
    monkeypatch.setattr(error_rows, "log_error", MagicMock(name="error_rows.log_error"))
    frappe._r2 = dict(
        state=state, headers=headers, conf=conf, order=order, rows=error_rows
    )
    return frappe


def _handler():
    from raven_ai_agent.api import sales_order_webhook

    return sales_order_webhook.handler()


def _nothing_else(fw):
    assert not fw.log_error.called and not fw._r2["rows"].log_error.called
    assert not fw.msgprint.called and not fw.throw.called
    assert fw.local.message_log == []
    assert not fw.get_doc.called and not fw.db.commit.called
    assert "parse" not in fw._r2["order"] and "body-text" not in fw._r2["order"]


@pytest.mark.parametrize("secret", [None, "", "   ", 42, b"bytes-secret", "MISSING"])
def test_no_secret_is_503_and_nothing_else_is_read(fw, secret):
    fw._r2["conf"].clear()
    if secret != "MISSING":
        fw._r2["conf"]["so_webhook_secret"] = secret
    assert _handler() == NOT_CONFIGURED
    assert fw.local.response["http_status_code"] == 503
    assert fw._r2["order"] == ["conf"]
    _nothing_else(fw)


def test_unreadable_site_config_is_503(fw):
    fw._r2["conf"]["__raise__"] = RuntimeError("config unreadable")
    assert _handler() == NOT_CONFIGURED
    assert fw.local.response["http_status_code"] == 503
    _nothing_else(fw)


def test_the_relays_secret_is_not_this_endpoints_secret(fw):
    fw._r2["conf"].clear()
    fw._r2["conf"]["webhook_secret"] = SECRET
    fw._r2["conf"]["raven_webhook_secret"] = SECRET
    assert _handler() == NOT_CONFIGURED
    assert fw.local.response["http_status_code"] == 503


@pytest.mark.parametrize(
    "given",
    [
        None,
        "",
        "wrong",
        _sign(BODY)[:-1],
        _sign(BODY).upper(),
        _sign(BODY, "another-secret"),
        _sign(b"another body"),
        _sign(BODY) + " ",
    ],
)
def test_a_missing_or_wrong_signature_is_401(fw, given):
    if given is None:
        fw._r2["headers"].clear()
    else:
        fw._r2["headers"]["X-Signature"] = given
    assert _handler() == UNSIGNED
    assert fw.local.response["http_status_code"] == 401
    assert fw._r2["order"] == ["conf", "body", ("header", "X-Signature")]
    _nothing_else(fw)


def test_the_old_header_does_not_sign(fw):
    fw._r2["headers"].clear()
    fw._r2["headers"]["X-Raven-Signature"] = _sign(BODY)
    assert _handler() == UNSIGNED
    assert fw.local.response["http_status_code"] == 401


def test_a_signed_request_reaches_the_body(fw):
    assert _handler() == {"status": "processed"}
    assert "http_status_code" not in fw.local.response
    assert fw._r2["order"][:3] == ["conf", "body", ("header", "X-Signature")]
    assert fw._r2["order"][3:] == ["body-text", "parse"]
    [call] = fw.get_doc.call_args_list
    assert call.args[0]["doctype"] == "Project"
    assert call.args[0]["sales_order"] == "SO-INVENTED-1"
    assert not fw.log_error.called and not fw.throw.called


def test_a_signed_request_for_another_event_creates_nothing(fw):
    body = json.dumps({"event": "other"}).encode()
    fw._r2["state"]["body"] = body
    fw._r2["headers"]["X-Signature"] = _sign(body)
    assert _handler() == {"status": "processed"}
    assert not fw.get_doc.called


def test_a_non_ascii_secret_signs(fw):
    fw._r2["conf"]["so_webhook_secret"] = "sécret"
    fw._r2["headers"]["X-Signature"] = _sign(BODY, "sécret")
    assert _handler() == {"status": "processed"}


@pytest.mark.parametrize("given", ["wrong", "RIGHT"])
def test_the_compare_is_the_relays_constant_time_compare(fw, monkeypatch, given):
    from raven_ai_agent.api import openai_webhook

    right = _sign(BODY)
    fw._r2["headers"]["X-Signature"] = right if given == "RIGHT" else given
    spy = MagicMock(side_effect=hmac.compare_digest)
    monkeypatch.setattr(openai_webhook.hmac, "compare_digest", spy)
    _handler()
    spy.assert_called_once()
    sent, computed = spy.call_args.args
    assert sent == fw._r2["headers"]["X-Signature"].encode()
    assert computed == right.encode()


def test_the_compare_alone_decides_a_right_signature_refused_is_401(fw, monkeypatch):
    # TASKS-553 F1 S1: the leg that test_t501_a6_minors ran against the
    # deleted handle_webhook. A correctly signed request whose compare_digest
    # answers False is a 401 and writes nothing: no other path accepts it.
    from raven_ai_agent.api import x_signature

    fw._r2["headers"]["X-Signature"] = _sign(BODY)
    no = MagicMock(return_value=False)
    monkeypatch.setattr(x_signature.hmac, "compare_digest", no)
    assert _handler() == UNSIGNED
    assert fw.local.response["http_status_code"] == 401
    assert no.call_count == 1
    _nothing_else(fw)


@pytest.mark.parametrize("case", ["503", "401"])
def test_refusals_use_the_relay_refuse(fw, monkeypatch, case):
    from raven_ai_agent.api import openai_webhook

    spy = MagicMock(side_effect=openai_webhook._refuse)
    monkeypatch.setattr(openai_webhook, "_refuse", spy)
    if case == "503":
        fw._r2["conf"].clear()
        _handler()
        spy.assert_called_once_with(503, NOT_CONFIGURED)
    else:
        fw._r2["headers"].clear()
        _handler()
        spy.assert_called_once_with(401, UNSIGNED)


class TestShape:
    def _tree(self):
        return ast.parse(open(SRC, encoding="utf-8").read())

    def _fns(self, name):
        return [
            n
            for n in self._tree().body
            if isinstance(n, ast.FunctionDef) and n.name == name
        ]

    def test_handler_is_defined_once(self):
        assert len(self._fns("handler")) == 1

    def test_guest_and_the_gate_first(self):
        [fn] = self._fns("handler")
        [dec] = fn.decorator_list
        assert any(
            k.arg == "allow_guest" and k.value.value is True for k in dec.keywords
        )
        assert ast.unparse(fn.body[0]) == "refused = _unsigned_refusal()"
        assert ast.unparse(fn.body[1]) == "if refused is not None:\n    return refused"

    def test_no_plain_compare_no_throw_and_the_shadowed_def_is_gone(self):
        [fn] = self._fns("handler")
        checks = "".join(
            ast.unparse(f)
            for n in ("_unsigned_refusal", "_so_webhook_secret")
            for f in self._fns(n)
        )
        text = ast.unparse(fn) + checks
        assert "throw" not in text and "AuthenticationError" not in text
        # the checks compare nothing themselves: the relay's _signature_ok does
        assert "compare_digest" not in checks and "==" not in checks
        assert "x_signature_ok(" in checks  # TASKS-490 A4: moved, unchanged
        src = open(SRC, encoding="utf-8").read()
        assert 'Raven Webhook Handler"' not in src
        assert "X-Raven-Signature" not in src
        assert "secret_key" not in src
