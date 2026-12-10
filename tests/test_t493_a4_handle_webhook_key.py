"""TASKS-493 A4: ``raven_webhook_handler.handle_webhook`` has its own key.

- it reads the site config's ``raven_handle_webhook_secret``; unset (absent,
  None, empty, blank, not a string) answers 503 and writes no row, even when
  the relay's ``webhook_secret`` is set;
- the X-Signature scheme is otherwise unchanged: HMAC-SHA256 hex of the raw
  body under that key;
- a body signed with the relay's ``webhook_secret`` is refused (401);
- the relay alone keeps ``webhook_secret`` (``whsec_`` form);
- VM3 note 4: the relay's Standard Webhooks check decides through
  ``hmac.compare_digest`` (a spy that answers False makes a valid signature
  fail; replaced by ``==`` the spy would not be asked).

Uses the ``fw`` fixture of tests/test_t475d_r5_guest_signature.py. DB-free,
no socket.
"""

import ast
import base64
import hashlib
import hmac
import os
import time
from unittest.mock import MagicMock

import pytest
from test_t475d_r5_guest_signature import BODY, NOT_CONFIGURED, UNSIGNED, fw  # noqa: F401

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWN = "own-handle-key-4934"
RELAY = "whsec_" + base64.b64encode(b"relay-key-4934").decode()


def _sign(secret, body=BODY):
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _handle():
    from raven_ai_agent.api import raven_webhook_handler

    return raven_webhook_handler.handle_webhook


def _no_row(fw):  # noqa: F811
    assert not fw.log_error.called and not fw._r5["rows"].log_error.called
    assert not fw._r5["request"].get_json.called


@pytest.mark.parametrize("own", [None, "", "   ", 7])
def test_unset_own_key_is_503_even_with_the_relay_secret(fw, own):  # noqa: F811
    fw._r5["conf"].clear()
    fw._r5["conf"]["webhook_secret"] = RELAY
    if own is not None:
        fw._r5["conf"]["raven_handle_webhook_secret"] = own
    fw._r5["headers"]["X-Signature"] = _sign(RELAY)
    assert _handle()() == NOT_CONFIGURED
    assert fw.local.response["http_status_code"] == 503
    assert fw._r5["order"] == ["conf"]
    _no_row(fw)


def test_signed_with_the_own_key_runs_the_body(fw):  # noqa: F811
    fw._r5["conf"].clear()
    fw._r5["conf"].update(webhook_secret=RELAY, raven_handle_webhook_secret=OWN)
    fw._r5["headers"]["X-Signature"] = _sign(OWN)
    assert _handle()() == {"success": True, "message": "Webhook processed"}


def test_signed_with_the_relay_secret_is_refused(fw):  # noqa: F811
    fw._r5["conf"].clear()
    fw._r5["conf"].update(webhook_secret=RELAY, raven_handle_webhook_secret=OWN)
    fw._r5["headers"]["X-Signature"] = _sign(RELAY)
    assert _handle()() == UNSIGNED
    assert fw.local.response["http_status_code"] == 401
    _no_row(fw)


def test_the_relay_still_reads_webhook_secret_only(fw):  # noqa: F811
    from raven_ai_agent.api import openai_webhook

    fw._r5["conf"].clear()
    fw._r5["conf"]["raven_handle_webhook_secret"] = OWN
    assert openai_webhook._standard_webhook_key() is None
    fw._r5["conf"]["webhook_secret"] = RELAY
    assert openai_webhook._standard_webhook_key() == b"relay-key-4934"


# --- VM3 note 4: the relay's compare is constant-time ------------------------
def _std_headers(fw, key, body=BODY, wid="msg_4934"):  # noqa: F811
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


def test_the_relay_decides_through_compare_digest(fw, monkeypatch):  # noqa: F811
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
