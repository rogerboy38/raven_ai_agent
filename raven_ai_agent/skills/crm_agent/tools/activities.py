"""
CRM Tools — Activities (ToDo, Event, CRM Note)
"""
from __future__ import annotations
from typing import Dict, Optional
import frappe
from raven_ai_agent.api import agent_role
from raven_ai_agent.api import ai_settings


@frappe.whitelist()
def create_todo(
    description: str,
    reference_type: Optional[str] = None,
    reference_name: Optional[str] = None,
    allocated_to: Optional[str] = None,
    date: Optional[str] = None,
    priority: str = "Medium",
) -> Dict:
    agent_role.require_agent_role()
    off = ai_settings.crm_switched_off()  # TASKS-501 A3: both switches
    if off:
        return off
    # TASKS-490 review 6: read on the document named as the reference,
    # missing and refused alike
    if reference_type or reference_name:
        refused = agent_role.refusal(reference_type, reference_name, "read")
        if refused:
            return {"ok": False, "error": refused}
    try:
        doc = frappe.get_doc({
            "doctype": "ToDo",
            "description": description,
            "reference_type": reference_type,
            "reference_name": reference_name,
            "allocated_to": allocated_to or frappe.session.user,
            "date": date,
            "priority": priority,
        })
        doc.insert(ignore_permissions=False)
        return {"ok": True, "name": doc.name}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@frappe.whitelist()
def schedule_event(
    subject: str,
    starts_on: str,
    ends_on: Optional[str] = None,
    reference_type: Optional[str] = None,
    reference_name: Optional[str] = None,
) -> Dict:
    agent_role.require_agent_role()
    off = ai_settings.crm_switched_off()  # TASKS-501 A3: both switches
    if off:
        return off
    # TASKS-490 review 6: read on the document named as the reference,
    # missing and refused alike
    if reference_type or reference_name:
        refused = agent_role.refusal(reference_type, reference_name, "read")
        if refused:
            return {"ok": False, "error": refused}
    try:
        doc = frappe.get_doc({
            "doctype": "Event",
            "subject": subject,
            "starts_on": starts_on,
            "ends_on": ends_on,
            "event_type": "Private",
        })
        if reference_type and reference_name:
            doc.append("event_participants", {
                "reference_doctype": reference_type,
                "reference_docname": reference_name,
            })
        doc.insert(ignore_permissions=False)
        return {"ok": True, "name": doc.name}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@frappe.whitelist()
def add_note(
    reference_doctype: str,
    reference_name: str,
    content: str,
    title: Optional[str] = None,
) -> Dict:
    """Use ERPNext 'CRM Note' if present, else a Comment.

    Fix (M2, PR #16 review): replaced bogus ``frappe.get_meta_module_list()``
    call (no such API in Frappe v15/v16) with the documented existence check.
    The original line evaluated to ``True`` unconditionally because of the
    ``hasattr`` guard, so the fallback branch was unreachable.
    """
    agent_role.require_agent_role()
    off = ai_settings.crm_switched_off()  # TASKS-501 A3: both switches
    if off:
        return off
    # TASKS-490 review 6: read on the document named as the reference,
    # missing and refused alike
    if reference_doctype or reference_name:
        refused = agent_role.refusal(reference_doctype, reference_name, "read")
        if refused:
            return {"ok": False, "error": refused}
    try:
        if frappe.db.exists("DocType", "CRM Note"):
            try:
                doc = frappe.get_doc({
                    "doctype": "CRM Note",
                    "title": title or "Agent note",
                    "content": content,
                    "reference_doctype": reference_doctype,
                    "reference_name": reference_name,
                })
                doc.insert(ignore_permissions=False)
                return {"ok": True, "name": doc.name, "kind": "CRM Note"}
            except Exception:
                pass
        # fallback → Comment on the document
        ref = frappe.get_doc(reference_doctype, reference_name)
        ref.add_comment("Comment", text=f"**{title or 'Agent note'}**\n{content}")
        return {"ok": True, "kind": "Comment", "reference": reference_name}
    except Exception as e:
        return {"ok": False, "error": str(e)}
