"""
V13.6.0 P3 Migration: Raven Webhook Handlers
Original Server Scripts: /api/method/raven_webhook_handler.handle, Raven Webhook Handler Script
Type: Whitelisted APIs
"""

import frappe
from raven_ai_agent.api import error_rows

# ============================================================
# Handler 1: /api/method/raven_webhook_handler.handle
# ============================================================

from frappe import whitelist
import frappe

# TASKS-475d ruling 5: the unsigned guest handler handle_webhook stays a guest
# endpoint but refuses unless signed (ruling (b) removed the other one,
# handle_sales_order_webhook, whose body called functions defined nowhere),
# with the OpenAI relay's own scheme and code (api/openai_webhook.py): the
# site config's ``webhook_secret`` absent -> 503 (nothing else read); then an
# ``X-Signature`` header equal to the HMAC-SHA256 hex of the raw body
# (constant-time compare), missing or wrong -> 401. Only then the handler's
# own body runs. A refusal writes no row and shows no message.
# TASKS-493 A4: the key is now its own, ``raven_handle_webhook_secret``.
import hmac

from raven_ai_agent.api import openai_webhook as _relay
from raven_ai_agent.api.x_signature import x_signature_ok  # TASKS-490 A4: moved, unchanged

WEBHOOK_NOT_CONFIGURED = {"status": "refused", "reason": "webhook not configured"}
WEBHOOK_UNSIGNED = {"status": "refused", "reason": "invalid signature"}

# TASKS-493 A4: handle_webhook's own key. The relay alone keeps
# ``webhook_secret`` (in the ``whsec_`` form of Standard Webhooks).
HANDLE_WEBHOOK_SECRET_KEY = "raven_handle_webhook_secret"


def _handle_webhook_secret():
    """The site config's ``raven_handle_webhook_secret`` as bytes; None when
    it is not set (missing, None, empty or blank, or not a string)."""
    try:
        secret = getattr(frappe.get_conf(), HANDLE_WEBHOOK_SECRET_KEY, None)
    except Exception:
        return None
    if not isinstance(secret, str) or not secret.strip():
        return None
    return secret.encode()


def _unsigned_refusal():
    """None for a signed request; else the refusal body (503 or 401).

    TASKS-493 A4: the key is ``raven_handle_webhook_secret``; unset -> 503
    (nothing else read). The X-Signature scheme is unchanged."""
    secret = _handle_webhook_secret()
    if secret is None:
        return _relay._refuse(503, WEBHOOK_NOT_CONFIGURED)
    payload = frappe.request.get_data()
    if not x_signature_ok(secret, payload):
        return _relay._refuse(401, WEBHOOK_UNSIGNED)
    return None


@frappe.whitelist(allow_guest=True)
def handle_webhook(**kwargs):
    refused = _unsigned_refusal()  # TASKS-475d ruling 5, before the body
    if refused is not None:
        return refused
    try:
        data = frappe.request.get_json()
        
        # Validate the request if needed
        # Process the webhook data
        
        return {"success": True, "message": "Webhook processed"}
    except Exception as e:
        error_rows.log_error(title="Raven Webhook Error")
        return {"success": False, "error": str(e)}

# ============================================================
# Handler 2: Raven Webhook Handler Script
# ============================================================

# TASKS-475d ruling (c): ``handle`` keeps its own secret and header (the
# site config's ``raven_webhook_secret``, the ``X-Raven-Secret`` header),
# compared with the relay's constant-time compare (``hmac.compare_digest``,
# as in api/openai_webhook.py), and refuses with the relay's ``_refuse``:
# ``raven_webhook_secret`` unset, empty or blank -> 503 (nothing else read);
# the header missing, empty or different -> 401. No request passes without a
# secret. A refusal writes no row, shows no message and reads no body.
def _raven_secret_refusal():
    """None when the header carries the site's secret; else the refusal."""
    try:
        expected = getattr(frappe.get_conf(), "raven_webhook_secret", None)
    except Exception:
        expected = None
    if not isinstance(expected, str) or not expected.strip():
        return _relay._refuse(503, WEBHOOK_NOT_CONFIGURED)
    try:
        given = frappe.get_request_header("X-Raven-Secret")
    except Exception:
        given = None
    if not isinstance(given, str) or not given:
        return _relay._refuse(401, WEBHOOK_UNSIGNED)
    if not hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8")):
        return _relay._refuse(401, WEBHOOK_UNSIGNED)
    return None


@frappe.whitelist(allow_guest=True)
def handle():
    refused = _raven_secret_refusal()  # TASKS-475d ruling (c), before the body
    if refused is not None:
        return refused
    
    data = frappe.request.get_json()
    # Process your webhook data here
    
    return {"status": "success"}
def validate(doc, method):
    # Auto-set the webhook handler link in child table
    for row in doc.get("trigger_events", []):
        if not row.webhook_handler:
            row.webhook_handler = doc.name
    
    # Validate at least one trigger is enabled
    if not any(row.enabled for row in doc.get("trigger_events", [])):
        frappe.throw("Please enable at least one trigger event", title="Configuration Error")

# TASKS-475e ruling 3: the guest create_installation_project is removed (no
# longer web-callable, and nothing in the app, its JS, hooks or fixtures, or
# the other bench apps called it).

# In hooks.py
def handle_sales_order(doc, method):
    if doc.doctype == 'Sales Order' and doc.workflow_state == 'Submitted':
        frappe.enqueue(
            'your_app.webhooks.process_sales_order',
            sales_order=doc.name
        )

def process_sales_order(sales_order):
    doc = frappe.get_doc('Sales Order', sales_order)
    
    payload = {
        'event': 'order_submitted',
        'order_id': doc.name,
        'customer': doc.customer_name,
        'amount': doc.grand_total
    }
    
    # Send to Raven or external system
    frappe.make_post_request(
        url='https://your-endpoint.com/webhook',
        data=payload,
        headers={'Authorization': 'Bearer your-token'}
    )

