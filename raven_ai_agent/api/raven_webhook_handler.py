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

# TASKS-475d ruling 5: the two unsigned guest handlers (handle_webhook and
# handle_sales_order_webhook) stay guest endpoints but refuse unless signed,
# with the OpenAI relay's own scheme and code (api/openai_webhook.py): the
# site config's ``webhook_secret`` absent -> 503 (nothing else read); then an
# ``X-Signature`` header equal to the HMAC-SHA256 hex of the raw body
# (constant-time compare), missing or wrong -> 401. Only then the handler's
# own body runs. A refusal writes no row and shows no message.
from raven_ai_agent.api import openai_webhook as _relay

WEBHOOK_NOT_CONFIGURED = {"status": "refused", "reason": "webhook not configured"}
WEBHOOK_UNSIGNED = {"status": "refused", "reason": "invalid signature"}


def _unsigned_refusal():
    """None for a signed request; else the refusal body (503 or 401)."""
    secret = _relay._webhook_secret()
    if secret is None:
        return _relay._refuse(503, WEBHOOK_NOT_CONFIGURED)
    payload = frappe.request.get_data()
    if not _relay._signature_ok(secret, payload):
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

@frappe.whitelist(allow_guest=True)
def handle():
    # Verify secret if needed
    secret = frappe.get_request_header("X-Raven-Secret")
    if secret != frappe.conf.raven_webhook_secret:
        frappe.throw("Invalid secret", frappe.AuthenticationError)
    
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
        # In your hooks.py or custom app
from frappe import whitelist

@whitelist(allow_guest=True)
def handle_sales_order_webhook():
    refused = _unsigned_refusal()  # TASKS-475d ruling 5, before the body
    if refused is not None:
        return refused
    # 1. Verify request
    verify_webhook()
    
    # 2. Get payload
    payload = frappe.request.get_json()
    so_name = payload.get('name')
    
    # 3. Process based on workflow state
    if payload.get('workflow_state') == 'Submitted':
        create_installation_project(payload)
        reserve_inventory(so_name)
        notify_team(payload)
    
    return {"success": True}

@whitelist(allow_guest=True)
def create_installation_project(payload):
    """Create project in Project Management tool"""
    project = frappe.get_doc({
        'doctype': 'Project',
        'project_name': f"Installation - {payload['customer']}",
        'expected_start_date': payload['delivery_date'],
        'sales_order': payload['name']
    }).insert()
    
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

