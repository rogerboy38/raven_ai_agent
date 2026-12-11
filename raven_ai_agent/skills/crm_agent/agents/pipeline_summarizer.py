"""
PipelineSummarizerAgent
=======================
Daily/weekly digest posted to a configurable Raven channel.

Triggered by hooks.py scheduler_events.daily -> run_daily_digest()
"""
from __future__ import annotations
from typing import Dict, List
import frappe
from raven_ai_agent.api import error_rows
from frappe.utils import nowdate, add_days

from .base import CRMAgentBase

__all__ = ['PipelineSummarizerAgent', 'run_daily_digest']


class PipelineSummarizerAgent(CRMAgentBase):
    agent_name = "pipeline_summarizer"

    def run_now(self, post: bool = True, reader=None) -> str:
        """The digest text. The scheduled job reads with ``frappe.get_all``
        and posts to the digest channel. TASKS-501 A3: the chat command
        passes ``reader=frappe.get_list`` (the author's DocPerm and user
        permissions) and ``post=False`` (the answer goes to the author only)."""
        snapshot = self._snapshot(reader or frappe.get_all)
        text = self._render(snapshot)
        if post:
            self._post_to_channel(text)
        return text

    # ------------------------------------------------------------------
    def _snapshot(self, reader=None) -> Dict:
        reader = reader or frappe.get_all
        open_opps = reader(
            "Opportunity",
            filters={"status": ["in", ["Open", "Quotation", "Replied"]]},
            fields=["name", "party_name", "status", "opportunity_amount",
                    "currency", "expected_closing", "modified",
                    "opportunity_owner", "probability"],
            limit=200,
        )
        moved = reader(
            "Opportunity",
            filters={"modified": [">=", add_days(nowdate(), -1)]},
            fields=["name", "status", "party_name", "opportunity_amount"],
            limit=50,
        )
        stalled = [
            o for o in open_opps
            if o.get("modified") and str(o["modified"])[:10] < add_days(nowdate(), -7)
        ]
        won = reader(
            "Opportunity",
            filters={"status": "Converted",
                     "modified": [">=", add_days(nowdate(), -1)]},
            fields=["name", "party_name", "opportunity_amount", "currency"],
        )
        return {"open": open_opps, "moved": moved, "stalled": stalled, "won": won}

    @staticmethod
    def _render(snap: Dict) -> str:
        lines = ["🤝 **CRM Daily Digest**", ""]

        if snap["won"]:
            lines.append("**🏆 Won (last 24h):**")
            lines.append("")
            for o in snap["won"]:
                lines.append(f"- `{o['name']}` · {o.get('party_name','?')} · "
                             f"{o.get('opportunity_amount',0):,.0f} {o.get('currency','MXN')}")
            lines.append("")

        if snap["moved"]:
            lines.append("**🔄 Moved (last 24h):**")
            lines.append("")
            for o in snap["moved"][:10]:
                lines.append(f"- `{o['name']}` → {o.get('status')} · {o.get('party_name','?')}")
            lines.append("")

        if snap["stalled"]:
            lines.append("**⏳ Stalled > 7d:**")
            lines.append("")
            for o in snap["stalled"][:10]:
                lines.append(f"- `{o['name']}` · {o.get('party_name','?')} · "
                             f"{o.get('status')} · "
                             f"{o.get('opportunity_amount',0):,.0f} {o.get('currency','MXN')}")
            lines.append("")

        if not (snap["won"] or snap["moved"] or snap["stalled"]):
            lines.append("_No movement._")

        return "\n".join(lines)

    def _post_to_channel(self, text: str):
        channel = frappe.db.get_single_value("AI Agent Settings", "crm_digest_channel")
        if not channel:
            return
        try:
            from raven_ai_agent.channels.raven_channel import post_message
            post_message(channel=channel, text=text)
        except Exception:
            error_rows.log_error(title="[crm-agent.pipeline_summarizer] post failed")


# Scheduler entrypoint
def run_daily_digest():
    # TASKS-473 F.2: AI Agent Settings.enabled first; off (or unreadable)
    # means no snapshot, no digest, nothing posted.
    # TASKS-493 A5: and the CRM switch ``crm_hooks_enabled``, as the hooks.
    from raven_ai_agent.api import ai_settings

    if not ai_settings.crm_job_may_run():
        return
    PipelineSummarizerAgent().run_now()
