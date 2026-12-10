"""
V13.6.0 P3 Migration: openai_webhook.handler
Original Server Script: openai_webhook.handler
Type: Whitelisted API
"""

import base64
import binascii
import hashlib
import hmac
import time

import frappe
import requests
from raven_ai_agent.api import retry  # TASKS-490 review 4

# TASKS-473 F.3: the relay obeys AI Agent Settings.enabled. Off (or a switch
# that cannot be read) is refused with a plain status before anything is
# read from the request: no signature check, no key read, nothing relayed.
RELAY_OFF = {"status": "refused", "reason": "AI agent switched off"}

# TASKS-473b point 6: a provider failure writes ONE logged row (E.5 style:
# status, model, ref; no secret, no body). An HTTP error answer is still
# returned to the caller as before; a failure that used to raise (no key,
# no connection, a timeout, an answer that is not JSON) answers this plain
# status with the row's ref instead, so Frappe does not log it a second time
# with the request in the traceback.
RELAY_MODEL = "gpt-4"
RELAY_READ_TIMEOUT = 60.0  # TASKS-490 A5: it had none
RELAY_PROVIDER = "openai relay"
RELAY_FAILED = {"status": "failed", "reason": "AI provider error"}


def relay_retryable(exc) -> bool:
    """TASKS-493 A8: what the relay's ``requests`` path retries.

    ``retry.is_retryable`` without any TLS failure. requests raises a TLS
    handshake failure and a TLS failure after the connection opened in the
    same shape (``SSLError`` <- ``MaxRetryError`` <- urllib3 ``SSLError``
    <- ``ssl.SSLError``), so neither is retried here. A failure after open
    (``ProtocolError`` / reset under ``ConnectionError``,
    ``ChunkedEncodingError``) is already not retried by ``is_retryable``;
    connect failures (DNS, refused, unreachable, connect timeout) and
    timeouts still are. Reads classes only."""
    if any(
        "SSLError" in {c.__name__ for c in type(e).__mro__}
        for e in retry.chain(exc)
    ):
        return False
    return retry.is_retryable(exc)

# TASKS-473b (ruling of 7 Dec, relay honest refusal): a body the relay cannot
# read as a JSON object with a prompt (bytes that parse_json leaves unparsed,
# invalid JSON, not an object, no prompt) is refused with HTTP 400 and this
# plain status: no key read, no provider call, no row. The relay passes
# request.get_data() (bytes) and Frappe's parse_json parses only str, so a
# real request is refused here. The bytes are deliberately NOT decoded: the
# relay stays non-relaying (its removal is a backlog point).
RELAY_BAD_REQUEST = {"status": "refused", "reason": "bad request"}


class RelayHTTPError(Exception):
    """The provider answered with an HTTP error status."""


def _log_relay_failure(exc, ref, status=None):
    from raven_ai_agent.api import llm_call

    llm_call.log_provider_error(RELAY_PROVIDER, RELAY_MODEL, exc, ref, status=status)


def _relay_failed(ref):
    frappe.local.response["http_status_code"] = 502
    return dict(RELAY_FAILED, ref=ref)


def _read_body(payload):
    """The parsed body if it is a JSON object with a prompt, else None."""
    try:
        data = frappe.parse_json(payload)
    except Exception:
        return None
    if not isinstance(data, dict) or data.get("prompt") in (None, ""):
        return None
    return data


def _bad_request():
    frappe.local.response["http_status_code"] = 400
    return dict(RELAY_BAD_REQUEST)


# TASKS-475 G.3: an unsigned request and a site without a secret are refused
# with a plain status and no Error Log row (they used to raise: a 500 and a
# row each time, and the row's traceback carried the request).
#
# TASKS-490 A4: the signature is Standard Webhooks, as OpenAI documents it
# for its webhooks (OpenAI's "Webhooks" guide, which defers to the Standard
# Webhooks specification v1.0.0; cross-checked with the installed openai SDK
# 2.44.0, ``openai/resources/webhooks/webhooks.py`` ``verify_signature``):
#
# - headers ``webhook-id``, ``webhook-timestamp`` (integer unix seconds) and
#   ``webhook-signature``, a space-separated list of ``v1,<base64>`` entries
#   (any one matching is enough; other versions are ignored);
# - the signed content is ``"<id>.<timestamp>.<raw body>"``, HMAC-SHA256,
#   base64 of the digest, compared in constant time;
# - the secret (site config ``webhook_secret``) is ``whsec_`` + base64, and
#   the key is the decoded remainder. A secret without the prefix, or whose
#   remainder does not decode, counts as not set (503);
# - a timestamp more than 300 s before or after now: refused (401);
# - replay: each ``webhook-id`` is recorded with an atomic SET NX EX in the
#   site's Redis for REPLAY_TTL seconds (longer than both sides of the
#   window); an id seen before: 401. A replay store that cannot be read or
#   written: refused as not configured (503), fail closed.
#
# Order: enabled (503 "AI agent switched off") -> secret (503 "relay not
# configured") -> headers, timestamp, signature on the RAW body (401
# "invalid signature") -> replay (401, or 503 when the store fails) -> a
# readable body (400 "bad request") -> the key -> the provider. No refusal
# writes a row or shows a message.
RELAY_NOT_CONFIGURED = {"status": "refused", "reason": "relay not configured"}
RELAY_UNSIGNED = {"status": "refused", "reason": "invalid signature"}

SECRET_PREFIX = "whsec_"
TOLERANCE = 300  # seconds, both ways
REPLAY_TTL = 600  # seconds: covers the whole +-TOLERANCE window
REPLAY_KEY = "raven_ai_agent:openai_webhook_id:{digest}"
MAX_ID_LENGTH = 256


def _refuse(code, body):
    frappe.local.response["http_status_code"] = code
    return dict(body)


def _webhook_secret():
    """The site's ``webhook_secret`` as bytes; None when it is not set.

    Only a non-empty string counts: a missing key, None, "" (or blank) and
    a value that is not a string are "not set".
    """
    try:
        secret = getattr(frappe.get_conf(), "webhook_secret", None)
    except Exception:
        return None
    if not isinstance(secret, str) or not secret.strip():
        return None
    return secret.encode()


def _standard_webhook_key():
    """The HMAC key from the site's ``webhook_secret`` (``whsec_`` + base64),
    or None when it is not set in that form (TASKS-490 A4)."""
    secret = _webhook_secret()
    if secret is None:
        return None
    text = secret.decode("utf-8").strip()
    if not text.startswith(SECRET_PREFIX):
        return None
    try:
        key = base64.b64decode(text[len(SECRET_PREFIX) :], validate=True)
    except (binascii.Error, ValueError):
        return None
    return key or None


def _header(name):
    try:
        value = frappe.get_request_header(name)
    except Exception:
        return None
    return value if isinstance(value, str) and value else None


def _standard_signature_ok(key, payload, now=None):
    """(True, webhook-id) when the Standard Webhooks headers sign this raw
    body inside the tolerance window; (False, None) otherwise. Never raises."""
    try:
        if not isinstance(payload, (bytes, bytearray)):
            return False, None
        webhook_id = _header("webhook-id")
        timestamp = _header("webhook-timestamp")
        signatures = _header("webhook-signature")
        if not (webhook_id and timestamp and signatures):
            return False, None
        if len(webhook_id) > MAX_ID_LENGTH or not timestamp.isdigit():
            return False, None
        now = int(time.time()) if now is None else int(now)
        if abs(now - int(timestamp)) > TOLERANCE:
            return False, None
        signed = b"%s.%s.%s" % (
            webhook_id.encode("utf-8"),
            timestamp.encode("ascii"),
            bytes(payload),
        )
        expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest())
        ok = False
        for entry in signatures.split():
            if entry.startswith("v1,") and hmac.compare_digest(
                entry[3:].encode("utf-8"), expected
            ):
                ok = True
        return (True, webhook_id) if ok else (False, None)
    except Exception:
        return False, None


def _first_sight(webhook_id):
    """True when this ``webhook-id`` was not seen in the last REPLAY_TTL
    seconds (and records it now, atomically); False when it was; None when
    the replay store cannot be used (the caller refuses: fail closed)."""
    try:
        cache = frappe.cache
        digest = hashlib.sha256(webhook_id.encode("utf-8")).hexdigest()
        key = cache.make_key(REPLAY_KEY.format(digest=digest))
        return cache.set(key, 1, ex=REPLAY_TTL, nx=True) is not None
    except Exception:
        return None


def _relay_switched_off():
    """RELAY_OFF (503) unless ``enabled`` reads 1. TASKS-490 A9 (VM3 479 m1):
    a guest call writes no row, so a switch that cannot be read is off with
    no settings row (``job_may_run`` wrote one per call)."""
    from raven_ai_agent.api import ai_settings

    try:
        on = ai_settings.is_enabled()
    except ai_settings.AISettingsUnavailable:
        on = False
    if on:
        return None
    frappe.local.response["http_status_code"] = 503
    return dict(RELAY_OFF)


@frappe.whitelist(allow_guest=True)  # Allow OpenAI to call this
@retry.one_episode  # TASKS-490 review 4
def handler():
    off = _relay_switched_off()
    if off is not None:
        return off

    # Security: Standard Webhooks signature (TASKS-490 A4; refusals as in
    # TASKS-475 G.3). No ``whsec_`` secret: 503, before the body is read. A
    # missing, wrong or stale signature, or a replayed id: 401. A replay
    # store that fails: 503. None writes a row, shows a message or calls the
    # provider.
    signing_key = _standard_webhook_key()
    if signing_key is None:
        return _refuse(503, RELAY_NOT_CONFIGURED)
    payload = frappe.request.get_data()
    ok, webhook_id = _standard_signature_ok(signing_key, payload)
    if not ok:
        return _refuse(401, RELAY_UNSIGNED)
    seen = _first_sight(webhook_id)
    if seen is None:
        return _refuse(503, RELAY_NOT_CONFIGURED)
    if not seen:
        return _refuse(401, RELAY_UNSIGNED)

    # Process OpenAI request
    data = _read_body(payload)
    if data is None:
        return _bad_request()

    from raven_ai_agent.api import ai_settings, llm_call

    ref = ai_settings.new_ref()
    shown = ai_settings.messages_shown()
    try:
        key = get_openai_key()
    except Exception as exc:
        # Frappe's own "Failed to decrypt key" message is not shown (F.5 (2)).
        ai_settings.forget_messages_since(shown)
        _log_relay_failure(exc, ref, status=llm_call.NOT_CONFIGURED)
        return _relay_failed(ref)
    from raven_ai_agent.api import retry
    from raven_ai_agent.providers import transport

    tries = []  # TASKS-490 review 7: the attempt that got the answer

    def _post(attempt):
        tries.append(attempt.number)
        return requests.post(
            "https://api.openai.com/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json"
            },
            json={
                "model": RELAY_MODEL,
                "messages": [{"role": "user", "content": data.get("prompt")}]
            },
            timeout=attempt.requests_timeout(RELAY_READ_TIMEOUT),
            # TASKS-490 A9 (485 m3): the certifi bundle, so
            # REQUESTS_CA_BUNDLE / CURL_CA_BUNDLE have no effect
            verify=transport.ca_bundle(),
        )

    try:
        # TASKS-490 A5: connection failures and timeouts retried by the one
        # helper (no progress line: not a chat path); an HTTP answer is not.
        response = retry.call(_post, retryable=relay_retryable)  # TASKS-493 A8
    except Exception as exc:
        _log_relay_failure(exc, ref)
        return _relay_failed(ref)

    def _answered(exc):
        # TASKS-490 review 7: a row about the answer carries the attempts
        # made to get it (earlier attempts may have failed to connect).
        exc._raven_attempts = tries[-1] if tries else 1
        return exc

    logged = False
    code = getattr(response, "status_code", None)
    if isinstance(code, int) and code >= 400:
        _log_relay_failure(_answered(RelayHTTPError()), ref, status=f"HTTP {code}")
        logged = True
    try:
        return response.json()
    except Exception as exc:
        if not logged:
            _log_relay_failure(_answered(exc), ref)
        return _relay_failed(ref)

def get_openai_key():
    return frappe.get_doc("Third Party API", "OpenAI").get_password("api_key")
