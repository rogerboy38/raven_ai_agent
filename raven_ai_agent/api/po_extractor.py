"""
PO Extractor Automation
Automatically extracts PO data when PDF is attached to Sales Order

Best Practices:
- Use doc_events hook on File
- Process in background with frappe.enqueue
- Store results in custom fields
"""
import frappe
from raven_ai_agent.api.app_log import app_logger  # TASKS-490 A1
import json
from datetime import datetime

from raven_ai_agent.api import agent_role
from raven_ai_agent.api import retry  # TASKS-490 review 4


def setup_hooks():
    """
    Configure hooks for PO extraction
    
    Add to hooks.py:
    ----
    doc_events = {
        "File": {
            "after_insert": "raven_ai_agent.api.po_extractor.on_file_added"
        }
    }
    """
    pass


def on_file_added(doc, method):
    """
    Triggered when a new file is added
    Checks if it's a PDF attached to a Sales Order
    """
    # Check if file is PDF
    if not doc.file_url:
        return
    
    file_ext = doc.file_url.lower().split('.')[-1] if '.' in doc.file_url else ''
    if file_ext != 'pdf':
        return
    
    # Check if attached to Sales Order
    if doc.attached_to_doctype == 'Sales Order':
        # TASKS-475c ruling 1: only when the uploader holds AI Agent User (or
        # System Manager): the session user at insert, who made the upload.
        # Without it: nothing queued, no message, no row, no settings read.
        if not agent_role.holds_agent_role():
            return
        # TASKS-475 G.1: AI Agent Settings.enabled before anything is queued.
        # The checks above read no settings, so any other File reads none and
        # writes no row. Off: nothing queued, nothing shown. A switch that
        # cannot be read: one Error Log row (E.4), nothing queued.
        from raven_ai_agent.api import ai_settings

        if not ai_settings.job_may_run():
            return
        # TASKS-475b ruling 1: the job body, not the whitelisted entry (which
        # checks the caller's role and read permission).
        frappe.enqueue(
            "raven_ai_agent.api.po_extractor.run_po_extraction",
            file_docname=doc.name,
            sales_order_name=doc.attached_to_name,
            timeout=300,
            queue="long"
        )
        frappe.msgprint("PO extraction started in background")


@frappe.whitelist()
@retry.one_episode  # TASKS-490 review 4
def extract_po_from_attachment(file_docname, sales_order_name):
    """
    Extract PO data from attachment (direct API call)

    TASKS-475b ruling 1: the caller must hold AI Agent User or System
    Manager; checked first, before the switch and any read (403 otherwise).
    TASKS-475d ruling 2: then write permission on that Sales Order, read
    permission on that File, and that File attached to that Sales Order.
    """
    agent_role.require_agent_role()
    # TASKS-475d rulings 2 and 3 (were 475c ruling 2's read checks): 403
    # before the switch and before anything is read, written or queued. The
    # File's attachment fields are read only after the Sales Order write and
    # File read checks. One sentence for every refusal, so a missing, refused
    # or elsewhere-attached File (or a missing or refused Sales Order) look
    # the same.
    # TASKS-475d (d): the checks are booleans, in this order and
    # short-circuiting (no File read when the Sales Order check fails, no
    # attachment read when the File check fails), and every refusal is
    # raised from the one line below, so Frappe's traceback (``exc``) is the
    # same for every kind of refusal.
    allowed = (
        agent_role.may("Sales Order", sales_order_name, "write")
        and agent_role.may("File", file_docname, "read")
        and agent_role.is_attached_to(file_docname, "Sales Order", sales_order_name)
    )
    if not allowed:
        agent_role.refuse(agent_role.EXTRACTION_REFUSAL)
    return run_po_extraction(file_docname, sales_order_name)


def run_po_extraction(file_docname, sales_order_name):
    """
    Extract PO data from attachment (background job; not whitelisted)
    """
    # TASKS-475 G.1: the switch first, also for a job queued before the agent
    # was switched off and for a direct API call: nothing is read, no
    # provider is called and the Sales Order is not touched.
    from raven_ai_agent.api import ai_settings

    off = ai_settings.api_switched_off()
    if off is not None:
        return off
    try:
        # Get file
        file_doc = frappe.get_doc("File", file_docname)
        
        # Get Sales Order
        so = frappe.get_doc("Sales Order", sales_order_name)
        
        # Extract using MultimodalIngest
        from raven_ai_agent.api.multimodal_ingest import MultimodalIngest
        
        ingest = MultimodalIngest(user=so.owner)
        
        result = ingest.ingest_file(
            file_doc.file_url,
            "application/pdf",
            "Extract: PO number, customer, items with quantities and prices, total, delivery address"
        )
        
        # Store results in Sales Order custom fields
        if "error" not in result:
            # Create/update extraction data
            extraction_data = {
                "po_number": result.get("po_number"),
                "customer": result.get("customer"),
                "date": result.get("date"),
                "items": result.get("items", []),
                "total": result.get("total"),
                "address": result.get("address"),
                "extracted_at": frappe.utils.now(),
                "file_name": file_doc.file_name
            }
            
            # Save to custom field (if exists) or create a child table entry
            try:
                so.po_extraction_data = json.dumps(extraction_data)
                so.po_extracted = 1
                so.po_extraction_status = "Success"
                so.save(ignore_permissions=True)
                frappe.db.commit()
            except Exception as e:
                app_logger().error(f"Failed to save extraction: {type(e).__name__}")
            
            # Notify via Raven
            notify_user(so, extraction_data, result)
            
            return {"status": "success", "data": extraction_data}
        else:
            # Handle error
            so.po_extraction_status = "Failed"
            so.po_extraction_error = result.get("error")
            so.save(ignore_permissions=True)
            frappe.db.commit()
            
            return {"status": "error", "message": result.get("error")}
            
    except Exception as e:
        app_logger().error(f"PO Extraction failed: {type(e).__name__}")
        return {"status": "error", "message": str(e)}


def notify_user(sales_order, extraction_data, raw_result):
    """
    Send notification to user via Raven or Inbox
    """
    message = f"""
📄 **PO Extraction Complete**

**Sales Order:** {sales_order.name}
**Customer:** {extraction_data.get('customer')}
**PO Number:** {extraction_data.get('po_number')}
**Date:** {extraction_data.get('date')}
**Total:** {extraction_data.get('total')}

**Items:**
{chr(10).join([f"- {item.get('product', item.get('item', 'N/A'))}: {item.get('quantity', item.get('qty', 0))} x {item.get('price_per_unit', item.get('rate', 0))}" for item in extraction_data.get('items', [])])}

**Delivery Address:** {extraction_data.get('address', 'N/A')}
    """
    
    # Try to send via Raven
    try:
        from raven_ai_agent.api.raven_client import send_message
        send_message(
            recipient=sales_order.owner,
            message=message,
            reference_doctype="Sales Order",
            reference_docname=sales_order.name
        )
    except:
        # Fallback to Inbox
        # TASKS-511 F10: the global flag is put back as it was, whatever happens
        previous = frappe.flags.ignore_permissions
        frappe.flags.ignore_permissions = True
        try:
            notification = frappe.get_doc({
                "doctype": "Notification Log",
                "subject": f"PO Extraction - {sales_order.name}",
                "content": message,
                "for_user": sales_order.owner,
                "type": "Info",
                "document_type": "Sales Order",
                "document_name": sales_order.name
            })
            notification.insert(ignore_permissions=True)
            frappe.db.commit()
        finally:
            frappe.flags.ignore_permissions = previous


@frappe.whitelist()
def validate_po_against_so(sales_order_name):
    """
    Compare extracted PO data with Sales Order items
    """
    agent_role.require_agent_role()
    agent_role.require_read("Sales Order", sales_order_name)  # TASKS-475c ruling 2
    so = frappe.get_doc("Sales Order", sales_order_name)
    
    # Get extracted data
    if not so.po_extraction_data:
        return {"error": "No extraction data found"}
    
    import json
    po_data = json.loads(so.po_extraction_data)
    
    # Compare items
    validation = {
        "po_items": po_data.get("items", []),
        "so_items": [],
        "matches": [],
        "differences": []
    }
    
    # Get SO items
    for item in so.items:
        validation["so_items"].append({
            "item_code": item.item_code,
            "item_name": item.item_name,
            "qty": item.qty,
            "rate": item.rate,
            "amount": item.amount
        })
    
    # Simple comparison
    po_total = 0
    for po_item in po_data.get("items", []):
        po_qty = float(po_item.get("quantity", po_item.get("qty", 0)))
        po_price = float(po_item.get("price_per_unit", po_item.get("rate", 0)))
        po_total += po_qty * po_price
    
    so_total = so.total
    
    validation["summary"] = {
        "po_total": po_total,
        "so_total": so_total,
        "difference": abs(po_total - so_total),
        "match": abs(po_total - so_total) < 1  # Within $1 tolerance
    }
    
    return validation


# API for manual trigger
@frappe.whitelist()
def manual_extract(sales_order_name):
    """
    Manually trigger PO extraction for a Sales Order
    """
    # TASKS-475b ruling 1: the role first (403), before the switch.
    agent_role.require_agent_role()
    # TASKS-475d ruling 2 (was 475c's read): write permission on that Sales
    # Order, before the switch (its File list below is Frappe's
    # permission-checked get_list of that Sales Order's attachments).
    agent_role.require_write(
        "Sales Order", sales_order_name, agent_role.EXTRACTION_REFUSAL
    )
    # TASKS-475 G.1: the switch next; off queues nothing.
    from raven_ai_agent.api import ai_settings

    off = ai_settings.api_switched_off()
    if off is not None:
        return off
    # Find PDF attachments
    files = frappe.get_list("File", 
        filters={
            "attached_to_doctype": "Sales Order",
            "attached_to_name": sales_order_name,
            "file_url": ["like", "%.pdf"]
        },
        fields=["name", "file_url", "file_name"]
    )
    
    if not files:
        return {"error": "No PDF found"}
    
    # Trigger extraction
    frappe.enqueue(
        "raven_ai_agent.api.po_extractor.run_po_extraction",
        file_docname=files[0].name,
        sales_order_name=sales_order_name,
        timeout=300,
        queue="long"
    )
    
    return {"status": "queued", "file": files[0]}
