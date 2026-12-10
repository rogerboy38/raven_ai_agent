"""
CRMAgentBase
============
Shared base for all CRM sub-agents. Wraps:
  - llm(): asks no provider for now (TASKS-493 R1, see the method)
  - autonomy enforcement (via raven_ai_agent.patterns.crm.guardrails)
  - structured logging into AI Routing Audit Log

Sub-agents implement run() / domain-specific methods.
"""
from __future__ import annotations
from typing import Dict, Optional, Any

import frappe

__all__ = ['CRMAgentBase']


class CRMAgentBase:
    """Common base for crm_agent sub-agents."""

    agent_name: str = "crm_base"

    def __init__(self, parent: Any = None, context: Optional[Dict] = None):
        self.parent = parent
        self.context = context or {}
        self._autonomy = self._load_autonomy()

    # ----------------------------------------------------------------
    # Provider / LLM
    # ----------------------------------------------------------------
    def llm(self, system: str, user: str, **kwargs) -> str:
        """Single-turn LLM call: asks no provider and returns "" (TASKS-493 R1).

        The sub-agents (deal_coach, follow_up_writer, lead_enricher) read
        Opportunity, Lead and Communication documents with no document
        permission check, so sending that text to a provider waits for a
        ruling. Until then no provider is asked, with the agent on or off.
        The old path (a provider built with no settings, then a ``complete``
        method no provider has) stays removed.
        """
        return ""

    # ----------------------------------------------------------------
    # Autonomy + guardrails
    # ----------------------------------------------------------------
    def _load_autonomy(self) -> int:
        try:
            return int(frappe.db.get_single_value(
                "AI Agent Settings", "crm_autonomy_level") or 1)
        except Exception:
            return 1

    def can_act(self, action: str) -> bool:
        """
        Map action class → minimum autonomy level required.
        action ∈ {'read','enrich','log','draft','stage_move','send'}.
        """
        required = {
            "read": 0,
            "enrich": 2,
            "log": 2,
            "draft": 2,
            "stage_move": 3,
            "send": 4,
        }.get(action, 4)

        try:
            from raven_ai_agent.patterns.crm import guardrails
            if hasattr(guardrails, "is_action_allowed"):
                return guardrails.is_action_allowed(
                    skill="crm-agent",   # M5: kebab-case skill name
                    action=action,
                    autonomy_level=self._autonomy,
                )
        except Exception:
            pass
        return self._autonomy >= required

    # ----------------------------------------------------------------
    # Audit
    # ----------------------------------------------------------------
    def audit(self, intent: str, decision: str, payload: Optional[Dict] = None):
        """Write one row to AI Routing Audit Log.

        Uses ``ignore_permissions=True`` deliberately — the audit trail must not
        be suppressible by the calling user (S3, PR #16 review). Ensure the
        DocType has read-only client perms for non-admin roles in production.
        """
        try:
            frappe.get_doc({
                "doctype": "AI Routing Audit Log",
                "skill": "crm-agent",   # M5: kebab-case skill name
                "agent": self.agent_name,
                "intent": intent,
                "decision": decision,
                "payload": frappe.as_json(payload or {}),
                "user": frappe.session.user,
            }).insert(ignore_permissions=True)
        except Exception:
            # Audit log is best-effort; never break the user-facing flow.
            pass
