"""
CRM Agent Skill
===============
Top-level skill that routes CRM intents to the right tool or sub-agent.

Follows the SkillBase contract from raven_ai_agent.skills.framework.
Sub-agents under .agents.* do the heavy lifting; this class is the
intent dispatcher exposed to SkillRouter.
"""
from __future__ import annotations

import re
from typing import Dict, Optional, List, Tuple

import frappe
from raven_ai_agent.api import agent_role, ai_settings, chat_guard, error_rows
from raven_ai_agent.skills.framework import SkillBase


# ----------------------------------------------------------------------
# Intent table
# ----------------------------------------------------------------------
# Each tuple: (intent_id, regex, handler_method_name)
# Order matters — first match wins. Keep most-specific patterns first.

INTENTS: List[Tuple[str, str, str]] = [
    # --- pipeline / digest ---------------------------------------------------
    ("pipeline_digest",
     r"(?:morning\s+brief(?:ing)?|daily\s+digest|pipeline\s+(?:summary|digest|status|report)|resumen\s+(?:de\s+hoy|del\s+d[ií]a))",
     "_handle_pipeline_digest"),
    ("pipeline_list",
     r"(?:show|list|view)\s+(?:my\s+)?(?:pipeline|leads|opportunities|deals)",
     "_handle_pipeline_list"),

    # --- next best action / deal coach ---------------------------------------
    # S4 fix: accept the EN form *without* a preposition too ("next step OPP-0042")
    # so coverage matches the ES sibling below ("qué sigue con X" / "qué sigue X").
    ("deal_coach",
     r"(?:next\s+(?:step|action|move)|what\s+should\s+i\s+do)\s+(?:(?:on|for|next\s+on)\s+)?(\S+)",
     "_handle_deal_coach"),
    ("deal_coach_es",
     r"(?:qu[eé]\s+sigue\s+con|qu[eé]\s+hacer\s+con|pr[oó]ximo\s+paso\s+(?:en|para))\s+(\S+)",
     "_handle_deal_coach"),

    # --- follow-up draft -----------------------------------------------------
    ("follow_up_draft",
     r"(?:draft|write|compose)\s+(?:a\s+)?(?:follow[-\s]?up|email)\s+(?:for\s+|to\s+)?(\S+)?",
     "_handle_follow_up_draft"),
    ("follow_up_draft_es",
     r"(?:redacta|escribe|haz)\s+(?:un\s+)?(?:seguimiento|correo)\s+(?:para|a)\s+(\S+)?",
     "_handle_follow_up_draft"),

    # --- stage move ----------------------------------------------------------
    # Accepts: "move Opp-0042 to Quotation", "set deal CRM-OPP-001 to Lost"
    # Both forms supported: "move <id>" (where id starts with Opp/CRM/etc.)
    # and "move opportunity <id>" with an explicit doctype word.
    ("stage_move",
     r"(?:move|advance|set)\s+(?:(?:opp|opportunity|deal|oportunidad)\s+)?(\S+)\s+to\s+(.+?)\s*$",
     "_handle_stage_move"),

    # --- enrichment ----------------------------------------------------------
    ("enrich",
     r"(?:enrich|complete|completa)\s+(?:lead|contact|prospect|prospecto)\s+(\S+)",
     "_handle_enrich"),

    # --- creation ------------------------------------------------------------
    ("create_lead",
     # Bilingual: english (new/create/add) + spanish (nuevo/nueva/crea/crear/agrega/añade)
     r"(?:new|create|add|nuevo|nueva|crea|crear|agrega|a[ñn]ade)\s+(?:lead|prospecto)\s+(.+)$",
     "_handle_create_lead"),
    ("create_opportunity",
     # Bilingual: english (new/create/add) + spanish (nuevo/nueva/crea/crear/agrega/añade)
     r"(?:new|create|add|nuevo|nueva|crea|crear|agrega|a[ñn]ade)\s+(?:opportunity|deal|oportunidad)\s+(.+)$",
     "_handle_create_opportunity"),

    # --- generic CRM help ----------------------------------------------------
    ("crm_help",
     r"\bcrm\b(?:\s+help)?$",
     "_handle_help"),
]


# TASKS-501 F15: the answer to a move with an unknown status
STAGE_USAGE = (
    "Unknown status '{stage}'. Usage: `move <Opportunity> to <status>`, status one of: {valid}. / "
    "Estado desconocido '{stage}'. Uso: `move <Oportunidad> to <estado>`, estado entre: {valid}."
)

class CRMAgentSkill(SkillBase):
    """Agentic CRM skill — humans supervise agents.

    Fix (M5, PR #16 review): ``name`` is kebab-case (``crm-agent``) to match the
    repository-wide convention established by ``formulation-orchestrator`` and
    all other skills. The Python package directory remains ``crm_agent/`` —
    that's a Python identifier constraint, not a skill-name choice.
    """

    name = "crm-agent"
    description = (
        "Agentic CRM for ERPNext — enriches leads, advances opportunities, "
        "drafts follow-ups, summarizes pipeline."
    )
    emoji = "🤝"
    version = "0.1.0"
    priority = 65

    triggers = [
        "lead", "leads", "opportunity", "opportunities", "pipeline",
        "deal", "deals", "prospect", "follow up", "follow-up", "followup",
        "next step", "next best action", "enrich contact", "enrich lead",
        "move stage", "close deal", "customer", "crm",
        # Spanish
        "prospecto", "oportunidad", "cliente", "seguimiento", "cotización",
        "cotizar", "pipeline de ventas",
    ]

    patterns = [pat for _id, pat, _h in INTENTS]

    # ------------------------------------------------------------------
    # Routing
    # ------------------------------------------------------------------
    def handle(self, query: str, context: Dict = None) -> Optional[Dict]:
        """Match intent → call handler → return SkillBase response dict."""
        context = context or {}
        q = (query or "").strip()
        if not q:
            return None

        for intent_id, pattern, method_name in INTENTS:
            m = re.search(pattern, q, re.IGNORECASE)
            if not m:
                continue

            handler = getattr(self, method_name, None)
            if not callable(handler):
                continue

            # TASKS-501 A3: a CRM command answers only with both switches on
            # (``enabled`` and ``crm_hooks_enabled``); off, the one sentence
            # and nothing read or written.
            off = ai_settings.crm_off_sentence()
            if off:
                return {
                    "handled": True,
                    "response": off,
                    "confidence": 0.85,
                    "skill": self.name,
                    "intent": intent_id,
                }

            try:
                result = handler(query=q, match=m, context=context)
            except chat_guard.ChatRefused as refused:
                # TASKS-501 A3+A4: a right the author lacks (or a write not
                # confirmed): the shared sentence, nothing written
                return {
                    "handled": True,
                    "response": f"🚫 {refused}",
                    "confidence": 0.85,
                    "skill": self.name,
                    "intent": intent_id,
                }
            except Exception as e:
                ref = ai_settings.new_ref()
                error_rows.log_error(
                    title=f"[crm-agent.skill] {intent_id} failed",
                    message=f"ref: {ref}\n{error_rows.safe_trace(e)}",
                )
                # TASKS-501 A3: the class and the ref, never the text
                return {
                    "handled": True,
                    "response": f"⚠️ CRM error ({intent_id}, {type(e).__name__}, ref `{ref}`).",
                    "confidence": 0.6,
                }

            if result is None:
                continue

            # Normalize to SkillBase contract
            return {
                "handled": True,
                "response": result.get("response", ""),
                "confidence": result.get("confidence", 0.85),
                "data": result.get("data"),
                "skill": self.name,
                "intent": intent_id,
            }

        return None

    # ------------------------------------------------------------------
    # Intent handlers — thin wrappers around tools & agents
    # ------------------------------------------------------------------
    def _handle_pipeline_digest(self, *, query, match, context) -> Dict:
        from raven_ai_agent.skills.crm_agent.agents.pipeline_summarizer import (
            PipelineSummarizerAgent,
        )
        agent = PipelineSummarizerAgent(parent=self.agent, context=context)
        # TASKS-501 A3: from chat, the author's own reads (get_list), answered
        # to the author only; the digest channel gets the scheduled digest
        digest = agent.run_now(post=False, reader=frappe.get_list)
        return {"response": digest, "data": {"agent": "pipeline_summarizer"}}

    def _handle_pipeline_list(self, *, query, match, context) -> Dict:
        from raven_ai_agent.skills.crm_agent.tools import opportunities
        opps = opportunities.list_open_opportunities_internal(limit=20)
        if not opps:
            return {"response": "No open opportunities."}
        lines = ["**Open pipeline (top 20):**"]
        for o in opps:
            lines.append(
                f"- `{o['name']}` · {o.get('party_name','?')} · "
                f"{o.get('status','?')} · "
                f"{o.get('opportunity_amount',0):,.0f} {o.get('currency','MXN')}"
            )
        return {"response": "\n".join(lines), "data": {"opportunities": opps}}

    def _handle_deal_coach(self, *, query, match, context) -> Dict:
        from raven_ai_agent.skills.crm_agent.agents.deal_coach import DealCoachAgent
        opp_id = match.group(1).strip().rstrip(".?!,")
        agent = DealCoachAgent(parent=self.agent, context=context)
        plan = agent.next_best_action(opportunity=opp_id)
        return {"response": plan, "data": {"agent": "deal_coach", "opportunity": opp_id}}

    def _handle_follow_up_draft(self, *, query, match, context) -> Dict:
        from raven_ai_agent.skills.crm_agent.agents.follow_up_writer import (
            FollowUpWriterAgent,
        )
        target = (match.group(1) or "").strip().rstrip(".?!,") if match.groups() else ""
        agent = FollowUpWriterAgent(parent=self.agent, context=context)
        draft = agent.draft(target=target, query=query)
        return {"response": draft, "data": {"agent": "follow_up_writer", "target": target}}

    # Trailing politeness words / punctuation stripped from stage names
    # before lookup. S5 fix — "move CRM-OPP-001 to Quotation please" no
    # longer fails with "unknown status 'Quotation Please'".
    _STAGE_TRAIL_RE = re.compile(
        r"\s+(?:please|porfa|por\s+favor|gracias|thanks?|now|ahora)\b.*$",
        re.IGNORECASE,
    )

    def _handle_stage_move(self, *, query, match, context) -> Dict:
        from raven_ai_agent.skills.crm_agent.tools import opportunities
        opp_id = match.group(1).strip()
        new_stage = match.group(2).strip().rstrip(".")
        # S5: strip trailing politeness words / extra clauses.
        new_stage = self._STAGE_TRAIL_RE.sub("", new_stage).strip()
        # TASKS-501 F15: the status is checked at plan time; an unknown one
        # answers the usage and no plan is stored
        status = opportunities.normalize_status(new_stage)
        if status is None:
            return {"response": STAGE_USAGE.format(
                stage=new_stage, valid=", ".join(sorted(opportunities._valid_statuses()))),
                "data": {"ok": False}}
        new_stage = status
        # TASKS-501 A3+A4: write on that Opportunity first, as the REST twin
        # (missing and refused alike), then the shared confirmation
        # (chat_guard): the plan, and the move only on ``!`` or ``confirm``
        confirmed, _ = chat_guard.split_confirm(query)
        reply = chat_guard.run(
            confirmed,
            "crm_stage_move",
            {"name": opp_id, "status": new_stage},
            f"move {opp_id} to {new_stage}",
            f"Plan: move Opportunity {opp_id} to {new_stage}. / "
            f"Plan: mover la oportunidad {opp_id} a {new_stage}.",
            [("Opportunity", "write", opp_id)],
            lambda: opportunities.move_stage_internal(name=opp_id, status=new_stage),
        )
        if isinstance(reply, str):
            return {"response": reply, "data": {"ok": False, "pending": True}}
        result = reply
        return {
            "response": f"✅ Moved `{opp_id}` to **{new_stage}**." if result.get("ok")
                        else f"⚠️ {result.get('error','could not move stage')}",
            "data": result,
        }

    def _handle_enrich(self, *, query, match, context) -> Dict:
        from raven_ai_agent.skills.crm_agent.agents.lead_enricher import LeadEnricherAgent
        target = match.group(1).strip()
        agent = LeadEnricherAgent(parent=self.agent, context=context)
        result = agent.enrich(lead=target)
        return {"response": result.get("summary", "Enrichment done."), "data": result}

    def _handle_create_lead(self, *, query, match, context) -> Dict:
        from raven_ai_agent.skills.crm_agent.tools import leads
        from raven_ai_agent.skills.crm_agent.tools.parsing import parse_lead_oneliner
        parsed = parse_lead_oneliner(match.group(1))
        # TASKS-501 A3+A4: create on Lead, then the shared confirmation
        confirmed, _ = chat_guard.split_confirm(query)
        arg = " ".join(match.group(1).split())
        created = chat_guard.run(
            confirmed,
            "crm_create_lead",
            {"text": arg},
            f"new lead {arg}",
            f"Plan: create a Lead for {parsed.get('lead_name') or '?'} "
            f"({parsed.get('company_name') or '-'}). / "
            f"Plan: crear un Lead para {parsed.get('lead_name') or '?'} "
            f"({parsed.get('company_name') or '-'}).",
            [("Lead", "create", None)],
            lambda: leads.create_lead_internal(**parsed),
        )
        if isinstance(created, str):
            return {"response": created, "data": {"ok": False, "pending": True}}
        if created.get("ok"):
            # Kick off enrichment asynchronously
            try:
                frappe.enqueue(
                    "raven_ai_agent.skills.crm_agent.agents.lead_enricher.enrich_async",
                    queue="long",
                    lead=created["name"],
                )
            except Exception:
                pass
            return {
                "response": f"✅ Lead `{created['name']}` created for **"
                            f"{parsed.get('lead_name','?')}** "
                            f"({parsed.get('company_name','?')}). "
                            f"Enrichment queued.",
                "data": created,
            }
        return {"response": f"⚠️ {created.get('error','could not create lead')}",
                "data": created}

    def _handle_create_opportunity(self, *, query, match, context) -> Dict:
        from raven_ai_agent.skills.crm_agent.tools import opportunities
        from raven_ai_agent.skills.crm_agent.tools.parsing import parse_opp_oneliner
        parsed = parse_opp_oneliner(match.group(1))
        # TASKS-501 A3+A4: create on Opportunity, then the shared confirmation
        confirmed, _ = chat_guard.split_confirm(query)
        arg = " ".join(match.group(1).split())
        created = chat_guard.run(
            confirmed,
            "crm_create_opportunity",
            {"text": arg},
            f"new opportunity {arg}",
            f"Plan: create an Opportunity for {parsed.get('party_name') or '?'}. / "
            f"Plan: crear una oportunidad para {parsed.get('party_name') or '?'}.",
            [("Opportunity", "create", None)],
            lambda: opportunities.create_opportunity_internal(**parsed),
        )
        if isinstance(created, str):
            return {"response": created, "data": {"ok": False, "pending": True}}
        if created.get("ok"):
            return {
                "response": f"✅ Opportunity `{created['name']}` created.",
                "data": created,
            }
        return {"response": f"⚠️ {created.get('error','could not create opportunity')}",
                "data": created}

    def _handle_help(self, *, query, match, context) -> Dict:
        return {
            "response": (
                "**🤝 CRM Agent** — what I can do:\n"
                "- `new lead <name> at <company>, <email>, <notes>`\n"
                "- `new opportunity <name> for <customer>, <amount>`\n"
                "- `show pipeline`\n"
                "- `move Opp-0042 to Quotation`\n"
                "- `enrich lead LEAD-2026-00031`\n"
                "- `draft follow-up for Opp-0042`\n"
                "- `what should I do next on Opp-0042?`\n"
                "- `morning brief` / `pipeline digest`\n"
                "Español: `prospecto`, `oportunidad`, `seguimiento`, "
                "`¿qué sigue con Opp-0042?`"
            ),
            "confidence": 1.0,
        }
