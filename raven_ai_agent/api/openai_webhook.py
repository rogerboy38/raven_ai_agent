"""
V13.6.0 P3 Migration: openai_webhook.handler
Original Server Script: openai_webhook.handler
Type: Whitelisted API
"""

import frappe
import hmac
import hashlib
import requests

import frappe
import hmac
import hashlib
import requests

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
RELAY_PROVIDER = "openai relay"
RELAY_FAILED = {"status": "failed", "reason": "AI provider error"}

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


def _relay_switched_off():
    from raven_ai_agent.api import ai_settings

    if ai_settings.job_may_run():
        return None
    frappe.local.response["http_status_code"] = 503
    return dict(RELAY_OFF)


@frappe.whitelist(allow_guest=True)  # Allow OpenAI to call this
def handler():
    off = _relay_switched_off()
    if off is not None:
        return off

    # Security: Verify HMAC signature
    secret = frappe.get_conf().webhook_secret
    signature = frappe.get_request_header("X-Signature")
    payload = frappe.request.get_data()
    
    computed_sig = hmac.new(
        secret.encode(),
        payload,
        hashlib.sha256
    ).hexdigest()
    
    if not hmac.compare_digest(signature, computed_sig):
        frappe.throw("Invalid signature", frappe.AuthenticationError)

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
    try:
        response = requests.post(
            "https://api.openai.com/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json"
            },
            json={
                "model": RELAY_MODEL,
                "messages": [{"role": "user", "content": data.get("prompt")}]
            }
        )
    except Exception as exc:
        _log_relay_failure(exc, ref)
        return _relay_failed(ref)

    logged = False
    code = getattr(response, "status_code", None)
    if isinstance(code, int) and code >= 400:
        _log_relay_failure(RelayHTTPError(), ref, status=f"HTTP {code}")
        logged = True
    try:
        return response.json()
    except Exception as exc:
        if not logged:
            _log_relay_failure(exc, ref)
        return _relay_failed(ref)

def get_openai_key():
    return frappe.get_doc("Third Party API", "OpenAI").get_password("api_key")
