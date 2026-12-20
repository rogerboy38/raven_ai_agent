"""TASKS-493 A4: the relay alone keeps ``webhook_secret``.

TASKS-553 item 3: ``raven_webhook_handler.handle_webhook`` and its own key
``raven_handle_webhook_secret`` are deleted, so the tests of that handler
are gone (with tests/test_t475d_r5_guest_signature.py, whose ``fw``
fixture is now here). What stays:

- the relay alone keeps ``webhook_secret`` (``whsec_`` form), and does not
  read ``raven_handle_webhook_secret``;
- VM3 note 4: the relay's Standard Webhooks check decides through
  ``hmac.compare_digest`` (a spy that answers False makes a valid signature
  fail; replaced by ``==`` the spy would not be asked).

DB-free, no socket.
"""

import ast
import base64
import hashlib
import hmac
import json
import os
import time
from unittest.mock import MagicMock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWN = "own-handle-key-4934"
RELAY = "whsec_" + base64.b64encode(b"relay-key-4934").decode()
BODY = json.dumps({"name": "SO-1", "workflow_state": "Draft"}).encode()


class Conf(dict):
    def __getattr__(self, name):
        return self.get(name)


@pytest.fixture()
def fw(monkeypatch):
    """The former tests/test_t475d_r5_guest_signature.py ``fw`` fixture."""
    import frappe

    from raven_ai_agent.api import error_rows

    request = MagicMock(name="request")
    request.get_data.return_value = BODY
    request.get_json.return_value = json.loads(BODY)
    headers = {}
    order = []

    def get_request_header(name, default=None):
        order.append(("header", name))
        return headers.get(name, default)

    request.get_data.side_effect = lambda *a, **k: order.append("body") or BODY
    conf = Conf()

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


def test_the_relay_still_reads_webhook_secret_only(fw):
    from raven_ai_agent.api import openai_webhook

    fw._r5["conf"].clear()
    fw._r5["conf"]["raven_handle_webhook_secret"] = OWN
    assert openai_webhook._standard_webhook_key() is None
    fw._r5["conf"]["webhook_secret"] = RELAY
    assert openai_webhook._standard_webhook_key() == b"relay-key-4934"


# --- VM3 note 4: the relay's compare is constant-time ------------------------
def _std_headers(fw, key, body=BODY, wid="msg_4934"):
    ts = str(int(time.time()))
    mac = hmac.new(key, f"{wid}.{ts}.".encode() + body, hashlib.sha256).digest()
    fw._r5["headers"].clear()
    fw._r5["headers"].update(
        {
            "webhook-id": wid,
            "webhook-timestamp": ts,
            "webhook-signature": "v1," + base64.b64encode(mac).decode(),
        }
    )


def test_the_relay_decides_through_compare_digest(fw, monkeypatch):
    from raven_ai_agent.api import openai_webhook

    key = b"relay-key-4934"
    _std_headers(fw, key)
    spy = MagicMock(side_effect=hmac.compare_digest)
    monkeypatch.setattr(openai_webhook.hmac, "compare_digest", spy)
    assert openai_webhook._standard_signature_ok(key, BODY) == (True, "msg_4934")
    assert spy.call_count >= 1
    no = MagicMock(return_value=False)
    monkeypatch.setattr(openai_webhook.hmac, "compare_digest", no)
    assert openai_webhook._standard_signature_ok(key, BODY) == (False, None)
    assert no.call_count >= 1


def test_the_relay_check_has_no_plain_equality_on_signatures():
    path = os.path.join(ROOT, "raven_ai_agent", "api", "openai_webhook.py")
    tree = ast.parse(open(path, encoding="utf-8").read())
    [fn] = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_standard_signature_ok"]
    text = ast.unparse(fn)
    assert "hmac.compare_digest(" in text
    for node in ast.walk(fn):
        if isinstance(node, ast.Compare) and any(isinstance(o, (ast.Eq, ast.NotEq)) for o in node.ops):
            names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
            assert not names & {"expected", "entry", "signatures"}, ast.unparse(node)
