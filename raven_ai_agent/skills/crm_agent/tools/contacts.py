"""
CRM Tools — Contacts
====================
"""
from __future__ import annotations
from typing import Dict, List, Optional
import frappe
from raven_ai_agent.api import agent_role
from raven_ai_agent.api import ai_settings
from raven_ai_agent.skills.crm_agent.tools.limits import capped


@frappe.whitelist()
def find_or_create_contact(
    email: Optional[str] = None,
    phone: Optional[str] = None,
    first_name: Optional[str] = None,
    last_name: Optional[str] = None,
    company: Optional[str] = None,
) -> Dict:
    """Find by email/phone first, else create.

    TASKS-493 A10: a Contact found is returned only when the caller may read
    it; otherwise the read refusal, and nothing is created or written."""
    agent_role.require_agent_role()
    off = ai_settings.crm_switched_off()  # TASKS-501 A3: both switches
    if off:
        return off
    if email:
        match = frappe.db.get_value(
            "Contact Email", {"email_id": email}, "parent"
        )
        if match:
            return _found(match)
    if phone:
        match = frappe.db.get_value(
            "Contact Phone", {"phone": phone}, "parent"
        )
        if match:
            return _found(match)

    try:
        doc = frappe.get_doc({
            "doctype": "Contact",
            "first_name": first_name or (email.split("@")[0] if email else "Unknown"),
            "last_name": last_name,
            "company_name": company,
        })
        if email:
            doc.append("email_ids", {"email_id": email, "is_primary": 1})
        if phone:
            doc.append("phone_nos", {"phone": phone, "is_primary_mobile_no": 1})
        doc.insert(ignore_permissions=False)
        return {"ok": True, "name": doc.name, "created": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _found(name) -> Dict:
    """TASKS-493 A10: the Contact found, after the caller's read check."""
    refused = agent_role.refusal("Contact", name, "read")
    if refused:
        return {"ok": False, "error": refused}
    return {"ok": True, "name": name, "created": False}


@frappe.whitelist()
def enrich_contact(name: str, **fields) -> Dict:
    """Patch a Contact with enrichment data (designation, company, etc.)."""
    agent_role.require_agent_role()
    off = ai_settings.crm_switched_off()  # TASKS-501 A3: both switches
    if off:
        return off
    refused = agent_role.refusal("Contact", name, "write")  # TASKS-490 review 6
    if refused:
        return {"ok": False, "error": refused}
    try:
        doc = frappe.get_doc("Contact", name)
        for k, v in fields.items():
            if v is None:
                continue
            doc.set(k, v)
        doc.save()
        return {"ok": True, "name": doc.name}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@frappe.whitelist()
def find_duplicates(limit: int = 50) -> List[Dict]:
    """Naive duplicate detection by email."""
    agent_role.require_agent_role()
    off = ai_settings.crm_switched_off()  # TASKS-501 A3: both switches
    if off:
        return off
    rows = frappe.db.sql(
        """
        SELECT email_id, COUNT(*) AS dup_count,
               GROUP_CONCAT(parent SEPARATOR '\n') AS contacts
        FROM `tabContact Email`
        GROUP BY email_id
        HAVING dup_count > 1
        ORDER BY dup_count DESC
        LIMIT %(limit)s
        """,
        {"limit": capped(limit, default=50)},
        as_dict=True,
    )
    # TASKS-501 A3: only the Contacts the caller may read; an address is
    # shown only when at least two of its Contacts are readable (one alone
    # is no duplicate the caller can see, and naming the address would tell
    # of a Contact they may not read)
    out = []
    for row in rows or []:
        names = [n for n in (row.get("contacts") or "").split("\n") if n]
        readable = sorted({n for n in names if agent_role.may("Contact", n, "read")})
        if len(readable) > 1:
            out.append({"email_id": row.get("email_id"), "dup_count": len(readable),
                        "contacts": ",".join(readable)})
    return out
