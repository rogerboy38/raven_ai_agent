"""
Help Desk destination — auto-detect three-tier:
  1. HD Ticket   (when frappe/helpdesk app installed)
  2. Issue       (Frappe core fallback when 'Issue' doctype is available)
  3. None        (Error Log already captured everything; do nothing)
"""
from __future__ import annotations

from typing import Any, Dict, Optional

import frappe


from raven_ai_agent.api.app_log import app_logger  # TASKS-490 A1

def _doctype_exists(name: str) -> bool:
    try:
        return bool(frappe.db.exists("DocType", name))
    except Exception:  # noqa: BLE001
        return False


def _format_html(payload: Dict[str, Any], cross_link_url: Optional[str]) -> str:
    """Build the HTML body for the helpdesk ticket / issue."""
    exc = payload.get("exception") or {}
    parts = []

    if cross_link_url:
        parts.append(
            f'<p><strong>GitHub:</strong> '
            f'<a href="{cross_link_url}" target="_blank" rel="noopener">'
            f'{cross_link_url}</a></p>'
        )

    parts.append("<table border='0' cellpadding='4'>")
    rows = [
        ("Fingerprint", payload.get("fp")),
        ("Environment", payload.get("env")),
        ("App", payload.get("app")),
        ("Severity", payload.get("severity")),
        ("Bot", payload.get("bot")),
        ("Intent", payload.get("intent")),
        ("Failure class", payload.get("failure_class")),
        # TASKS-475 G.2: the ref, provider, model, status and exception class
        # only. No query, message, traceback, result text, telemetry, extra
        # or user: a payload queued by an older version may still hold them,
        # and they are not read.
        ("Ref", payload.get("ref")),
        ("Provider", payload.get("provider")),
        ("Model", payload.get("model")),
        ("Status", payload.get("status")),
        ("Exception class", exc.get("type")),
    ]
    for label, value in rows:
        parts.append(
            f"<tr><td><strong>{label}</strong></td><td>{frappe.utils.escape_html(str(value or '?'))}</td></tr>"
        )
    parts.append("</table>")

    return "\n".join(parts)


def publish(payload: Dict[str, Any], cross_link_url: Optional[str] = None) -> Optional[str]:
    """Create an HD Ticket or Issue.  Returns the doc URL or None.

    Best-effort.  Caller wraps in try/except.

    TASKS-475 second read F1: the ticket is created as Administrator, so it
    carries no user. Frappe sets a new document's ``owner`` to the session
    user at insert (an ``owner`` set beforehand is overwritten), and
    ``raised_by`` (Data, options Email) is exempt from the e-mail check only
    when the owner AND the value are Guest or Administrator. ERPNext's Issue
    also fills an empty ``raised_by`` from the session user. Run as the user
    who queued the job, the Issue would either carry that user or fail the
    check and never be created. The previous session user is restored in
    ``finally``. This runs in the ``publish_bug`` worker job only.
    """
    previous_user = frappe.session.user
    frappe.set_user("Administrator")
    try:
        return _publish_as_administrator(payload, cross_link_url)
    finally:
        frappe.set_user(previous_user)


def _publish_as_administrator(
    payload: Dict[str, Any], cross_link_url: Optional[str]
) -> Optional[str]:
    subject = (
        f"[{payload.get('env')}][bug:{payload.get('fp')}] "
        f"{payload.get('bot') or '?'}/{payload.get('intent') or '?'} "
        f"— {(payload.get('exception', {}).get('type') or payload.get('failure_class') or 'failure')}"
    )[:140]

    body = _format_html(payload, cross_link_url=cross_link_url)

    # Tier 1: HD Ticket (Help Desk app)
    if _doctype_exists("HD Ticket"):
        try:
            doc = frappe.get_doc({
                "doctype": "HD Ticket",
                "subject": subject,
                "description": body,
                "via_customer_portal": 0,
                "status": "Open" if _doctype_exists("HD Ticket Status") else None,
            }).insert(ignore_permissions=True)
            return _site_url("HD Ticket", doc.name)
        except Exception as exc:  # noqa: BLE001
            app_logger().warning(f"[bug_reporter] HD Ticket create failed: {type(exc).__name__}")

    # Tier 2: built-in Issue
    if _doctype_exists("Issue"):
        try:
            doc = frappe.get_doc({
                "doctype": "Issue",
                "subject": subject,
                "description": body,
                "raised_by": "Administrator",  # TASKS-475 G.2 / F1: no user carried
                "priority": _issue_priority(payload.get("severity")),
            }).insert(ignore_permissions=True)
            return _site_url("Issue", doc.name)
        except Exception as exc:  # noqa: BLE001
            app_logger().warning(f"[bug_reporter] Issue create failed: {type(exc).__name__}")

    # Tier 3: nothing — Error Log already has everything.
    return None


def _issue_priority(severity: Optional[str]) -> str:
    return {"High": "High", "Medium": "Medium", "Low": "Low"}.get(severity or "Medium", "Medium")


def _site_url(doctype: str, name: str) -> str:
    try:
        host = frappe.utils.get_url()
    except Exception:  # noqa: BLE001
        host = ""
    return f"{host}/app/{doctype.lower().replace(' ', '-')}/{name}"
