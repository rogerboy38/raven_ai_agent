"""TASKS-490 A4: the OpenAI call-back relay verifies Standard Webhooks, as
OpenAI documents it, instead of the home-made ``X-Signature``.

- headers ``webhook-id``, ``webhook-timestamp``, ``webhook-signature``
  (``v1,<base64 HMAC-SHA256 of "id.timestamp.raw body">``, a space-separated
  list, any entry may match);
- the site's ``webhook_secret`` in ``whsec_`` + base64 form (anything else
  is "not configured", 503);
- a timestamp more than 300 s off either way: 401;
- a ``webhook-id`` seen before (atomic SET NX with a TTL of at least 600 s):
  401; a replay store that fails: 503 (fail closed);
- verified on the raw body before any parse; no row and no message on any
  refusal; the response bodies as before.

The installed openai SDK's own ``verify_signature`` (2.44.0) is used as the
reference: what it accepts, the relay accepts. No network: the provider call
is a stub and the SDK verifier is pure computation.
"""

import base64
import inspect
import json
import time
from unittest.mock import MagicMock

import pytest
import t490_std_webhook as std

PROMPT = "the standard webhook prompt 4904"
NOT_CONFIGURED = {"status": "refused", "reason": "relay not configured"}
UNSIGNED = {"status": "refused", "reason": "invalid signature"}


class Conf(dict):
    def __getattr__(self, name):
        return self.get(name)


@pytest.fixture()
def fm(monkeypatch):
    import frappe

    payload = json.dumps({"prompt": PROMPT}).encode()
    request = MagicMock(name="request")
    request.get_data.return_value = payload
    key_doc = MagicMock(name="third_party_api")
    key_doc.get_password.return_value = "sk-invented-4904"

    monkeypatch.setattr(frappe, "log_error", MagicMock(name="log_error"), raising=False)
    monkeypatch.setattr(frappe, "msgprint", MagicMock(name="msgprint"), raising=False)
    monkeypatch.setattr(
        frappe.db,
        "get_single_value",
        MagicMock(side_effect=lambda dt, f, *a, **k: {"enabled": 1}.get(f)),
    )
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
        frappe, "get_request_header", std.header_mock(payload), raising=False
    )
    monkeypatch.setattr(frappe, "cache", std.FakeCache(), raising=False)
    monkeypatch.setattr(
        frappe, "get_doc", MagicMock(return_value=key_doc), raising=False
    )
    parse = MagicMock(name="parse_json", side_effect=json.loads)
    monkeypatch.setattr(frappe, "parse_json", parse, raising=False)
    return frappe


@pytest.fixture()
def relay(monkeypatch):
    from raven_ai_agent.api import openai_webhook

    post = MagicMock(name="requests.post")
    post.return_value.status_code = 200
    post.return_value.json.return_value = {"choices": []}
    monkeypatch.setattr(openai_webhook.requests, "post", post)
    return openai_webhook, post


def _refused(fm, post, out, body, code):
    assert out == body
    assert fm.local.response["http_status_code"] == code
    assert not post.called and not fm.get_doc.called
    assert not fm.log_error.called and not fm.msgprint.called
    assert fm.local.message_log == []
    assert not fm.parse_json.called, "the body was parsed before the refusal"


def _sdk_accepts(payload, headers, secret=std.WHSEC):
    from openai.resources.webhooks.webhooks import Webhooks

    try:
        Webhooks.verify_signature(None, payload=payload, headers=headers, secret=secret)
        return True
    except Exception:
        return False


class TestTheScheme:
    def test_a_signed_request_is_relayed(self, fm, relay):
        mod, post = relay
        assert mod.handler() == {"choices": []}
        assert post.call_count == 1

    def test_the_sdk_accepts_what_the_relay_accepts(self, fm, relay):
        mod, _post = relay
        payload = fm.request.get_data.return_value
        assert _sdk_accepts(payload, fm.get_request_header.headers)
        assert mod._standard_signature_ok(std.KEY, payload)[0]

    @pytest.mark.parametrize("skew", [-300, 300])
    def test_the_edge_of_the_window_passes(self, fm, relay, skew):
        mod, post = relay
        payload = fm.request.get_data.return_value
        fm.get_request_header.headers = std.sign(
            payload, timestamp=int(time.time()) + skew
        )
        assert mod.handler() == {"choices": []}

    @pytest.mark.parametrize("skew", [-301, 301, -3600])
    def test_stale_or_future_is_401(self, fm, relay, skew):
        mod, post = relay
        payload = fm.request.get_data.return_value
        headers = std.sign(payload, timestamp=int(time.time()) + skew)
        fm.get_request_header.headers = headers
        assert not _sdk_accepts(payload, headers)  # the reference agrees
        _refused(fm, post, mod.handler(), UNSIGNED, 401)

    @pytest.mark.parametrize("ts", ["1.5e9", "abc", "-1", ""])
    def test_a_timestamp_that_is_not_an_integer(self, fm, relay, ts):
        mod, post = relay
        fm.get_request_header.headers["webhook-timestamp"] = ts
        _refused(fm, post, mod.handler(), UNSIGNED, 401)

    @pytest.mark.parametrize(
        "missing", ["webhook-id", "webhook-timestamp", "webhook-signature"]
    )
    def test_a_missing_header(self, fm, relay, missing):
        mod, post = relay
        del fm.get_request_header.headers[missing]
        _refused(fm, post, mod.handler(), UNSIGNED, 401)

    def test_the_signed_content_includes_the_id(self, fm, relay):
        mod, post = relay
        fm.get_request_header.headers["webhook-id"] = "msg_other"
        _refused(fm, post, mod.handler(), UNSIGNED, 401)

    def test_the_signed_content_includes_the_timestamp(self, fm, relay):
        mod, post = relay
        h = fm.get_request_header.headers
        h["webhook-timestamp"] = str(int(h["webhook-timestamp"]) - 1)
        _refused(fm, post, mod.handler(), UNSIGNED, 401)

    def test_a_list_with_one_good_entry_passes(self, fm, relay):
        mod, post = relay
        h = fm.get_request_header.headers
        h["webhook-signature"] = "v1," + "A" * 44 + " v2,xyz " + h["webhook-signature"]
        assert mod.handler() == {"choices": []}

    def test_the_raw_body_not_a_reparse_is_signed(self, fm, relay):
        mod, post = relay
        payload = fm.request.get_data.return_value
        fm.request.get_data.return_value = json.dumps(
            json.loads(payload), indent=2
        ).encode()
        _refused(fm, post, mod.handler(), UNSIGNED, 401)


class TestTheSecret:
    @pytest.mark.parametrize(
        "secret",
        [
            "invented-raw-secret",  # the old raw form
            "whsec_",
            "whsec_not base64!",
            base64.b64encode(std.KEY).decode(),  # base64 without the prefix
        ],
        ids=["raw", "prefix-only", "not-base64", "no-prefix"],
    )
    def test_anything_but_whsec_base64_is_not_configured(self, fm, relay, secret):
        mod, post = relay
        fm.get_conf.return_value = Conf(webhook_secret=secret)
        _refused(fm, post, mod.handler(), NOT_CONFIGURED, 503)
        assert not fm.request.get_data.called

    def test_unset_is_503(self, fm, relay):
        mod, post = relay
        fm.get_conf.return_value = Conf()
        _refused(fm, post, mod.handler(), NOT_CONFIGURED, 503)


class TestReplay:
    def test_the_same_id_twice_is_refused_the_second_time(self, fm, relay):
        mod, post = relay
        assert mod.handler() == {"choices": []}
        fm.local.response.clear()
        assert mod.handler() == UNSIGNED
        assert fm.local.response["http_status_code"] == 401
        assert post.call_count == 1 and not fm.log_error.called

    def test_the_id_is_kept_atomically_for_at_least_the_window(self, fm, relay):
        mod, _post = relay
        mod.handler()
        [(key, value, ex, nx)] = fm.cache.calls
        assert nx is True and ex >= 2 * mod.TOLERANCE
        assert std.WEBHOOK_ID not in key  # stored as a digest

    def test_a_replay_store_that_fails_refuses(self, fm, relay):
        mod, post = relay
        fm.cache.fail = True
        _refused(fm, post, mod.handler(), NOT_CONFIGURED, 503)

    def test_a_bad_signature_does_not_burn_the_id(self, fm, relay):
        mod, post = relay
        good = dict(fm.get_request_header.headers)
        fm.get_request_header.headers["webhook-signature"] = "v1," + "A" * 44
        assert mod.handler() == UNSIGNED
        assert fm.cache.calls == []
        fm.get_request_header.headers = good
        assert mod.handler() == {"choices": []}


class TestTheOldSchemeIsGone:
    def test_no_x_signature_in_the_relay(self, relay):
        mod, _post = relay
        src = inspect.getsource(mod)
        assert "X-Signature" not in src
        assert not hasattr(mod, "_signature_ok")

    def test_a_request_signed_the_old_way_is_refused(self, fm, relay):
        mod, post = relay
        fm.get_request_header.headers = {"X-Signature": "0" * 64}
        _refused(fm, post, mod.handler(), UNSIGNED, 401)

    def test_the_other_guest_handlers_keep_x_signature(self):
        # TASKS-553 item 3: raven_webhook_handler's guest handlers are deleted;
        # the Sales Order webhook is the one left on X-Signature.
        from raven_ai_agent.api import sales_order_webhook, x_signature

        for mod in (sales_order_webhook,):
            assert "x_signature_ok(" in inspect.getsource(mod._unsigned_refusal)
        assert "X-Signature" in inspect.getsource(x_signature)
