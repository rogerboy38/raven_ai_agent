"""TASKS-473b point 6: the OpenAI webhook relay writes one logged row on a provider failure.

``api/openai_webhook.handler`` (guest, HMAC-checked) relays a prompt to the
provider. A provider failure writes ONE Error Log row, E.5 style
(``llm_call.log_provider_error``): title "AI provider error (openai relay)",
status, the model the relay asks for, a ref, the exception class; no
secret, no body (no prompt, no key, no signature, no answer text).

Otherwise the relay is unchanged: one ``requests.post`` per call to the same
URL, the provider's answer returned as it came (also an HTTP error answer
with a JSON body). A failure that used to raise (no key, no connection, a
timeout, an answer that is not JSON) now answers HTTP 502 and
``{"status": "failed", "reason": "AI provider error", "ref": <the row's ref>}``,
so Frappe does not log it a second time with the request in the traceback.

Every path here needs a body ``parse_json`` can read, so the fixture uses a
shim that reads bytes. Frappe 16.17.5's ``parse_json`` does not, so since
the ruling of 7 Dec a real request is refused with 400, with no row and no
post (``test_t473b_relay_refusal.py``): these paths are unreachable on a
real request.

DB-free; ``requests.post`` is a stub. No test opens a socket.
"""


import t490_std_webhook as std
import json
from unittest.mock import MagicMock

import pytest
import requests

SECRET = "relay-row-secret-5150"
KEY = "sk-relay-ROW-8888"
PROMPT = "the private relay prompt 6061"
ANSWER_TEXT = "the provider answer text 7072"
TITLE = "AI provider error (openai relay)"


@pytest.fixture()
def fm(monkeypatch):
    import frappe

    payload = json.dumps({"prompt": PROMPT}).encode()
    # TASKS-490 A4: the relay is signed the Standard Webhooks way now.
    headers = std.header_mock(payload)
    request = MagicMock(name="request")
    request.get_data.return_value = payload
    key_doc = MagicMock(name="third_party_api")
    key_doc.get_password.return_value = KEY

    monkeypatch.setattr(
        frappe, "logger", MagicMock(return_value=MagicMock()), raising=False
    )
    monkeypatch.setattr(frappe, "log_error", MagicMock(name="log_error"), raising=False)
    monkeypatch.setattr(frappe.db, "get_single_value", MagicMock(return_value=1))
    monkeypatch.setattr(frappe.local, "response", {}, raising=False)
    monkeypatch.setattr(frappe.local, "message_log", [], raising=False)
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
    frappe._t473b_key_doc = key_doc
    return frappe


def _answer(status, body):
    """A requests.Response-like answer; ``body`` None means not JSON."""
    resp = MagicMock(name="response")
    resp.status_code = status
    if body is None:
        resp.json.side_effect = json.JSONDecodeError("no json", "<html>", 0)
    else:
        resp.json.return_value = body
    return resp


@pytest.fixture()
def relay(monkeypatch):
    from raven_ai_agent.api import openai_webhook

    post = MagicMock(name="requests.post")
    post.return_value = _answer(
        200, {"choices": [{"message": {"content": ANSWER_TEXT}}]}
    )
    monkeypatch.setattr(openai_webhook.requests, "post", post)
    return openai_webhook, post


def _rows(fm):
    return [c.kwargs for c in fm.log_error.call_args_list]


def _assert_clean(row):
    text = f"{row.get('title')}\n{row.get('message')}"
    for needle in (KEY, SECRET, PROMPT, ANSWER_TEXT, "Bearer", "https://"):
        assert needle not in text, needle


def _assert_one_row(fm, status):
    rows = _rows(fm)
    assert len(rows) == 1, rows
    row = rows[0]
    assert row["title"] == TITLE
    msg = row["message"]
    assert "provider: openai relay\n" in msg and "model: gpt-4\n" in msg
    assert f"status: {status}\n" in msg
    _assert_clean(row)
    return msg.split("ref: ")[1].split("\n")[0]


def _assert_failed_answer(fm, out, ref):
    assert out == {"status": "failed", "reason": "AI provider error", "ref": ref}
    assert fm.local.response["http_status_code"] == 502


class TestRaisingFailuresAreOneRowAndAPlainStatus:
    @pytest.mark.parametrize(
        "exc, status",
        [
            (requests.ConnectionError(f"to https://x {KEY}"), "error"),
            (requests.Timeout(f"slow {PROMPT}"), "timeout"),
        ],
        ids=["connection", "timeout"],
    )
    def test_the_post_raises(self, fm, relay, exc, status, monkeypatch):
        from raven_ai_agent.api import retry

        monkeypatch.setattr(retry.time, "sleep", lambda s: None)  # TASKS-490 A5
        monkeypatch.setattr(retry, "site_retries", lambda: 3)
        mod, post = relay
        post.side_effect = exc
        out = mod.handler()
        ref = _assert_one_row(fm, status)
        _assert_failed_answer(fm, out, ref)
        # TASKS-490 A5: a timeout is retried (1 + 3); a connection error with
        # no sign that the connection was never opened is not.
        assert post.call_count == (4 if status == "timeout" else 1)

    def test_an_ok_answer_that_is_not_json(self, fm, relay):
        mod, post = relay
        post.return_value = _answer(200, None)
        out = mod.handler()
        ref = _assert_one_row(fm, "parse error")
        _assert_failed_answer(fm, out, ref)

    def test_an_error_answer_that_is_not_json_is_still_one_row(self, fm, relay):
        mod, post = relay
        post.return_value = _answer(502, None)
        out = mod.handler()
        ref = _assert_one_row(fm, "HTTP 502")
        _assert_failed_answer(fm, out, ref)

    def test_a_key_that_cannot_be_read_is_one_not_configured_row(self, fm, relay):
        mod, post = relay

        def fails(*a, **kw):
            fm.local.message_log.append("Failed to decrypt key")
            raise RuntimeError(f"decrypt {KEY}")

        fm.local.message_log.append("kept")
        fm._t473b_key_doc.get_password.side_effect = fails
        out = mod.handler()
        ref = _assert_one_row(fm, "not configured")
        _assert_failed_answer(fm, out, ref)
        assert not post.called
        assert fm.local.message_log == ["kept"]


class TestErrorAnswersStillReachTheCaller:
    @pytest.mark.parametrize("status", [400, 401, 404, 429, 500])
    def test_one_row_and_the_answer_unchanged(self, fm, relay, status):
        mod, post = relay
        body = {"error": {"message": "provider says no", "code": status}}
        post.return_value = _answer(status, body)
        out = mod.handler()
        _assert_one_row(fm, f"HTTP {status}")
        assert out == body
        assert "http_status_code" not in fm.local.response
        assert post.call_count == 1


class TestUnchangedOtherwise:
    def test_success_writes_no_row_and_returns_the_answer(self, fm, relay):
        mod, post = relay
        out = mod.handler()
        assert out == {"choices": [{"message": {"content": ANSWER_TEXT}}]}
        assert not fm.log_error.called
        assert "http_status_code" not in fm.local.response
        kw = post.call_args.kwargs
        assert kw["headers"]["Authorization"] == f"Bearer {KEY}"
        assert kw["json"] == {
            "model": "gpt-4",
            "messages": [{"role": "user", "content": PROMPT}],
        }

    def test_a_bad_signature_is_refused_as_before_with_no_row(self, fm, relay):
        # TASKS-475 G.3: a plain 401 now instead of a raise; still no row.
        mod, post = relay
        fm.get_request_header.headers["webhook-signature"] = "v1," + "0" * 44
        assert mod.handler()["reason"] == "invalid signature"
        assert fm.local.response["http_status_code"] == 401
        assert not post.called and not fm.log_error.called

    def test_each_failure_gets_its_own_ref(self, fm, relay):
        mod, post = relay
        post.side_effect = requests.ConnectionError("x")
        refs = []
        for i in range(2):  # TASKS-490 A4: a fresh webhook-id per delivery
            fm.get_request_header.headers = std.sign(
                fm.request.get_data(), webhook_id=f"msg_invented_{i}"
            )
            refs.append(mod.handler()["ref"])
        assert len(set(refs)) == 2 and len(_rows(fm)) == 2
