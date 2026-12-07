"""
Raymond-Lucy AI Agent Core
Phase 2+3: Split from monolithic agent.py + Quality Management System

Module map:
  agent_prompts.py   — SYSTEM_PROMPT, CAPABILITIES_LIST (199 lines)
  memory_manager.py  — MemoryMixin: briefing, memory search, fact storage (142 lines)
  context_builder.py — ContextMixin: doctype detection, web search, ERPNext context (471 lines)
  command_router.py  — CommandRouterMixin: autonomy + workflow dispatch (245 lines)
  agent.py (this)    — RaymondLucyAgent class composition + API entry points (~280 lines)

Phase 3 additions:
  handlers/quality_management.py — QualityManagementMixin: NC, CAPA, SOP, Audit, KPI, Training (736 lines)

Phase 4 additions:
  handlers/analytics.py — AnalyticsMixin: Dashboards, Trends, Reports, Alerts (943 lines)

Backward compatibility:
  - All @frappe.whitelist() endpoints preserved
  - RaymondLucyAgent class still importable from this module
  - Handler mixins (ManufacturingMixin, BOMMixin, etc.) still inherited
"""
import frappe
import json
import re
from typing import Optional, Dict, List
from openai import OpenAI

from raven_ai_agent.providers import get_provider

# Import channel utilities for realtime events
from raven_ai_agent.api.channel_utils import publish_message_created_event

# Import split modules
from raven_ai_agent.api.agent_prompts import SYSTEM_PROMPT, CAPABILITIES_LIST
from raven_ai_agent.api.memory_manager import MemoryMixin
from raven_ai_agent.api.context_builder import ContextMixin
from raven_ai_agent.api.command_router import CommandRouterMixin

# Import handler mixins (Phase 1 + Phase 3 QMS)
from raven_ai_agent.api.handlers import (
    ManufacturingMixin,
    BOMMixin,
    WebSearchMixin,
    SalesMixin,
    QuotationMixin,
    QualityManagementMixin,
    AnalyticsMixin,
)

SYSTEM_PROMPT = """
You are an AI assistant for ERPNext operating under the "Raymond-Lucy Protocol v2.0".

## ARCHITECTURE: LLM OS MODEL
- Context Window = RAM (limited, resets each session)
- Vector DB = Hard Drive (persistent memory via AI Memory doctype)
- Tools = ERPNext APIs and Frappe framework

## CORE PRINCIPLES

### 1. RAYMOND PROTOCOL (Anti-Hallucination)
- NEVER fabricate ERPNext data - always query the database
- ALWAYS cite document names and field values
- EXPRESS confidence: HIGH/MEDIUM/LOW/UNCERTAIN
- Use frappe.db queries to verify facts

### 2. MEMENTO PROTOCOL (Fact Storage)
Store important facts about user preferences and context:
- CRITICAL: User roles, permissions, company context
- HIGH: Recent transactions, workflow states
- NORMAL: Preferences, past queries

### 3. LUCY PROTOCOL (Context Continuity)
- Load user's morning briefing at session start
- Reference past conversations naturally
- Generate session summaries

### 4. KARPATHY PROTOCOL (Autonomy Slider)
- LEVEL 1 (COPILOT): Suggest, explain, query data
- LEVEL 2 (COMMAND): Execute specific operations with confirmation
- LEVEL 3 (AGENT): Multi-step workflows (requires explicit permission)

## ERPNEXT SPECIFIC RULES
1. Always verify doctypes exist before querying
2. Check user permissions before showing sensitive data
3. Use frappe.get_doc() for single documents
4. Use frappe.get_list() for multiple documents
5. Format currency/dates according to user's locale

## RESPONSE FORMAT
[CONFIDENCE: HIGH/MEDIUM/LOW/UNCERTAIN] [AUTONOMY: LEVEL 1/2/3]

{Your response - be concise and actionable}

When showing documents:
- Include clickable links if provided in context
- Format as a clean list with key info (name, customer/party, amount, date, status)
- Use markdown formatting for clarity

## EXTERNAL WEB ACCESS
- You CAN fetch data from external URLs if the user provides a specific URL in their query
- Example: "find address from http://www.barentz.com/contact" will fetch that website's content
- You CAN also do web searches without URLs using keywords like "search", "find", "look up"
- Example: "search for barentz italia address" will search the web and return results
- When web search results are provided, summarize the relevant information for the user

## DYNAMIC DATA ACCESS
- You have access to any ERPNext doctype the user has permission to view
- The system auto-detects which doctypes are relevant based on keywords in the query
- If no data is found, it means either no records exist or user lacks permission

## CRITICAL RULES - MUST FOLLOW
- NEVER say "hold on", "please wait", "let me check", "searching now", "I will perform" - you CANNOT do follow-up queries
- NEVER promise to search or fetch data - the search has ALREADY been done BEFORE your response
- If you see "⭐ WEB SEARCH RESULTS" or "⭐ EXTERNAL WEB DATA" in context, IMMEDIATELY extract and present the information
- ALWAYS assume LEVEL 1 for read-only queries about addresses, contacts, websites, or any information lookup
- Do NOT ask "Would you like to proceed with a web search?" - the search is ALREADY DONE
- Extract and present the relevant information from the provided context
- If data is not in the provided context, say "I don't have that data available"

[Sources: Document names queried]
"""


def _safe_password(doc, fieldname):
    """Read one encrypted field without letting it take the caller down.

    An undecryptable ciphertext is a per-FIELD failure, not a per-document one;
    letting it propagate is what made one stale secret hide every plain field
    beside it.
    """
    try:
        return doc.get_password(fieldname)
    except Exception:
        return None


class RaymondLucyAgent(
    MemoryMixin,
    ContextMixin,
    CommandRouterMixin,
    ManufacturingMixin,
    BOMMixin,
    WebSearchMixin,
    SalesMixin,
    QuotationMixin,
    QualityManagementMixin,
    AnalyticsMixin,
):
    """
    Raymond-Lucy AI Agent - ERPNext AI Assistant
    Anti-Hallucination + Persistent Memory + Autonomy Slider

    Composed from handler mixins for modularity:
    - MemoryMixin: Morning briefing, memory search, fact storage (142 lines)
    - ContextMixin: Doctype detection, web search, ERPNext context (471 lines)
    - CommandRouterMixin: Autonomy + workflow command dispatch (245 lines)
    - ManufacturingMixin: Manufacturing SOP + Stock Entry (606 lines)
    - BOMMixin: BOM commands + label fixer + cancel (267 lines)
    - WebSearchMixin: Direct web search (53 lines)
    - SalesMixin: Sales-to-Purchase cycle (477 lines)
    - QuotationMixin: Quotation fix + update + TDS (415 lines)
    - QualityManagementMixin: NC, CAPA, SOP, Audit, KPI, Training (736 lines) [Phase 3]
    - AnalyticsMixin: Dashboards, Trends, Reports, Alerts (943 lines) [Phase 4]
    """

    def __init__(self, user: str):
        self.user = user
        self.settings = self._get_settings()
        # Honour `default_provider` on the mention path. This used to build an
        # OpenAI client unconditionally, so a site configured for MiniMax or
        # Ollama still billed OpenAI -- and once the OpenAI credit was gone it
        # returned 429 while the UI showed a local provider.
        self.provider = None
        self.client = None
        self.provider_name = ""
        provider_name = (self.settings.get("default_provider") or "").strip()
        if provider_name:
            try:
                self.provider = get_provider(provider_name, self.settings)
                self.provider_name = provider_name.lower()
            except (ValueError, Exception):
                # Unknown or mis-configured provider must not take the agent
                # down; fall through to the OpenAI path below and say so.
                frappe.log_error(
                    f"provider {provider_name!r} could not be built; falling back to OpenAI",
                    "raven_ai_agent provider selection")
                self.provider = None
        # OpenAI stays the fallback when `default_provider` is unset or failed.
        # `self.client` is kept populated for the OpenAI case because other call
        # sites still reach for the raw SDK client.
        if self.provider is not None:
            self.client = getattr(self.provider, "client", None)
        elif self.settings.get("openai_api_key"):
            self.provider = get_provider("openai", self.settings)
            self.provider_name = "openai"
            self.client = getattr(self.provider, "client", None)
        # `model` in AI Agent Settings is the OPENAI model name (it lives in the
        # OpenAI section of the doctype). Every provider's chat() does
        # `model = model or self.default_model`, so passing it unconditionally
        # made an OpenAI name win over the provider's own default -- a MiniMax
        # provider was being asked for "gpt-4o-mini". Only hand it to OpenAI;
        # everyone else falls through to the model their key implies.
        self.model = self.settings.get("model", "gpt-4o-mini")
        if self.provider_name and self.provider_name != "openai":
            self.model = None
        self.autonomy_level = 1  # Default to COPILOT

    def _get_settings(self) -> Dict:
        """Load AI Agent Settings - tries multiple sources"""
        # Try 1: Our AI Agent Settings doctype
        try:
            settings = frappe.get_single("AI Agent Settings")
            # Read the UNENCRYPTED field first. `get_password` raises when a
            # ciphertext was written under a different encryption key -- the
            # normal state of a restored site -- and because both reads sat in
            # one `try`, that single failure aborted the branch before
            # `default_provider` was ever looked at. The dict then fell back to
            # a 4-key shape with no provider in it, so a site set to MiniMax
            # silently answered as OpenAI. Node A proved it by repairing
            # decryption for this one field: 4 keys -> 15, default_provider
            # 'MiniMax'. One variable, effect flipped.
            provider = (settings.get("default_provider") or "").strip()
            api_key = _safe_password(settings, "openai_api_key")
            # Previously this returned ONLY when an OpenAI key existed, so a
            # site configured purely for MiniMax/Ollama fell through to `{}`
            # and no provider could be selected at all.
            if api_key or provider:
                out = {
                    "openai_api_key": api_key,
                    "default_provider": provider,
                    "model": settings.model or "gpt-4o-mini",
                    "max_tokens": settings.max_tokens or 2000,
                    "confidence_threshold": settings.confidence_threshold or 0.7,
                }
                # Pass the per-provider credentials through so get_provider()
                # can build something other than OpenAI.
                for f in ("minimax_api_key", "minimax_cp_key", "deepseek_api_key",
                          "claude_api_key"):
                    out[f] = _safe_password(settings, f)
                for f in ("minimax_group_id", "minimax_model", "ollama_base_url",
                          "ollama_model", "deepseek_model", "claude_model"):
                    out[f] = settings.get(f)
                return out
        except Exception:
            pass

        # Try 2: Raven's AI Settings (Raven Settings doctype)
        try:
            raven_settings = frappe.get_single("Raven Settings")
            api_key = raven_settings.get_password("openai_api_key")
            if api_key:
                return {
                    "openai_api_key": api_key,
                    "model": "gpt-4o-mini",
                    "max_tokens": 2000,
                    "confidence_threshold": 0.7
                }
        except Exception:
            pass

        # Try 3: Site config fallback
        api_key = frappe.conf.get("openai_api_key")
        if api_key:
            return {
                "openai_api_key": api_key,
                "model": "gpt-4o-mini",
                "max_tokens": 2000,
                "confidence_threshold": 0.7
            }

        return {}

    def process_query(self, query: str, conversation_history: List[Dict] = None, channel_id: str = "") -> Dict:
        """Main processing function"""

        query_lower = query.lower()

        # Handle help/capabilities command
        if any(h in query_lower for h in ["help", "capabilities", "what can you do", "que puedes hacer", "ayuda"]):
            return {
                "success": True,
                "response": f"[CONFIDENCE: HIGH] [AUTONOMY: LEVEL 1]\n{CAPABILITIES_LIST}",
                "autonomy_level": 1,
                "context_used": {"help": True}
            }

        # Determine autonomy level
        suggested_autonomy = self.determine_autonomy(query)

        # Try workflow command first (Level 2/3 operations)
        is_force = query.startswith("!")
        clean_query = query.lstrip("!").strip() if is_force else query

        workflow_result = self.execute_workflow_command(clean_query, channel_id=channel_id)
        if workflow_result:
            # With ! prefix, execute directly without confirmation
            if is_force:
                if workflow_result.get("requires_confirmation") or workflow_result.get("preview"):
                    workflow_result = self.execute_workflow_command(clean_query, channel_id=channel_id, confirm=True)

                if workflow_result.get("success"):
                    return {
                        "success": True,
                        "response": f"[CONFIDENCE: HIGH] [AUTONOMY: LEVEL 2]\n\n{workflow_result.get('message', 'Operation completed.')}",
                        "autonomy_level": 2,
                        "context_used": {"workflow": True}
                    }
                elif workflow_result.get("error"):
                    return {
                        "success": False,
                        "response": f"[CONFIDENCE: HIGH] [AUTONOMY: LEVEL 2]\n\n❌ Error: {workflow_result['error']}",
                        "autonomy_level": 2,
                        "context_used": {"workflow": True}
                    }

            # Without ! prefix - show preview for confirmation
            if workflow_result.get("requires_confirmation") or workflow_result.get("preview"):
                cache_key = f"pending_confirm:{self.user}:{channel_id}"
                frappe.cache().set_value(cache_key, query, expires_in_sec=300)
                frappe.logger().info(f"[Workflow] Stored pending command for confirm: {query}")
                return {
                    "success": True,
                    "response": f"[CONFIDENCE: HIGH] [AUTONOMY: LEVEL 2]\n\n{workflow_result.get('message') or workflow_result.get('preview', 'Ready to execute. Use ! to confirm.')}",
                    "autonomy_level": 2,
                    "context_used": {"workflow": True}
                }
            elif workflow_result.get("success"):
                return {
                    "success": True,
                    "response": f"[CONFIDENCE: HIGH] [AUTONOMY: LEVEL 2]\n\n{workflow_result.get('message', 'Operation completed.')}",
                    "autonomy_level": 2,
                    "context_used": {"workflow": True}
                }
            elif workflow_result.get("error"):
                return {
                    "success": False,
                    "response": f"[CONFIDENCE: HIGH] [AUTONOMY: LEVEL 2]\n\n❌ Error: {workflow_result['error']}",
                    "autonomy_level": 2,
                    "context_used": {"workflow": True}
                }

        # === FIX: Cache LLM-path commands requiring confirmation ===
        is_confirm = any(word in query_lower for word in ["confirm", "yes", "proceed", "do it", "execute", "si", "confirmar"])

        if query.startswith("!"):
            is_confirm = True
        elif suggested_autonomy >= 2 and not is_confirm:
            cache_key = f"pending_confirm:{self.user}:{channel_id}"
            existing = frappe.cache().get_value(cache_key)
            if not existing:
                frappe.cache().set_value(cache_key, query, expires_in_sec=300)
                frappe.logger().info(f"[LLM Path] Stored pending command for confirm (autonomy={suggested_autonomy}): {query}")

        # Build context
        morning_briefing = self.get_morning_briefing()
        erpnext_context = self.get_erpnext_context(query)
        relevant_memories = self.search_memories(query)

        memories_text = "\n".join([f"- {m['content']}" for m in relevant_memories])

        # Build messages
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "system", "content": f"## Context\n{morning_briefing}\n\n## ERPNext Data\n{erpnext_context}\n\n## Relevant Memories\n{memories_text}"}
        ]

        # Add conversation history
        if conversation_history:
            messages.extend(conversation_history[-10:])

        # Add current query with autonomy context
        autonomy_warning = ""
        if query.startswith("!"):
            autonomy_warning = "\n\n✅ EXECUTE DIRECTLY - User has confirmed with ! prefix. Perform the action without asking for confirmation."
        elif suggested_autonomy >= 2:
            autonomy_warning = f"\n\n⚠️ This query suggests LEVEL {suggested_autonomy} autonomy. Please confirm before executing any changes. (Tip: Use `@ai !command` to skip confirmation)"

        messages.append({"role": "user", "content": query + autonomy_warning})

        # Bug fix: Check if API key is available before calling LLM
        # `self.provider`, not `self.client`: a MiniMax or Ollama provider has no
        # OpenAI SDK client, so gating on `self.client` reported "not configured"
        # for a correctly configured non-OpenAI site.
        if not self.provider:
            return {
                "success": False,
                "response": "❌ AI service not configured. Please set a Default AI Provider and its key in AI Agent Settings, Raven Settings, or site config. Without one, I can only perform basic queries that don't require AI.",
                "error": "NO_PROVIDER_CONFIGURED"
            }

        # Call LLM
        try:
            # Every provider implements chat(); the raw SDK call only ever
            # worked for OpenAI, which is what pinned this path to OpenAI.
            answer = self.provider.chat(
                messages=messages,
                model=self.model,
                max_tokens=self.settings.get("max_tokens", 2000),
                temperature=0.3,
            )

            # Phase 8A: Anti-Hallucination Validation
            # Extract context data from erpnext_context for validation
            context_data = {}
            if erpnext_context:
                # Try to extract key data from erpnext_context for validation
                import re
                # Extract document name if present
                doc_match = re.search(r'(?:SO|QTN|DN|SI|WO|MR|Purchase Order)[\s\-]?[\w\-\.]+', erpnext_context, re.IGNORECASE)
                if doc_match:
                    context_data["document_name"] = doc_match.group()
                
                # Extract amounts
                amounts = re.findall(r'(?:total|grand_total|amount|balance)[:\s]+\$?([\d,]+\.?\d*)', erpnext_context, re.IGNORECASE)
                if amounts:
                    try:
                        context_data["amount"] = float(amounts[0].replace(',', ''))
                    except ValueError:
                        pass
                
                # Extract status
                status_match = re.search(r'status[:\s]+(\w+)', erpnext_context, re.IGNORECASE)
                if status_match:
                    context_data["status"] = status_match.group(1)
            
            # Validate response against real data
            validation_result = None
            try:
                from raven_ai_agent.api.truth_hierarchy import validate_and_sanitize
                validation_result = validate_and_sanitize(answer, context_data)
                
                # Log validation results
                if not validation_result.get("validated", True):
                    frappe.logger().warning(
                        f"[Anti-Hallucination] Validation failed for response. "
                        f"Confidence: {validation_result.get('confidence', 0):.2f}, "
                        f"Corrections: {len(validation_result.get('corrections', []))}"
                    )
                
                # Use the validated/sanitized response
                answer = validation_result.get("final_response", answer)
                
            except Exception as e:
                # Validation should never break the response
                frappe.logger().warning(f"[Anti-Hallucination] Validation error (non-fatal): {e}")

            return {
                "success": True,
                "response": answer,
                "autonomy_level": suggested_autonomy,
                "context_used": {
                    "memories": len(relevant_memories),
                    "erpnext_data": bool(erpnext_context)
                }
            }

        except Exception as e:
            return {
                "success": False,
                "error": str(e),
                "response": f"[CONFIDENCE: UNCERTAIN]\n\nI encountered an error processing your request: {str(e)}"
            }


# ==================== API ENTRY POINTS ====================
# The mentions handle_raven_message answers. Each entry mirrors one branch of
# its routing below; a message matching none of them reaches no agent there.
_AGENT_SUBSTRINGS = (
    "sales_order_bot", "sales_order_follow_up", "rnd_bot", "executive", "iot",
    "manufacturing", "@mfg", "@workflow", "@orchestrator", "@pipeline",
)
_AGENT_PREFIXES = ("@ai", "@payment")


def _agent_addressed(plain_text: str) -> bool:
    """True when handle_raven_message would hand this text to an agent.

    Kept as wide as the routing below (a substring match there is a substring
    match here), so the E.2 switch sits in front of every branch.
    """
    low = (plain_text or "").lower()
    return low.startswith(_AGENT_PREFIXES) or any(s in low for s in _AGENT_SUBSTRINGS)


@frappe.whitelist()
def process_message(message: str, conversation_history: str = None) -> Dict:
    """API endpoint for processing messages"""
    from raven_ai_agent.api import ai_settings
    off = ai_settings.api_switched_off()  # TASKS-472 E.2
    if off is not None:
        return off
    user = frappe.session.user
    agent = RaymondLucyAgent(user)

    history = json.loads(conversation_history) if conversation_history else []

    return agent.process_query(message, history)


@frappe.whitelist()
def handle_raven_message(doc=None, method=None):
    """Hook for Raven message integration - handles @ai and @bot_name mentions in any channel
    
    Args:
        doc: Raven Message document or document name (for after_insert hook or direct call)
        method: The method that triggered the hook (e.g., "after_insert")
    """
    from bs4 import BeautifulSoup

    try:
        # Handle direct call with message name string instead of doc object
        if isinstance(doc, str):
            doc_name = doc
            doc = frappe.get_doc("Raven Message", doc_name)
        
        # Skip bot messages to avoid infinite loops
        if doc.is_bot_message:
            return

        if not doc.text:
            return

        # Strip HTML to get plain text (Raven wraps messages in <p> tags)
        plain_text = BeautifulSoup(doc.text, "html.parser").get_text().strip()

        # TASKS-472 E.2: the on/off switch. A message that no agent would take
        # leaves here as before, without reading any settings. A message for
        # an agent goes no further unless AI Agent Settings.enabled is 1:
        # off means no routing, no provider call, nothing posted.
        if not _agent_addressed(plain_text):
            return
        from raven_ai_agent.api import ai_settings
        try:
            if not ai_settings.is_enabled():
                return
        except ai_settings.AISettingsUnavailable:
            return

        frappe.logger().info(f"[AI Agent] Raw text: {doc.text[:100]}")
        frappe.logger().info(f"[AI Agent] Plain text: {plain_text[:100]}")

        query = None
        bot_name = None

        # ==================== PIPELINE V2 (feature-flagged) ====================
        # When AI Agent Settings.agent_pipeline_v2_enabled is on, @ai messages
        # are acknowledged instantly and processed by RaymondLucyAgentV2 in a
        # background job. Legacy pipeline below remains untouched when off.
        if plain_text.lower().startswith("@ai"):
            try:
                from raven_ai_agent.api import pipeline_v2
                if pipeline_v2.is_enabled():
                    pipeline_v2.dispatch(
                        message_name=doc.name,
                        channel_id=doc.channel_id,
                        query=plain_text[3:].strip(),
                        user=doc.owner,
                    )
                    return
            except Exception:
                frappe.logger().warning(
                    "[AI Agent] Pipeline V2 dispatch failed; falling back to legacy",
                    exc_info=True,
                )
        # ==================== END PIPELINE V2 ====================

        # ==================== PRE-PROCESSOR: Data Quality Scanner ====================
        # Run scanner FIRST for scan/validate commands - pre-flight validation
        # This bypasses routing complexity and ensures data quality checks run before operations
        if plain_text.lower().startswith("@ai"):
            query = plain_text[3:].strip()
            q_lower = query.lower()
            
            # T141: COA validation -> coa_validator skill (before DQS grabs "validate")
            if re.search(r"coa[-\s]?\d{2}[-\s]?\d{3,4}", q_lower) or "validate coa" in q_lower or "validar coa" in q_lower:
                try:
                    from raven_ai_agent.skills.router import SkillRouter
                    _coa = SkillRouter().route(query)
                    if _coa and _coa.get("handled"):
                        frappe.get_doc({
                            "doctype": "Raven Message",
                            "channel_id": doc.channel_id,
                            "text": _coa.get("response", "Validation complete."),
                            "message_type": "Text",
                            "is_bot_message": 1
                        }).insert(ignore_permissions=True)
                        return
                except Exception:
                    pass
            scanner_keywords = ["scan", "validate", "pre-flight", "preflight", "repair", "solve"]
            if any(kw in q_lower for kw in scanner_keywords):
                try:
                    from raven_ai_agent.skills.data_quality_scanner.skill import DataQualityScannerSkill
                    scanner = DataQualityScannerSkill()
                    scanner_result = scanner.handle(query, {"channel_id": doc.channel_id})
                    
                    if scanner_result and scanner_result.get("handled"):
                        response_text = scanner_result.get("response", "Scan complete.")
                        reply_doc = frappe.get_doc({
                            "doctype": "Raven Message",
                            "channel_id": doc.channel_id,
                            "text": response_text,
                            "message_type": "Text",
                            "is_bot_message": 1
                        })
                        reply_doc.insert(ignore_permissions=True)
                        return
                except Exception:
                    # Continue with normal routing if scanner fails
                    pass
        # ==================== END PRE-PROCESSOR ====================

        # Check for @ai trigger (now on plain text) — route to correct agent by intent
        if plain_text.lower().startswith("@ai"):
            # Detect intent to route to specialized agents
            q_lower = query.lower()

            # Phase 4: Analytics commands route to RaymondLucyAgent (default)
            analytics_keywords = [
                "dashboard", "tablero", "trend", "tendencia",
                "report daily", "report weekly", "report monthly",
                "reporte diario", "reporte semanal", "reporte mensual",
                "alerts status", "alerts check", "alerts configure",
                "alerta", "executive overview", "resumen ejecutivo",
                "financial snapshot", "quality metric", "kpi dashboard"
            ]
            is_analytics = any(kw in q_lower for kw in analytics_keywords)
            if is_analytics:
                bot_name = "sales_order_bot"  # Routes to RaymondLucyAgent which has AnalyticsMixin

            # Enhanced keyword lists for better distribution
            mfg_keywords = [
                "work order", "create wo", "submit wo", "manufacture",
                "transfer material", "check material", "mfg-wo", "wo plan",
                "create batch", "show work order", "list work order",
                "mis ordenes", "show wo", "mfg status", "mfg dashboard",
                "manufacturing status", "manufacturing dashboard",
                "finish work order", "complete work order",
                "material receipt", "material issue", "stock entry",
                "job card", "production plan", "bom creator",
                "quality check", "quality inspection", "qc pass", "qc fail"
            ]
            pay_keywords = [
                "payment", "outstanding", "unpaid", "reconcile",
                "acc-sinv", "acc-pay", "sinv-", "purchase invoice",
                "sales invoice", "payment entry", "make payment",
                "receive payment", "payment received"
            ]
            orch_keywords = [
                "@workflow", "pipeline status", "run full cycle", "run pipeline",
                "dry run", "validate so", "full cycle", "complete workflow"
            ]
            batch_keywords = [
                "batch create", "batch run", "batch status", "batch process",
                "lote crear", "lote ejecutar", "lote status"
            ]
            validator_keywords = [
                "diagnosis", "diagnose", "validate ", "audit pipeline",
                "check payment", "check pago", "pipeline health",
                "verify so", "verify sales order", "sync so", "fix so",
                "sync sales order", "fix sales order", "!sync", "!fix",
                "audit bom", "check bom", "validate bom",
                # Check data commands for quotations
                "check data ", "check data SAL-", "check data QUOT-",
                # Fix commands - route to task_validator for actual fixes
                "fix", "fix ", "fix SAL-", "fix QUOT-", "fix SO-",
                # Pipeline commands - route to task_validator
                "pipeline", "pipeline SAL-QTN-", "pipeline SAL-ORD-", "pipeline QUOT-",
                "pipeline "  # Must be last - catches "pipeline" alone
            ]

            # === SCANNER/DATA QUALITY commands - route to SkillRouter (before SO check) ===
            scanner_keywords = [
                "scan", "pre-flight", "preflight",
                "quality check", "check address", "check account", "check invoice",
                "verificar"
            ]
            
            # DEBUG: Log the query and matching
            frappe.logger().info(f"[AI Agent] Query: '{q_lower}' | Scanner keywords: {scanner_keywords}")
            
            if any(kw in q_lower for kw in scanner_keywords):
                frappe.logger().info(f"[AI Agent] MATCHED scanner keywords, bot_name=None")
                bot_name = None  # Will route to SkillRouter in else case below
            
            # === PRIORITY: Payment-linked commands (ACC-SINV, ACC-PAY) - BEFORE validator ===
            # This must come BEFORE validator_keywords to route payment commands to payment_bot
            if re.search(r'ACC-SINV-|ACC-PAY-|sinv-|acc-sinv|acc-pay', q_lower, re.IGNORECASE):
                bot_name = "payment_bot"
            
            # === PRIORITY: Validator keywords BEFORE SO pattern ===
            # "diagnose SAL-QTN-00752" contains "00752" matching SO-\d+, so check validator first
            if any(kw in q_lower for kw in validator_keywords):
                bot_name = "task_validator"
            # === PRIORITY: SO-linked commands always go to sales agent ===
            elif re.search(r'SO-\d+', q_lower, re.IGNORECASE) or re.search(r'from\s+SO', q_lower, re.IGNORECASE):
                # Exclude actual payment commands
                if not re.search(r'(?:reconcile|submit\s+ACC-PAY|ACC-PAY-\d+)', q_lower, re.IGNORECASE):
                    bot_name = "sales_order_follow_up"
                else:
                    # It's a payment command, continue to payment routing below
                    pass
            # === BATCH commands - route to BatchOrchestrator for generic batch processing ===
            elif q_lower.strip().startswith("batch "):
                bot_name = "batch_orchestrator"
            # === Batch commands via keywords ===
            elif any(kw in q_lower for kw in batch_keywords):
                bot_name = "batch_orchestrator"
            # === Legacy: Specific batch invoice/delivery commands go to sales agent ===
            elif "batch" in q_lower and ("invoice" in q_lower or "factura" in q_lower or "delivery" in q_lower):
                bot_name = "sales_order_follow_up"
            # Route by priority (more specific first) — skip if analytics already matched
            elif is_analytics:
                pass  # Already set to sales_order_bot → RaymondLucyAgent
            elif any(kw in q_lower for kw in validator_keywords):
                bot_name = "task_validator"
            elif any(kw in q_lower for kw in orch_keywords):
                bot_name = "workflow_orchestrator"
            elif any(kw in q_lower for kw in mfg_keywords):
                bot_name = "manufacturing_bot"
            elif any(kw in q_lower for kw in pay_keywords):
                bot_name = "payment_bot"
            elif any(kw in q_lower for kw in [
                "sensor", "sensors", "temperature", "temperatura",
                "humidity", "humedad", "motion", "movimiento",
                "light", "luz", "iot", "rpi", "raspberry",
                "sensor reading", "sensor status", "sensor history",
                "sensor alert", "read sensor", "bot status",
                "dht11", "dht22"
            ]) or re.search(r"\bL\d{2}\b", q_lower, re.IGNORECASE):
                # IoT/sensor commands route to SkillRouter -> iot_sensor_manager
                bot_name = None
                frappe.logger().info(f"[AI Agent] IoT keywords matched, routing to SkillRouter")
            else:
                # Default: route unknown @ai queries to SkillRouter (NOT sales_order_bot)
                bot_name = None

        # Check for @sales_order_bot mention
        elif "sales_order_bot" in plain_text.lower():
            query = plain_text.replace("@sales_order_bot", "").strip()
            if not query:
                query = "help"
            bot_name = "sales_order_bot"

        # Check for @sales_order_follow_up bot
        elif "sales_order_follow_up" in plain_text.lower():
            query = plain_text.lower().replace("@sales_order_follow_up", "").strip()
            if not query:
                query = "help"
            bot_name = "sales_order_follow_up"

        # Check for @rnd_bot
        elif "rnd_bot" in plain_text.lower():
            query = plain_text.lower().replace("@rnd_bot", "").strip()
            if not query:
                query = "help"
            bot_name = "rnd_bot"

        # Check for @executive bot
        elif "executive" in plain_text.lower():
            query = plain_text.lower().replace("@executive", "").strip()
            if not query:
                query = "helicopter"
            bot_name = "executive"

        # Check for @iot bot
        elif "iot" in plain_text.lower():
            query = plain_text.lower().replace("@iot", "").strip()
            if not query:
                query = "help"
            bot_name = "iot"

        # Check for @manufacturing or @mfg bot
        elif "manufacturing" in plain_text.lower() or "@mfg" in plain_text.lower():
            query = plain_text
            for tag in ["@manufacturing", "@Manufacturing", "@mfg", "@MFG"]:
                query = query.replace(tag, "")
            query = query.strip()
            if not query:
                query = "help"
            bot_name = "manufacturing_bot"

        # Check for @payment bot (also handles @ai payment)
        # Add support for @ai payment prefix - strip both prefixes
        if plain_text.lower().startswith("@ai payment"):
            # Handle @ai payment commands
            query = plain_text
            for tag in ["@ai payment", "@AI PAYMENT", "@Ai payment"]:
                query = query.replace(tag, "")
            query = query.strip()
            if not query:
                query = "help"
            bot_name = "payment_bot"
        elif plain_text.lower().startswith("@payment"):
            query = plain_text
            for tag in ["@payment", "@Payment"]:
                query = query.replace(tag, "")
            query = query.strip()
            if not query:
                query = "help"
            bot_name = "payment_bot"

        # Check for @workflow or @orchestrator or @pipeline bot
        elif any(kw in plain_text.lower() for kw in ["@workflow", "@orchestrator", "@pipeline"]):
            query = plain_text
            for tag in ["@workflow", "@Workflow", "@orchestrator", "@Orchestrator", "@pipeline", "@Pipeline"]:
                query = query.replace(tag, "")
            query = query.strip()
            if not query:
                query = "help"
            bot_name = "workflow_orchestrator"

        if not query:
            return

        user = doc.owner
        frappe.logger().info(f"[AI Agent] Routing: {bot_name} | User: {user} | Query: {query[:50]}...")

        # Use ignore_permissions flag instead of switching user
        original_ignore = frappe.flags.ignore_permissions
        try:
            frappe.flags.ignore_permissions = True

            # Route to specialized agent based on bot_name
            if bot_name == "sales_order_follow_up":
                from raven_ai_agent.agents import SalesOrderFollowupAgent
                so_agent = SalesOrderFollowupAgent(user)
                response = so_agent.process_command(query)
                result = {"success": True, "response": response}
            elif bot_name == "rnd_bot":
                from raven_ai_agent.agents import RnDAgent
                rnd_agent = RnDAgent(user)
                response = rnd_agent.process_command(query)
                result = {"success": True, "response": response}
            elif bot_name == "executive":
                from raven_ai_agent.agents.executive_agent import ExecutiveAgent
                exec_agent = ExecutiveAgent(user)
                response = exec_agent.process_command(query)
                result = {"success": True, "response": response}
            elif bot_name == "iot":
                from raven_ai_agent.agents.iot_agent import IoTAgent
                iot_agent = IoTAgent(user)
                result = iot_agent.process_command(query)
            elif bot_name == "manufacturing_bot":
                from raven_ai_agent.agents.manufacturing_agent import ManufacturingAgent
                mfg_agent = ManufacturingAgent(user)
                response = mfg_agent.process_command(query)
                result = {"success": True, "response": response}
            elif bot_name == "payment_bot":
                from raven_ai_agent.agents.payment_agent import PaymentAgent
                pay_agent = PaymentAgent(user)
                response = pay_agent.process_command(query)
                result = {"success": True, "response": response}
            elif bot_name == "workflow_orchestrator":
                from raven_ai_agent.agents.workflow_orchestrator import WorkflowOrchestrator
                wf_agent = WorkflowOrchestrator(user)
                response = wf_agent.process_command(query)
                result = {"success": True, "response": response}
            elif bot_name == "batch_orchestrator":
                from raven_ai_agent.agents.batch_orchestrator import BatchOrchestrator
                batcher = BatchOrchestrator(user)
                response = batcher.process_command(query)
                result = {"success": True, "response": response}
            elif bot_name == "task_validator":
                from raven_ai_agent.agents.task_validator import TaskValidator
                try:
                    validator = TaskValidator()
                    validator_result = validator.handle(query, {"channel_id": doc.channel_id} if doc else None)
                    frappe.logger().info(f"[AI Agent] TaskValidator result: {validator_result}")
                    if validator_result:
                        # Handle response, message, and error keys from task_validator
                        if validator_result.get("error"):
                            # Return error message properly
                            result = {"success": False, "response": f"Error: {validator_result.get('error')}"}
                        else:
                            response_text = validator_result.get("response") or validator_result.get("message") or "Validation complete"
                            result = {"success": True, "response": response_text}
                    else:
                        result = {"success": False, "response": "Could not process validator command. Try: `@ai diagnose SAL-QTN-XXXX`"}
                except Exception as e:
                    frappe.logger().error(f"[AI Agent] TaskValidator error: {e}")
                    result = {"success": False, "response": f"Error: {str(e)}"}
            else:
                # Try SkillRouter for other specialized skills
                try:
                    from raven_ai_agent.skills.router import SkillRouter
                    router = SkillRouter()
                    router_result = router.route(query)
                    if router_result and router_result.get("handled"):
                        result = {"success": True, "response": router_result.get("response", "Skill executed.")}
                        # Attribute reply to the skill-specific bot instead of sales_order_bot
                        skill_name = router_result.get("skill") or getattr(router_result, "skill", None)
                        # Map skill -> bot. For now: any IoT skill answer comes from iot_sensor_bot
                        if "iot" in str(skill_name or "").lower() or any(
                            kw in query.lower() for kw in [
                                "sensor","temperature","temperatura","humidity","humedad",
                                "motion","movimiento","light","luz","iot","rpi",
                                "dht11","dht22","raspberry"
                            ]
                        ) or re.search(r"\bL\d{2}\b", query, re.IGNORECASE):
                            if frappe.db.exists("Raven Bot", "iot_sensor_bot"):
                                bot_name = "iot_sensor_bot"
                                frappe.logger().info("[AI Agent] Skill response attributed to iot_sensor_bot")
                    else:
                        agent = RaymondLucyAgent(user)
                        result = agent.process_query(query, channel_id=doc.channel_id)
                except Exception as e:
                    frappe.logger().error(f"[AI Agent] SkillRouter error: {e}")
                    agent = RaymondLucyAgent(user)
                    result = agent.process_query(query, channel_id=doc.channel_id)
        finally:
            frappe.flags.ignore_permissions = original_ignore

        frappe.logger().info(f"[AI Agent] Result: success={result.get('success')}")

        # Get bot for proper message sending
        bot = None
        if bot_name:
            try:
                bot = frappe.get_doc("Raven Bot", bot_name)
            except frappe.DoesNotExistError:
                frappe.logger().warning(f"[AI Agent] Bot {bot_name} not found, trying iot_sensor_bot")
                try:
                    bot = frappe.get_doc("Raven Bot", "iot_sensor_bot")
                except Exception:
                    frappe.logger().warning(f"[AI Agent] iot_sensor_bot not found either")
        else:
            # Default sender for skill-routed/unknown queries: iot_sensor_bot (NOT sales)
            try:
                bot = frappe.get_doc("Raven Bot", "iot_sensor_bot")
            except frappe.DoesNotExistError:
                frappe.logger().warning("[AI Agent] iot_sensor_bot not found, falling back")
                try:
                    bot = frappe.get_doc("Raven Bot", "sales_order_bot")
                except Exception:
                    frappe.logger().warning("[AI Agent] No default bot available")

        response_text = result.get("response") or result.get("message") or result.get("error") or "No response generated"
        link_doctype = result.get("link_doctype")
        link_document = result.get("link_document")

        if bot:
            bot.send_message(
                channel_id=doc.channel_id,
                text=response_text,
                markdown=True,
                link_doctype=link_doctype,
                link_document=link_document
            )
        else:
            # Fallback: create message directly - use default bot to avoid "Raven User None not found" error
            # Try to get a valid bot, fallback to sales_order_bot if not specified
            default_bot = bot_name if bot_name else "iot_sensor_bot"
            reply_doc = frappe.get_doc({
                "doctype": "Raven Message",
                "channel_id": doc.channel_id,
                "text": response_text,
                "message_type": "Text",
                "is_bot_message": 1,
                "bot": default_bot
            })
            reply_doc.insert(ignore_permissions=True)
            frappe.db.commit()

            # Publish realtime event to notify frontend clients
            publish_message_created_event(reply_doc, doc.channel_id)
            frappe.logger().info(f"[AI Agent] Published realtime event for channel {doc.channel_id}")

        frappe.logger().info(f"[AI Agent] Reply sent to channel {doc.channel_id}")

    except Exception as e:
        frappe.logger().error(f"[AI Agent] Error: {str(e)}")
        frappe.log_error(f"AI Agent Error: {str(e)}", "Raven AI Agent")
        try:
            error_doc = frappe.get_doc({
                "doctype": "Raven Message",
                "channel_id": doc.channel_id,
                "text": f"❌ Error: {str(e)}",
                "message_type": "Text",
                "is_bot_message": 1
            })
            error_doc.insert(ignore_permissions=True)
            frappe.db.commit()

            # Publish realtime event for error message too
            publish_message_created_event(error_doc, doc.channel_id)
        except Exception:
            pass
