"""The ``X-Signature`` scheme of the Sales Order guest handler (TASKS-490 A4).

``sales_order_webhook.handler`` keeps its scheme: an ``X-Signature`` header
equal to the HMAC-SHA256 hex of the raw body, compared in constant time. The
code lived in the OpenAI relay (``api/openai_webhook.py``), which now uses
Standard Webhooks; it moved here unchanged so the handler keeps answering as
before. (``raven_webhook_handler.handle_webhook``, its other user, is deleted:
TASKS-553 item 3.)
"""

import hashlib
import hmac

import frappe


def x_signature_ok(secret, payload):
    """True only for an ``X-Signature`` equal to the body's HMAC-SHA256 hex."""
    try:
        signature = frappe.get_request_header("X-Signature")
        if not isinstance(signature, str) or not signature:
            return False
        if not isinstance(payload, (bytes, bytearray)):
            return False
        computed = hmac.new(secret, bytes(payload), hashlib.sha256).hexdigest()
        return hmac.compare_digest(signature.encode("utf-8"), computed.encode())
    except Exception:
        return False
