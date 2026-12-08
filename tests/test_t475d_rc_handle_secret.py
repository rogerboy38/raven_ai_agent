"""TASKS-475d ruling (c): the ``handle`` webhook refuses without its secret.

``api/raven_webhook_handler.handle`` (guest) keeps its own secret and header
(the owner's answer, "own secret, header compare"): the site config's
``raven_webhook_secret`` and the ``X-Raven-Secret`` header. Its first
statement asks ``_raven_secret_refusal()``:

1. ``raven_webhook_secret`` unset, None, empty, blank or not a string: 503
   ``{"status": "refused", "reason": "webhook not configured"}``; nothing
   else read (no header, no body);
2. the header missing, empty or not equal: 401 ``{"status": "refused",
   "reason": "invalid signature"}``; the compare is ``hmac.compare_digest``
   (the relay's constant-time compare), made only when both are non-empty
   strings, on their UTF-8 bytes;
3. only then the existing body (``{"status": "success"}``).

Refusals go through the relay's ``_refuse``; none writes an Error Log row,
shows a message, throws or reads the body. A sender already sending the
right header keeps working. No request passes without a secret.

DB-free (tests/conftest.py mocks frappe); no socket is opened.
"""

import ast
import hmac
import json
import os
from unittest.mock import MagicMock

import pytest

SECRET = "raven-handle-secret-6160"
BODY = json.dumps({"event": "x"}).encode()
NOT_CONFIGURED = {"status": "refused", "reason": "webhook not configured"}
UNSIGNED = {"status": "refused", "reason": "invalid signature"}
SRC = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "raven_ai_agent",
    "api",
    "raven_webhook_handler.py",
)


class Conf(dict):
    def __getattr__(self, name):
        return self.get(name)


@pytest.fixture()
def fw(monkeypatch):
    import frappe

    from raven_ai_agent.api import error_rows

    order = []
    headers = {"X-Raven-Secret": SECRET}
    conf = Conf(raven_webhook_secret=SECRET)
    request = MagicMock(name="request")
    request.get_data.side_effect = lambda *a, **k: order.append("body") or BODY
    request.get_json.side_effect = lambda *a, **k: order.append("json") or {}

    def get_conf():
        order.append("conf")
        return conf

    def get_request_header(name, default=None):
        order.append(("header", name))
        return headers.get(name, default)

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
    monkeypatch.setattr(frappe, "conf", conf, raising=False)
    monkeypatch.setattr(frappe.local, "response", {}, raising=False)
    monkeypatch.setattr(frappe.local, "message_log", [], raising=False)
    for name in ("log_error", "msgprint", "throw", "get_doc", "enqueue"):
        monkeypatch.setattr(frappe, name, MagicMock(name=name), raising=False)
    monkeypatch.setattr(error_rows, "log_error", MagicMock(name="error_rows.log_error"))
    frappe._rc = dict(
        request=request, headers=headers, conf=conf, order=order, rows=error_rows
    )
    return frappe


def _handle():
    from raven_ai_agent.api import raven_webhook_handler

    return raven_webhook_handler.handle()


def _no_row(fw):
    assert not fw.log_error.called and not fw._rc["rows"].log_error.called
    assert not fw.msgprint.called and not fw.throw.called
    assert fw.local.message_log == []
    assert "json" not in fw._rc["order"] and "body" not in fw._rc["order"]


@pytest.mark.parametrize("secret", [None, "", "   ", 42, b"bytes-secret"])
def test_no_secret_is_503_and_nothing_else_is_read(fw, secret):
    fw._rc["conf"].clear()
    if secret is not None:
        fw._rc["conf"]["raven_webhook_secret"] = secret
    assert _handle() == NOT_CONFIGURED
    assert fw.local.response["http_status_code"] == 503
    assert fw._rc["order"] == ["conf"]
    _no_row(fw)


@pytest.mark.parametrize("secret", [None, ""])
def test_no_secret_and_no_header_is_still_503_not_a_pass(fw, secret):
    """The old code let ``None == None`` (and ``"" == ""``) through."""
    fw._rc["conf"]["raven_webhook_secret"] = secret
    if secret is None:
        fw._rc["headers"].clear()
    else:
        fw._rc["headers"]["X-Raven-Secret"] = ""
    assert _handle() == NOT_CONFIGURED
    assert fw.local.response["http_status_code"] == 503
    _no_row(fw)


@pytest.mark.parametrize(
    "given",
    [None, "", "wrong", SECRET[:-1], SECRET + " ", SECRET.upper(), "é" + SECRET],
)
def test_a_missing_or_wrong_header_is_401(fw, given):
    if given is None:
        fw._rc["headers"].clear()
    else:
        fw._rc["headers"]["X-Raven-Secret"] = given
    assert _handle() == UNSIGNED
    assert fw.local.response["http_status_code"] == 401
    assert fw._rc["order"] == ["conf", ("header", "X-Raven-Secret")]
    _no_row(fw)


def test_the_right_header_passes_to_the_body(fw):
    assert _handle() == {"status": "success"}
    assert "http_status_code" not in fw.local.response
    assert fw._rc["order"] == ["conf", ("header", "X-Raven-Secret"), "json"]
    assert not fw.throw.called


@pytest.mark.parametrize("given", ["wrong", SECRET])
def test_the_compare_is_constant_time(fw, monkeypatch, given):
    from raven_ai_agent.api import raven_webhook_handler

    spy = MagicMock(side_effect=hmac.compare_digest)
    monkeypatch.setattr(raven_webhook_handler.hmac, "compare_digest", spy)
    fw._rc["headers"]["X-Raven-Secret"] = given
    _handle()
    spy.assert_called_once_with(given.encode("utf-8"), SECRET.encode("utf-8"))


def test_a_non_ascii_secret_compares_without_error(fw):
    fw._rc["conf"]["raven_webhook_secret"] = "sécret"
    fw._rc["headers"]["X-Raven-Secret"] = "sécret"
    assert _handle() == {"status": "success"}


def test_refusals_use_the_relay_refuse(fw, monkeypatch):
    from raven_ai_agent.api import openai_webhook

    spy = MagicMock(side_effect=openai_webhook._refuse)
    monkeypatch.setattr(openai_webhook, "_refuse", spy)
    fw._rc["headers"].clear()
    assert _handle() == UNSIGNED
    spy.assert_called_once_with(401, UNSIGNED)


class TestShape:
    def _fn(self, name):
        tree = ast.parse(open(SRC, encoding="utf-8").read())
        [fn] = [
            n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name
        ]
        return fn

    def test_guest_and_the_gate_first(self):
        fn = self._fn("handle")
        [dec] = fn.decorator_list
        assert any(
            k.arg == "allow_guest" and k.value.value is True for k in dec.keywords
        )
        assert ast.unparse(fn.body[0]) == "refused = _raven_secret_refusal()"
        assert ast.unparse(fn.body[1]) == "if refused is not None:\n    return refused"

    def test_no_plain_compare_and_no_throw_left(self):
        text = ast.unparse(self._fn("handle")) + ast.unparse(
            self._fn("_raven_secret_refusal")
        )
        assert "!=" not in text and "==" not in text
        assert "throw" not in text and "AuthenticationError" not in text
        assert "hmac.compare_digest(" in text
