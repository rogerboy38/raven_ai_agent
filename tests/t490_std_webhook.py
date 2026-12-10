"""Test helper (TASKS-490 A4): sign a relay request the Standard Webhooks
way, as OpenAI documents it (``webhook-id``, ``webhook-timestamp``,
``webhook-signature: v1,<base64 HMAC-SHA256 of "id.timestamp.body">``, the
secret in ``whsec_`` + base64 form). Invented key; no network."""

import base64
import hashlib
import hmac
import time
from unittest.mock import MagicMock

KEY = b"invented-relay-signing-key-4904"
WHSEC = "whsec_" + base64.b64encode(KEY).decode()
WEBHOOK_ID = "msg_invented_0001"


def sign(body, key=KEY, webhook_id=WEBHOOK_ID, timestamp=None):
    ts = str(int(time.time()) if timestamp is None else timestamp)
    content = f"{webhook_id}.{ts}.".encode() + bytes(body)
    sig = base64.b64encode(hmac.new(key, content, hashlib.sha256).digest()).decode()
    return {
        "webhook-id": webhook_id,
        "webhook-timestamp": ts,
        "webhook-signature": f"v1,{sig}",
    }


def header_mock(body, **kw):
    """A ``frappe.get_request_header`` mock answering the three headers;
    ``mock.headers`` can be changed by a test."""
    m = MagicMock(name="get_request_header")
    m.headers = sign(body, **kw)
    m.side_effect = lambda name, default=None: m.headers.get(name, default)
    return m


class FakeCache:
    """``frappe.cache`` for the relay's replay store: ``make_key`` and an
    atomic ``set(..., ex=, nx=True)`` (True when set, None when present).
    ``fail`` makes every call raise."""

    def __init__(self):
        self.store, self.calls, self.fail = {}, [], False

    def make_key(self, key):
        if self.fail:
            raise ConnectionError("cache down")
        return f"site|{key}"

    def set(self, key, value, ex=None, nx=False):
        self.calls.append((key, value, ex, nx))
        if self.fail:
            raise ConnectionError("cache down")
        if nx and key in self.store:
            return None
        self.store[key] = value
        return True
