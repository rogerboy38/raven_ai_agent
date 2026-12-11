"""
CRM Tools — Opportunities
=========================
Whitelisted wrappers around ERPNext `Opportunity`.
"""
from __future__ import annotations
from typing import Dict, List, Optional

import frappe
from raven_ai_agent.api import agent_role
from raven_ai_agent.api import ai_settings
from raven_ai_agent.api import chat_guard  # TASKS-501 A3+A4
from raven_ai_agent.api import error_rows
from raven_ai_agent.skills.crm_agent.tools.limits import capped


# Static fallback list — used when the Opportunity DocType meta isn't available
# (fresh installs, sandbox without the site loaded). Production code path uses
# :func:`_valid_statuses` which reads the DocType meta at runtime so v16's
# "Replied" (and any future statuses) are picked up automatically. See N2 in
# the PR #16 review.
_STATIC_VALID_STATUSES = {"Open", "Quotation", "Converted", "Replied", "Lost", "Closed"}


def _valid_statuses() -> set:
    """Read allowed Opportunity statuses from DocType meta at runtime.

    Falls back to the static set if the meta lookup fails (e.g. running
    outside a Frappe site during smoke tests).
    """
    try:
        meta = frappe.get_meta("Opportunity")
        field = meta.get_field("status")
        if field and field.options:
            return {s.strip() for s in field.options.split("\n") if s.strip()}
    except Exception:
        pass
    return _STATIC_VALID_STATUSES


# Backwards-compatible alias for callers that imported the old constant.
VALID_STATUSES = _STATIC_VALID_STATUSES


def _default_company() -> Optional[str]:
    """Resolve the active company (user default → global default)."""
    try:
        return (frappe.defaults.get_user_default("Company")
                or frappe.db.get_single_value("Global Defaults", "default_company"))
    except Exception:
        return None


def _default_currency() -> str:
    """Resolve the active currency from the company's ``default_currency``.

    Used by ``create_opportunity`` and the parsing layer (M4 fix) so bare
    ``$`` never silently defaults to MXN — it follows the company config.
    Falls back to ``MXN`` only as a last resort.
    """
    try:
        company = _default_company()
        if company:
            cur = frappe.db.get_value("Company", company, "default_currency")
            if cur:
                return cur
    except Exception:
        pass
    return "MXN"


@frappe.whitelist()
def create_opportunity(
    party_name: str,
    opportunity_from: str = "Customer",
    customer_name: Optional[str] = None,
    currency: Optional[str] = None,
    opportunity_amount: float = 0,
    expected_closing: Optional[str] = None,
    source: str = "Raven AI",
) -> Dict:
    """Whitelisted entry (TASKS-475c ruling 3): the role first, then the body."""
    agent_role.require_agent_role()
    off = ai_settings.crm_switched_off()  # TASKS-501 A3: both switches
    if off:
        return off
    return create_opportunity_internal(party_name, opportunity_from, customer_name, currency, opportunity_amount, expected_closing, source)


def create_opportunity_internal(
    party_name: str,
    opportunity_from: str = "Customer",
    customer_name: Optional[str] = None,
    currency: Optional[str] = None,
    opportunity_amount: float = 0,
    expected_closing: Optional[str] = None,
    source: str = "Raven AI",
) -> Dict:
    """Create an Opportunity.

    Fix (N1, PR #16 review): ``currency`` now defaults to the company's
    ``default_currency`` instead of hard-coded "MXN". Pass an explicit
    ``currency=`` to override.
    """
    if chat_guard.current() is not None:  # TASKS-501 A3+A4: chat writes confirmed
        chat_guard.guard("Opportunity", "create")
    try:
        opp = frappe.get_doc({
            "doctype": "Opportunity",
            "opportunity_from": opportunity_from,
            "party_name": party_name,
            "customer_name": customer_name or party_name,
            "currency": currency or _default_currency(),
            "opportunity_amount": opportunity_amount,
            "expected_closing": expected_closing,
            "source": source,
            "status": "Open",
            "company": _default_company(),
        })
        opp.insert(ignore_permissions=False)
        return {"ok": True, "name": opp.name}
    except Exception as e:
        error_rows.log_error(title="[crm-agent.opportunities] create_opportunity")
        return {"ok": False, "error": str(e)}


@frappe.whitelist()
def move_stage(name: str, status: str) -> Dict:
    """Whitelisted entry (TASKS-475c ruling 3): the role first, then the body."""
    agent_role.require_agent_role()
    off = ai_settings.crm_switched_off()  # TASKS-501 A3: both switches
    if off:
        return off
    agent_role.require_write("Opportunity", name)  # TASKS-490 review 6
    return move_stage_internal(name, status)


_STATUS_ALIASES = {
    "Quote": "Quotation",
    "Cotización": "Quotation",
    "Cotizacion": "Quotation",
    "Ganado": "Converted",
    "Won": "Converted",
    "Perdido": "Lost",
}


def normalize_status(status) -> Optional[str]:
    """TASKS-501 F15: the Opportunity status a user's word names (title
    case, a few aliases), or None when it is not a valid status."""
    if not isinstance(status, str) or not status.strip():
        return None
    status_clean = status.strip().title()
    status_clean = _STATUS_ALIASES.get(status_clean, status_clean)
    return status_clean if status_clean in _valid_statuses() else None


def move_stage_internal(name: str, status: str) -> Dict:
    """Move opportunity to a new status (ERPNext stage)."""
    status_clean = normalize_status(status)
    if status_clean is None:
        return {"ok": False,
                "error": f"Unknown status '{status}'. Valid: {sorted(_valid_statuses())}"}
    if chat_guard.current() is not None:  # TASKS-501 A3+A4: chat writes confirmed
        chat_guard.guard("Opportunity", "write", name)
    try:
        opp = frappe.get_doc("Opportunity", name)
        opp.status = status_clean
        opp.save(ignore_permissions=False)
        return {"ok": True, "name": opp.name, "status": opp.status}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@frappe.whitelist()
def set_amount(name: str, amount: float, currency: Optional[str] = None) -> Dict:
    """Set Opportunity amount (and optionally currency).

    Fix (M3, PR #16 review): added explicit ``ignore_permissions=False``
    to match the convention used by every other write in this skill
    (``create_opportunity``, ``move_stage``, ``create_lead``, etc.).
    Default is the same, but the explicit flag prevents the next reader
    from assuming the lack of flag is load-bearing.
    """
    agent_role.require_agent_role()
    off = ai_settings.crm_switched_off()  # TASKS-501 A3: both switches
    if off:
        return off
    refused = agent_role.refusal("Opportunity", name, "write")  # TASKS-490 review 6
    if refused:
        return {"ok": False, "error": refused}
    try:
        opp = frappe.get_doc("Opportunity", name)
        opp.opportunity_amount = float(amount)
        if currency:
            opp.currency = currency
        opp.save(ignore_permissions=False)
        return {"ok": True, "name": opp.name, "amount": opp.opportunity_amount}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@frappe.whitelist()
def list_open_opportunities(limit: int = 20, owner: Optional[str] = None) -> List[Dict]:
    """Whitelisted entry (TASKS-475c ruling 3): the role first, then the body."""
    agent_role.require_agent_role()
    off = ai_settings.crm_switched_off()  # TASKS-501 A3: both switches
    if off:
        return off
    return list_open_opportunities_internal(limit, owner)


def list_open_opportunities_internal(limit: int = 20, owner: Optional[str] = None) -> List[Dict]:
    filters = {"status": ["in", ["Open", "Quotation", "Replied"]]}
    if owner:
        filters["opportunity_owner"] = owner
    # TASKS-501 A3: the caller's DocPerm and user permissions (get_list),
    # at most LIMIT_CAP rows
    return frappe.get_list(
        "Opportunity",
        filters=filters,
        fields=["name", "party_name", "customer_name", "status",
                "opportunity_amount", "currency", "expected_closing",
                "opportunity_owner", "modified"],
        order_by="modified desc",
        limit=capped(limit),
    )


@frappe.whitelist()
def forecast(period_days: int = 30) -> Dict:
    """Sum of opportunity_amount * probability for opps closing within N days."""
    agent_role.require_agent_role()
    off = ai_settings.crm_switched_off()  # TASKS-501 A3: both switches
    if off:
        return off
    from frappe.utils import nowdate, add_days
    try:
        period_days = max(0, min(int(period_days), 3660))
    except (TypeError, ValueError):
        period_days = 30
    # TASKS-501 A3: only the Opportunities the caller may read (get_list:
    # DocPerm and user permissions), summed here, as the SQL summed them
    rows = frappe.get_list(
        "Opportunity",
        filters={
            "status": ["in", ["Open", "Quotation", "Replied"]],
            "expected_closing": ["between", [nowdate(), add_days(nowdate(), period_days)]],
        },
        fields=["currency", "opportunity_amount", "probability"],
        limit_page_length=0,
    )
    sums = {}
    for r in rows:
        amount = float(r.get("opportunity_amount") or 0)
        prob = r.get("probability")
        prob = 50 if prob is None else float(prob)
        cur = sums.setdefault(r.get("currency"), {"currency": r.get("currency"), "total": 0.0, "weighted": 0.0})
        cur["total"] += amount
        cur["weighted"] += amount * prob / 100
    return {"ok": True, "period_days": period_days, "by_currency": list(sums.values())}
