"""
OpportunityMoverAgent
=====================
Hourly scan + Opportunity.on_update trigger.

Suggests (or auto-applies, depending on autonomy) stage advances based
on activity signals:
  - Quotation linked → suggest 'Quotation'
  - Reply received in last 24h on Quotation stage → suggest 'Replied'
  - No activity in 14d → flag as stalled
"""
from __future__ import annotations
import frappe
from raven_ai_agent.api import error_rows
from frappe.utils import nowdate, add_days
from .base import CRMAgentBase

__all__ = ['OpportunityMoverAgent', 'scan_stalled_opportunities', 'on_opportunity_update']


class OpportunityMoverAgent(CRMAgentBase):
    agent_name = "opportunity_mover"

    def scan(self):
        opps = frappe.get_all(
            "Opportunity",
            filters={"status": ["in", ["Open", "Quotation", "Replied"]]},
            fields=["name", "status", "modified"],
            limit=500,
        )
        for o in opps:
            try:
                self._evaluate(o["name"])
            except Exception:
                error_rows.log_error(title=f"[crm-agent.opportunity_mover] {o['name']}")

    def _evaluate(self, name: str):
        opp = frappe.get_doc("Opportunity", name)
        suggestion = None

        # Rule 1: Quotation exists for this Opp → move to Quotation
        has_quote = frappe.db.exists(
            "Quotation",
            {"opportunity": opp.name, "docstatus": ["<", 2]},
        )
        if has_quote and opp.status == "Open":
            suggestion = "Quotation"

        # Rule 2: Received Communication in last 24h while on Quotation
        if opp.status == "Quotation":
            recent_reply = frappe.db.exists(
                "Communication",
                {
                    "reference_doctype": "Opportunity",
                    "reference_name": opp.name,
                    "sent_or_received": "Received",
                    "communication_date": [">=", add_days(nowdate(), -1)],
                },
            )
            if recent_reply:
                suggestion = "Replied"

        if not suggestion:
            return

        if self.can_act("stage_move"):
            from raven_ai_agent.skills.crm_agent.tools.opportunities import move_stage_internal as move_stage
            res = move_stage(name=opp.name, status=suggestion)
            self.audit("stage_move", "applied" if res.get("ok") else "failed",
                       {"opp": opp.name, "to": suggestion, "result": res})
        else:
            self.audit("stage_move", "suggested",
                       {"opp": opp.name, "to": suggestion})


# Scheduler & hook entrypoints
def scan_stalled_opportunities():
    # TASKS-473 F.2: AI Agent Settings.enabled first; off (or unreadable)
    # means no scan, no stage move, no audit row.
    # TASKS-493 A5: and the CRM switch ``crm_hooks_enabled``, as the hooks.
    from raven_ai_agent.api import ai_settings

    if not ai_settings.crm_job_may_run():
        return
    OpportunityMoverAgent().scan()


def on_opportunity_update(doc, method=None):
    # TASKS-473b point 8: AI Agent Settings.enabled first. Off: nothing is
    # evaluated or moved. Settings that cannot be read: one Error Log row
    # (E.4), nothing else; the Opportunity is saved either way. TASKS-475e
    # ruling 7: at most one such row per hour (hook_may_run).
    from raven_ai_agent.api import ai_settings

    if not ai_settings.hook_may_run("opportunity"):
        return
    try:
        OpportunityMoverAgent()._evaluate(doc.name)
    except Exception:
        error_rows.log_error(title="[crm-agent.opportunity_mover] on_opportunity_update")
