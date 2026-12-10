"""
V13.6.0 P3 Migration: Sales Order Webhook Handlers
Original Server Scripts: sales_order_webhook.handler, Sales Order Webhook Handler
Type: Whitelisted APIs
"""

import frappe
import hmac
import hashlib

# ============================================================
# Handler: sales_order_webhook.handler (Sales Order Webhook Handler)
# ============================================================

import frappe
import hmac
import hashlib

# TASKS-475e ruling 2: the guest endpoint refuses unless signed. Its own
# secret (the site config's ``so_webhook_secret``, as before) absent, empty,
# blank or not a string -> 503 (nothing else read); then the ``X-Signature``
# header must equal the HMAC-SHA256 hex of the raw body (its scheme as
# before), compared in constant time by the relay's own code
# (``api/x_signature.py``, moved out of the relay in TASKS-490 A4), missing or wrong -> 401. Both
# refusals go through the relay's ``_refuse``: no Error Log row, no message,
# no throw. Only then is the body parsed. The module used to define
# ``handler`` twice; the first (shadowed, never served) definition is gone.
from raven_ai_agent.api import openai_webhook as _relay
from raven_ai_agent.api.x_signature import x_signature_ok  # TASKS-490 A4: moved, unchanged

WEBHOOK_NOT_CONFIGURED = {"status": "refused", "reason": "webhook not configured"}
WEBHOOK_UNSIGNED = {"status": "refused", "reason": "invalid signature"}
WEBHOOK_NOT_AN_OBJECT = {"status": "refused", "reason": "body is not a JSON object"}


def _so_webhook_secret():
    """The site's ``so_webhook_secret`` as bytes; None when it is not set."""
    try:
        secret = frappe.get_site_config().get("so_webhook_secret")
    except Exception:
        return None
    if not isinstance(secret, str) or not secret.strip():
        return None
    return secret.encode("utf-8")


def _unsigned_refusal():
    """None for a signed request; else the refusal body (503 or 401)."""
    secret = _so_webhook_secret()
    if secret is None:
        return _relay._refuse(503, WEBHOOK_NOT_CONFIGURED)
    if not x_signature_ok(secret, frappe.request.get_data()):
        return _relay._refuse(401, WEBHOOK_UNSIGNED)
    return None


@frappe.whitelist(allow_guest=True)
def handler():
    # 1. Verify signature (TASKS-475e ruling 2), before the body
    refused = _unsigned_refusal()
    if refused is not None:
        return refused
    payload = frappe.request.get_data(as_text=True)

    # 2. Process payload. TASKS-490 A9 (485 m4): a body that is not a JSON
    # object (bad JSON, a list, a string, null...) is 400 with no row, like
    # the other refusals; before, it raised (500 and an Error Log row).
    try:
        data = frappe.parse_json(payload)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return _relay._refuse(400, WEBHOOK_NOT_AN_OBJECT)
    
    if data.get('event') == 'sales_order_submit':
        so_name = data.get('name')
        
        # Create project
        frappe.get_doc({
            'doctype': 'Project',
            'project_name': f"SO Installation - {so_name}",
            'sales_order': so_name,
            'expected_start_date': frappe.utils.today()
        }).insert(ignore_permissions=True)
        
        frappe.db.commit()
        
    return {'status': 'processed'}
