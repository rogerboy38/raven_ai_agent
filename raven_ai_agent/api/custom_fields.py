"""
Custom Fields - Auto-create fields on app install
Best for Frappe Cloud deployment (no bench access needed)
"""
import frappe


def create_po_extraction_fields():
    """
    Create custom fields for Sales Order PO extraction
    
    Run this on app install or manually
    """
    print("[raven_ai_agent] Creating PO extraction fields...")
    
    fields = [
        {
            "dt": "Sales Order",
            "fieldname": "customer_po_file",
            "fieldtype": "Link",
            "label": "Customer PO",
            "description": "Linked Customer PO PDF from Drive",
            "options": "File",
            "insert_after": "customer",
            "read_only": 1,
            "module": "Raven AI Agent"
        },
        {
            "dt": "Sales Order",
            "fieldname": "po_extraction_data",
            "fieldtype": "Small Text",
            "label": "PO Extraction Data",
            "description": "JSON data extracted from PO PDF",
            "insert_after": "customer",
            "hidden": 1,
            "module": "Raven AI Agent"
        },
        {
            "dt": "Sales Order",
            "fieldname": "po_extracted",
            "fieldtype": "Check",
            "label": "PO Extracted",
            "description": "Check if PO data has been extracted from attached PDF",
            "insert_after": "po_extraction_data",
            "module": "Raven AI Agent"
        },
        {
            "dt": "Sales Order",
            "fieldname": "po_extraction_status",
            "fieldtype": "Select",
            "label": "PO Extraction Status",
            "options": "Pending\nSuccess\nFailed",
            "default": "Pending",
            "insert_after": "po_extracted",
            "module": "Raven AI Agent"
        },
        {
            "dt": "Sales Order",
            "fieldname": "po_extraction_error",
            "fieldtype": "Small Text",
            "label": "PO Extraction Error",
            "hidden": 1,
            "insert_after": "po_extraction_status",
            "module": "Raven AI Agent"
        }
    ]
    
    for field in fields:
        # Check if field already exists
        field_id = f"{field['dt']}-{field['fieldname']}"
        try:
            if not frappe.db.exists("Custom Field", field_id):
                doc = frappe.get_doc({
                    "doctype": "Custom Field",
                    "dt": field["dt"],
                    "dtype": field["fieldtype"],
                    "fieldname": field["fieldname"],
                    "label": field["label"],
                    "description": field.get("description"),
                    "insert_after": field.get("insert_after"),
                    "hidden": field.get("hidden", 0),
                    "options": field.get("options"),
                    "default": field.get("default"),
                    "module": field.get("module"),
                    "is_system_generated": 0
                })
                doc.insert(ignore_permissions=True)
                print(f"[raven_ai_agent] Created custom field: {field['fieldname']}")
            else:
                print(f"[raven_ai_agent] Custom field already exists: {field['fieldname']}")
        except Exception as e:
            print(f"[raven_ai_agent] Error creating field {field['fieldname']}: {type(e).__name__}")
    
    frappe.db.commit()
    print("[raven_ai_agent] PO extraction custom fields created successfully!")


def create_pedimento_fields():
    """
    Create custom fields for Sales Invoice Pedimento upload (Phase 10.2.2)
    """
    
    fields = [
        {
            "dt": "Sales Invoice",
            "fieldname": "pedimento_file",
            "fieldtype": "Link",
            "label": "Pedimento File",
            "description": "Linked Pedimento PDF from Drive",
            "options": "File",
            "insert_after": "customer",
            "read_only": 1,
            "module": "Raven AI Agent"
        }
    ]
    
    for field in fields:
        # Check if field already exists
        if not frappe.db.exists("Custom Field", f"{field['dt']}-{field['fieldname']}"):
            doc = frappe.get_doc({
                "doctype": "Custom Field",
                "dt": field["dt"],
                "dtype": field["fieldtype"],
                "fieldname": field["fieldname"],
                "label": field["label"],
                "description": field.get("description"),
                "insert_after": field.get("insert_after"),
                "hidden": field.get("hidden", 0),
                "options": field.get("options"),
                "default": field.get("default"),
                "module": field.get("module"),
                "is_system_generated": 0
            })
            doc.insert(ignore_permissions=True)
            print(f"Created: {field['dt']}-{field['fieldname']}")
    
    frappe.db.commit()
    print("Pedimento custom fields created successfully!")


def delete_pedimento_fields():
    """
    Remove Sales Invoice Pedimento fields on app uninstall
    """
    fields_to_remove = [
        "pedimento_file"
    ]
    
    for field in fields_to_remove:
        cf_name = f"Sales Invoice-{field}"
        if frappe.db.exists("Custom Field", cf_name):
            frappe.delete_doc("Custom Field", cf_name)
            print("Deleted: one custom field")  # TASKS-493 R5: no fieldname
    
    frappe.db.commit()
    print("Pedimento custom fields removed!")


def delete_po_extraction_fields():
    """
    Remove custom fields on app uninstall
    """
    fields_to_remove = [
        "customer_po_file",
        "po_extraction_data",
        "po_extracted", 
        "po_extraction_status",
        "po_extraction_error"
    ]
    
    for field in fields_to_remove:
        cf_name = f"Sales Order-{field}"
        if frappe.db.exists("Custom Field", cf_name):
            frappe.delete_doc("Custom Field", cf_name)
            print("Deleted: one custom field")  # TASKS-493 R5: no fieldname
    
    frappe.db.commit()
    print("Custom fields removed!")
