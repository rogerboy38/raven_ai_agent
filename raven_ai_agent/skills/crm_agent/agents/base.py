"""
CRMAgentBase
============
Shared base for all CRM sub-agents. Wraps:
  - provider selection (from ai_agent_settings, via raven_ai_agent.providers)
  - autonomy enforcement (via raven_ai_agent.patterns.crm.guardrails)
  - structured logging into AI Routing Audit Log

Sub-agents implement run() / domain-specific methods.
"""
from __future__ import annotations
from typing import Dict, Optional, Any

import frappe
from raven_ai_agent.api import error_rows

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
        """Single-turn LLM call; returns text or empty string on failure.

        TASKS-493 A10: through ``llm_call.call_llm`` (default_provider, then
        fallback_provider, as set in AI Agent Settings; every request through
        ``api/retry.py``; each failure its own E.5 row). It used to build a
        provider with no settings and call a ``complete`` method no provider
        has, so it always answered "". Agent off: "" and no call. Settings
        that cannot be read: the one E.4 row, "".
        """
        from raven_ai_agent.api import ai_settings, llm_call

        try:
            if not ai_settings.is_enabled():
                return ""
            settings = ai_settings.load_settings()
        except ai_settings.AISettingsUnavailable as exc:
            ai_settings.report_settings_failure(exc)
            return ""
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        try:
            text, _used = llm_call.call_llm(
                settings,
                messages,
                max_tokens=kwargs.get("max_tokens"),
                temperature=kwargs.get("temperature", 0.3),
            )
        except llm_call.ProviderCallFailed:
            return ""  # each failure already has its row
        except Exception:
            error_rows.log_error(title=f"[crm-agent.{self.agent_name}] llm failed")
            return ""
        return text or ""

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
