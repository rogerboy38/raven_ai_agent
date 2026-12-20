"""
V13.6.0 P3 Migration: leftovers of the Raven webhook handler module.

TASKS-553 item 3 (owner's ruling 108): the two guest webhook handlers,
``handle_webhook`` and ``handle``, are deleted with the helpers and
constants that served only them. Nothing in the app (hooks, fixtures, JS,
settings) called them. The functions below are not whitelisted.
"""

import frappe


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

