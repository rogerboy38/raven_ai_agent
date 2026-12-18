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
import contextlib

import frappe
from raven_ai_agent.api.app_log import app_logger  # TASKS-490 A1
from raven_ai_agent.api import agent_role
from raven_ai_agent.api import chat_guard
from raven_ai_agent.api import reply_labels
from raven_ai_agent.api import error_rows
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
from raven_ai_agent.api import retry  # TASKS-490 review 4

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
        # TASKS-472 E.4: AI Agent Settings, read strictly in one place; raises
        # AISettingsUnavailable instead of falling back to anything.
        self.settings = self._get_settings()
        # Honour `default_provider` on the mention path (2816ec0), then
        # `fallback_provider` -- and nothing else: there is no OpenAI fallback
        # and no key from site config or the environment.
        self.provider = None
        self.client = None
        self.provider_name = ""
        from raven_ai_agent.api import ai_settings
        from raven_ai_agent.api.llm_call import LoggedProvider
        for name in ai_settings.providers_in_use(self.settings):
            try:
                # Logged (TASKS-472 E.5): a failing call on it writes its row.
                self.provider = LoggedProvider(get_provider(name, self.settings), name)
                self.provider_name = name
                break
            except Exception as exc:
                # Not an Error Log row here: the call path writes one per
                # provider error (E.5); this only keeps the agent up for the
                # paths that need no provider.
                app_logger().warning(
                    f"[AI Agent] provider {name!r} could not be built: {type(exc).__name__}")
        # `self.client` is kept for the call sites that still reach for the
        # raw SDK client (OpenAI-compatible providers only).
        if self.provider is not None:
            self.client = getattr(self.provider, "client", None)
        # `model` in AI Agent Settings is the OPENAI model name (edc23f9): only
        # OpenAI receives it; every other provider uses its own default.
        self.model = self.settings.get("model") if self.provider_name == "openai" else None
        self.autonomy_level = 1  # Default to COPILOT

    @staticmethod
    def _workflow_reply(workflow_result: Dict) -> Dict:
        """A workflow command's answer: its plan, its result or its error."""
        # TASKS-502 A7.3: labels from the result (reply_labels), not constants
        from raven_ai_agent.api import reply_labels

        level = reply_labels.autonomy(workflow_result)
        head = reply_labels.prefix(workflow_result)
        # TASKS-519 F1: a handler's plan (``requires_confirmation``, its
        # preview with the confirm hint) is a plan, not an error
        is_plan = (workflow_result.get("requires_confirmation") and not workflow_result.get("error")
                   and workflow_result.get("success") is not False)
        if workflow_result.get("success") or is_plan:
            return {
                "success": True,
                "response": f"{head}{workflow_result.get('message') or workflow_result.get('preview') or 'Operation completed.'}",
                "autonomy_level": level,
                "context_used": {"workflow": True}
            }
        return {
            "success": False,
            "response": f"{head}❌ Error: {workflow_result.get('error') or workflow_result.get('message')}",
            "autonomy_level": level,
            "context_used": {"workflow": True}
        }

    def _get_settings(self) -> Dict:
        """AI Agent Settings, strictly (TASKS-472 E.4).

        There used to be two more tries -- Raven Settings and the site-config
        `openai_api_key`, both as OpenAI gpt-4o-mini -- which is how a site
        whose settings did not decrypt ended up calling OpenAI with an expired
        key. A settings failure now stops the caller instead.
        """
        from raven_ai_agent.api import ai_settings
        return ai_settings.load_settings()

    def process_query(self, query: str, conversation_history: List[Dict] = None, channel_id: str = "") -> Dict:
        """Main processing function"""

        query_lower = query.lower()

        # TASKS-527: the read-only Branch 0 audit, before the help words and the model
        from raven_ai_agent.api.handlers import branch0_audit
        if branch0_audit.target(query) is not None:
            return {"success": True, "response": branch0_audit.safe_answer(query), "autonomy_level": 1,
                    "context_used": {"workflow": True}}

        # Handle help/capabilities command
        if any(h in query_lower for h in ["help", "capabilities", "what can you do", "que puedes hacer", "ayuda"]):
            return {
                "success": True,
                "response": CAPABILITIES_LIST,  # TASKS-502 A7.3: a trigger word, no label
                "autonomy_level": 1,
                "context_used": {"help": True}
            }

        # Determine autonomy level
        suggested_autonomy = self.determine_autonomy(query)

        # Try workflow command first. TASKS-501 A1/A4: it confirms, plans and
        # checks rights itself (chat_guard); nothing is cached here any more
        # (the old redis ``pending_confirm`` held the raw command text and
        # replayed it on any confirm-like word).
        workflow_result = self.execute_workflow_command(query, channel_id=channel_id)
        if workflow_result:
            return self._workflow_reply(workflow_result)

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

        # Call LLM: default_provider, then fallback_provider, nothing else.
        # Each provider error (also one that cannot be built) writes one Error
        # Log row carrying the ref the user is shown (TASKS-472 E.5); the user
        # never sees the provider's own error text.
        from raven_ai_agent.api import llm_call
        try:
            answer, _used = llm_call.call_llm(
                self.settings,
                messages,
                max_tokens=self.settings.get("max_tokens", 2000),
                temperature=0.3,
                factory=get_provider,
            )
        except llm_call.ProviderCallFailed as exc:
            return {
                "success": False,
                "error": "PROVIDER_ERROR",
                "error_ref": exc.ref,
                "response": llm_call.provider_failed_reply(exc),
            }

        try:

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
                    app_logger().warning(
                        f"[Anti-Hallucination] Validation failed for response. "
                        f"Confidence: {validation_result.get('confidence', 0):.2f}, "
                        f"Corrections: {len(validation_result.get('corrections', []))}"
                    )
                
                # Use the validated/sanitized response
                answer = validation_result.get("final_response", answer)
                
            except Exception as e:
                # Validation should never break the response
                app_logger().warning(f"[Anti-Hallucination] Validation error (non-fatal): {type(e).__name__}")

            return {
                "success": True,
                # TASKS-502 A7.3: the model's own labels are computed by nothing
                "response": reply_labels.strip_self_labels(answer),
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
                "response": f"[CONFIDENCE: UNCERTAIN]\n\nI encountered an error processing your request: {type(e).__name__}"
            }


# ==================== API ENTRY POINTS ====================
# TASKS-473 F.4: a bot answers only when it is addressed by its @mention. The
# mentions handle_raven_message answers; each one is a branch of its routing
# below, and a message that mentions none of them reaches no agent there.
#   - read at the start of the message: @payment
#   - read anywhere in the message: @ai (TASKS-475e ruling 8) and the named
#     bots' handles
# A bare word ("iot", "executive", "manufacturing", inside a word or not)
# routes nothing. A mention is "@" + handle as a whole token, any case: not
# inside a word or an address ("@aircraft", "@iot_x", "x@iot", "@iot.invalid").
_START_MENTIONS = ("payment",)
# "iot_sensor_bot" (second read, finding 3) is the IoT bot's own Raven name,
# the mention Raven's @-picker inserts; it routes like "@iot".
_BOT_MENTIONS = (
    "ai",  # TASKS-475e ruling 8: anywhere, as the bot handles
    "sales_order_bot", "sales_order_follow_up", "rnd_bot", "executive", "iot",
    "iot_sensor_bot", "manufacturing", "mfg", "workflow", "orchestrator", "pipeline",
)
_MENTION_RE = {
    handle: re.compile(rf"(?<![\w.@])@{handle}(?![\w@-]|\.\w)", re.IGNORECASE)
    for handle in _START_MENTIONS + _BOT_MENTIONS
}


def _mentions(plain_text: str, handle: str) -> bool:
    """True when the text holds the @mention of this handle anywhere."""
    return bool(_MENTION_RE[handle].search(plain_text or ""))


def _starts_with_mention(plain_text: str, handle: str) -> bool:
    """True when the text begins with the @mention of this handle."""
    return bool(_MENTION_RE[handle].match(plain_text or ""))


# TASKS-475e ruling 8: the @ai mention (wherever it stands) and the spaces
# after it, taken out of the text to give the query, as the bot handles are.
_AI_MENTION_STRIP = re.compile(_MENTION_RE["ai"].pattern + r"[ \t]*", re.IGNORECASE)


def _ai_query(plain_text: str) -> str:
    """The text with every @ai mention removed, stripped: the @ai query."""
    return _AI_MENTION_STRIP.sub("", plain_text or "").strip()


def _typed_query(plain_text: str) -> str:
    """TASKS-527 5b/6: the Branch 0 audit's text as the author typed it (case
    kept, rule 6): the agent-handle mentions at the START of the message
    removed, nothing else. A mention inside or after the name stays part of
    it (so the name is not exact). Used by the @ai route and the other-handle
    route alike, so both read the same name from the same text."""
    text = (plain_text or "").strip()
    while True:
        m = _LEADING_MENTION.match(text)
        if not m:
            return text.strip()
        text = text[m.end():]


_LEADING_MENTION = re.compile(
    r"\s*(?:" + "|".join(p.pattern for p in _MENTION_RE.values()) + r")[ \t]*", re.IGNORECASE
)


# "@ai payment" (the @ai mention, then the word payment), wherever it stands.
_AI_PAYMENT_STRIP = re.compile(
    _MENTION_RE["ai"].pattern + r"[ \t]+payment[ \t]*", re.IGNORECASE
)


# Elements after which the plain text gets a line break (second read,
# finding 2). Raven's editor makes Shift+Enter a new paragraph, so
# "<p>Hi team</p><p>@iot status</p>" must read "Hi team\n@iot status", not
# "Hi team@iot status" (which is no mention). Inline elements (a mention's
# <span>, <strong>, ...) get no break, so a sentence reads as before.
_BLOCK_TAGS = (
    "p", "div", "br", "li", "ul", "ol", "blockquote", "pre", "tr",
    "h1", "h2", "h3", "h4", "h5", "h6",
)


def _message_plain_text(html: str) -> str:
    """A Raven Message's HTML as the plain text the routing reads."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html or "", "html.parser")
    for tag in soup.find_all(_BLOCK_TAGS):
        tag.insert_after("\n")
    return soup.get_text().strip()


# The sentence raven_ai_agent/api.py _send_raven_alert posts (as a non-bot
# Raven Message) for a sensor threshold breach:
#     "IoT ALERT from <device>:\n  <alert>\n  <alert>..."
# Matched exactly (case-sensitive prefix, the colon ending the first line, the
# two-space indent of the first alert line), so no other text is caught.
_SENSOR_ALERT_RE = re.compile(r"IoT ALERT from [^\n]*:\n  \S")


def _is_sensor_alert(plain_text: str) -> bool:
    """True for the sensor threshold alert _send_raven_alert produces."""
    return bool(_SENSOR_ALERT_RE.match(plain_text or ""))


def _agent_addressed(plain_text: str) -> bool:
    """True when handle_raven_message would hand this text to an agent.

    The same @mentions as the routing below (TASKS-473 F.4: mentions only,
    no bare words), so the E.2 switch sits in front of every branch.

    One exception (TASKS-472, second read, finding 2): a sensor threshold
    alert is a notice for people, not a question. Its "IoT" would match the
    @iot substring and send the device name and readings to the AI provider,
    so it is addressed to no agent: no routing, no provider call, no reply.
    """
    if _is_sensor_alert(plain_text):
        return False
    return any(_starts_with_mention(plain_text, h) for h in _START_MENTIONS) or any(
        _mentions(plain_text, h) for h in _BOT_MENTIONS
    )


# TASKS-473 F.5 (3): routing labels that are not the name of a Raven Bot.
# "@iot" routes as "iot", but its replies come from the Raven Bot
# iot_sensor_bot; asking Frappe for a Raven Bot "iot" made get_doc throw
# "Raven Bot iot not found", a message that reached the poster.
_REPLY_BOT = {"iot": "iot_sensor_bot"}
# TASKS-493 A7: the bot V1 answers a plain @ai with (``_answering_bot(None)``).
# TASKS-530: the fallback when AI Agent Settings names no usable reply bot.
AI_REPLY_BOT = "iot_sensor_bot"
# TASKS-530: the set values already logged as unusable by this process
_AI_REPLY_BOT_SKIPPED = set()


def _routed_as_mention(name):
    """TASKS-541 (SF-a): True when the mention of a bot named ``name`` ("@" + name, what Raven's @-picker inserts)
    would be routed: it matches one of the router's own mention patterns (``_MENTION_RE``, every handle of
    ``_START_MENTIONS`` and ``_BOT_MENTIONS``, searched as ``_mentions`` does). Wider than an exact key: Raven Bot
    names may hold spaces, so "AI Helper" is the mention "@AI Helper", routed as @ai."""
    text = "@" + str(name).strip()
    return any(_mentions(text, handle) for handle in _START_MENTIONS + _BOT_MENTIONS)


def ai_reply_bot():
    """TASKS-530: the one resolver of the ai handle's reply identity. The
    Raven Bot named in AI Agent Settings (``ai_settings.ai_reply_bot_setting``)
    when it is usable, else None: then today's names answer, unchanged.

    Usable on Raven 2.8.11: the Raven Bot exists, it has its Raven User
    (``raven_user``: ``send_message`` posts as that user), and that Raven
    User is enabled. Raven Bot has no switch of its own; its Raven User's
    ``enabled`` is the only one (Raven's member lists leave a disabled
    Raven User out). A set value that is missing or disabled leaves one
    log line (error level) per value and process, never an error for the
    answer."""
    from raven_ai_agent.api import ai_settings

    name = ai_settings.ai_reply_bot_setting()
    if not name:
        return None
    if str(name).strip().lower() == AI_REPLY_BOT:
        # TASKS-541 (SF-a): the fallback bot itself: None, with no read and no log line; the ai handle answers as
        # it does with no setting (as AI_REPLY_BOT, and by the same content rules)
        return None
    if _routed_as_mention(name):
        # TASKS-541: a bot whose mention (Raven's @-picker inserts its name) the router routes to a handle would
        # have messages to it answered by another agent: unusable, one error line per value and process
        if name not in _AI_REPLY_BOT_SKIPPED:
            _AI_REPLY_BOT_SKIPPED.add(name)
            app_logger().error(
                f"[AI Agent] AI Agent Settings' reply bot {name} is named like a routing key: "
                f"the ai handle answers as before"
            )
        return None
    try:
        user = frappe.db.get_value("Raven Bot", name, "raven_user")
        usable = isinstance(user, str) and bool(user) and str(
            frappe.db.get_value("Raven User", user, "enabled")) == "1"
    except Exception:
        usable = False
    if usable:
        return name
    if name not in _AI_REPLY_BOT_SKIPPED:
        _AI_REPLY_BOT_SKIPPED.add(name)
        # error level: Frappe's app loggers write ERROR and above outside the
        # dev server (frappe/utils/logger.py), and this line must be written
        app_logger().error(
            f"[AI Agent] AI Agent Settings' reply bot {name} is missing or its Raven User is disabled: "
            f"the ai handle answers as before"
        )
    return None


def _answering_bot(bot_name):
    """The Raven Bot that answers a message routed to ``bot_name`` (the
    reply and, TASKS-490 A5, the retry progress line), or None."""
    if bot_name:
        bot = _raven_bot(_REPLY_BOT.get(bot_name, bot_name))
        if bot is None:
            app_logger().warning(f"[AI Agent] Bot {bot_name} not found, trying iot_sensor_bot")
            bot = _raven_bot("iot_sensor_bot")
            if bot is None:
                app_logger().warning("[AI Agent] iot_sensor_bot not found either")
        return bot
    # Default sender for skill-routed/unknown queries: iot_sensor_bot (NOT sales)
    bot = _raven_bot("iot_sensor_bot")
    if bot is None:
        app_logger().warning("[AI Agent] iot_sensor_bot not found, falling back")
        bot = _raven_bot("sales_order_bot")
        if bot is None:
            app_logger().warning("[AI Agent] No default bot available")
    return bot


def _pre_outcome(replay: bool, route: str, called: bool, result, raised):
    """TASKS-501 J1: what the @ai pre-processor answers for one skill call,
    or None to go on (to the next pre-processor, the NOTHING_DONE below, or,
    for a fresh command, the main router).

    A fresh command: the skill's answer when it handled the message.
    A confirmed plan (``replay``), once the skill was called:
    - it raised: COMMAND_STOPPED with a ref (it may have changed something);
    - it handled the message: its response;
    - it answered without handling it: COMMAND_FAILED with a ref.
    Never "nothing done" after the skill ran: that is said only when the
    skill was not called at all."""
    handled = isinstance(result, dict) and result.get("handled")
    if not replay:
        return result.get("response", "Done.") if handled else None
    if not called:
        return None
    if raised is not None:
        return chat_guard.failure_reply(chat_guard.COMMAND_STOPPED, route, raised)
    if handled:
        return result.get("response", "Done.")
    return chat_guard.failure_reply(chat_guard.COMMAND_FAILED, route)


def _post_pre_reply(channel_id: str, text: str, bot_name=None, audit_plain: bool = False) -> None:
    """TASKS-501 I1: a reply of the @ai pre-processor, posted as the main V1
    path posts one: through the answering Raven Bot (``bot.send_message``),
    else as a Raven Message that names that bot (a bot message with no bot
    makes Raven raise "Raven User None not found" after saving the row).
    A failed post is logged (class only) and changes nothing else: the
    caller has already decided what happened and ends the message.

    TASKS-527 ``audit_plain``: ``text`` is the Branch 0 audit's PLAIN answer.
    The bot branch posts its markdown form (``for_raven``, rendered by
    send_message's md_to_html); the raw-insert fallback stores the same HTML
    (md_to_html of that form) so it reads alike. Other pre-replies are
    unchanged."""
    try:
        bot = _answering_bot(bot_name)
        if audit_plain:
            from raven_ai_agent.api.handlers import branch0_audit

            text = branch0_audit.for_raven(text)
            if not bot:
                text = frappe.utils.md_to_html(text).rstrip("\n")
        if bot:
            bot.send_message(channel_id=channel_id, text=text, markdown=True)
            return
        default_bot = _REPLY_BOT.get(bot_name, bot_name) if bot_name else "iot_sensor_bot"
        reply_doc = frappe.get_doc({
            "doctype": "Raven Message",
            "channel_id": channel_id,
            "text": text,
            "message_type": "Text",
            "is_bot_message": 1,
            "bot": default_bot,
        })
        reply_doc.insert(ignore_permissions=True)
        publish_message_created_event(reply_doc, channel_id)
    except Exception as exc:
        app_logger().warning(f"[AI Agent] pre-processor reply not posted: {type(exc).__name__}")


def _raven_bot(name: str):
    """The Raven Bot ``name``, or None when it cannot be read.

    ``frappe.get_doc`` for a missing document ``frappe.throw``s, which also
    queues a red "Raven Bot <name> not found" message for the poster; that
    entry is taken out again (ai_settings.forget_messages_since).
    """
    from raven_ai_agent.api import ai_settings

    shown = ai_settings.messages_shown()
    try:
        return frappe.get_doc("Raven Bot", name)
    except Exception:
        ai_settings.forget_messages_since(shown)
        return None


# TASKS-501 G7: handles that are aliases of one agent share one route (the
# routing below sends each group to the same agent). Every other handle is
# its own route: @ai, @payment, @sales_order_bot, @sales_order_follow_up,
# @rnd_bot, @executive. @ai and @iot stay apart (F4), though both reply as
# iot_sensor_bot.
HANDLE_ROUTE = {
    "iot_sensor_bot": "iot",        # @iot = @iot_sensor_bot
    "mfg": "manufacturing",         # @mfg = @manufacturing
    "orchestrator": "workflow",     # @workflow = @orchestrator = @pipeline
    "pipeline": "workflow",
}


def typed_route(plain_text: str) -> str:
    """TASKS-501 F4: the V1 chat route of a message: every agent handle it
    mentions (sorted, joined), e.g. ``v1:ai`` or ``v1:iot``; ``v1:-`` none.
    G7: an alias counts as its agent's handle (``HANDLE_ROUTE``)."""
    handles = sorted({HANDLE_ROUTE.get(h, h) for h in _START_MENTIONS + _BOT_MENTIONS
                      if _mentions(plain_text, h)})
    return "v1:" + ("+".join(handles) or "-")


def addressed_bot_name(plain_text: str):
    """TASKS-493 A7: the Raven Bot a message addressed, by its mentions, in
    the order of the routing below: @ai, the named bots' handles, then @ai
    payment / @payment and the workflow handles, which take over. ``@ai``
    maps to the bot V1 answers it with when no content rule picks another
    (``_answering_bot(None)``: iot_sensor_bot), or, TASKS-530, to the usable
    reply bot AI Agent Settings names (``ai_reply_bot``; read only for @ai).
    None when no mention matches."""
    label = addressed_label(plain_text)
    return _reply_bot_of(label, ai_reply_bot() if label == "ai" else None)


def _reply_bot_of(label, ai_bot):
    """The Raven Bot name of an addressed ``label``; ``ai_bot`` (TASKS-530)
    answers for the ai handle when given."""
    if label is None:
        return None
    if label == "ai":
        return ai_bot or AI_REPLY_BOT
    return _REPLY_BOT.get(label, label)


def addressed_label(plain_text: str):
    """The handle a message addressed (``addressed_bot_name``'s order): "ai"
    for the ai handle, else the routing label of the other handle, or None."""
    label = None
    if _mentions(plain_text, "ai"):
        label = "ai"
    elif _mentions(plain_text, "sales_order_bot"):
        label = "sales_order_bot"
    elif _mentions(plain_text, "sales_order_follow_up"):
        label = "sales_order_follow_up"
    elif _mentions(plain_text, "rnd_bot"):
        label = "rnd_bot"
    elif _mentions(plain_text, "executive"):
        label = "executive"
    elif _mentions(plain_text, "iot") or _mentions(plain_text, "iot_sensor_bot"):
        label = "iot"
    elif _mentions(plain_text, "manufacturing") or _mentions(plain_text, "mfg"):
        label = "manufacturing_bot"
    if _AI_PAYMENT_STRIP.search(plain_text or "") or _starts_with_mention(plain_text, "payment"):
        label = "payment_bot"
    elif any(_mentions(plain_text, h) for h in ("workflow", "orchestrator", "pipeline")):
        label = "workflow_orchestrator"
    return label


def _reply_settings_unreadable(channel_id: str, exc, bot_name: str = None) -> None:
    """TASKS-472 E.4: one Error Log row, then the bilingual reply in the channel.

    TASKS-493 A7: from the bot the message addressed (``bot_name``); today's
    order when it is missing."""
    from raven_ai_agent.api import ai_settings
    from raven_ai_agent.api.pipeline_v2 import _insert_bot_message

    ref = ai_settings.report_settings_failure(exc)
    _insert_bot_message(channel_id, ai_settings.settings_unreadable_reply(ref), bot_name)


def _reply_no_access(channel_id: str, bot_name: str = None) -> None:
    """TASKS-475e ruling 1: the one bilingual "no access" reply, posted the
    way the settings reply is (pipeline_v2._insert_bot_message). TASKS-493
    A7: from the Raven Bot the message addressed (``bot_name``); when that
    bot is missing or not given, the first of today's order (DEFAULT_BOTS)
    answers. No Error Log row: a reply that cannot be posted leaves one
    bench log line (its class only)."""
    from raven_ai_agent.api.pipeline_v2 import _insert_bot_message

    try:
        _insert_bot_message(channel_id, agent_role.CHAT_REFUSAL, bot_name)  # TASKS-493 A7
    except Exception as exc:
        app_logger().warning(
            f"[AI Agent] no-access reply not posted ({type(exc).__name__})"
        )


@frappe.whitelist()
@retry.one_episode  # TASKS-490 review 4
def process_message(message: str, conversation_history: str = None) -> Dict:
    """API endpoint for processing messages"""
    agent_role.require_agent_role()
    from raven_ai_agent.api import ai_settings
    off = ai_settings.api_switched_off()  # TASKS-472 E.2
    if off is not None:
        return off
    user = frappe.session.user
    # TASKS-527: the read-only Branch 0 audit, before the agent (and its provider) is built
    from raven_ai_agent.api.handlers import branch0_audit
    if branch0_audit.target(message) is not None:
        with chat_guard.chat_scope(user, "api", "api"):
            chat_guard.drop(user, "api")  # as chat_guard.entry does for any other message
            return {"success": True, "response": branch0_audit.safe_answer(message)}
    try:
        agent = RaymondLucyAgent(user)
    except ai_settings.AISettingsUnavailable as exc:  # TASKS-472 E.4
        return ai_settings.unreadable_api_response(exc)

    history = json.loads(conversation_history) if conversation_history else []

    # TASKS-501 A4: a command given here is a chat command of the caller:
    # the same rights, grammar and confirmation (route "api"; a bare
    # confirmation replays the caller's pending command of this route).
    with chat_guard.chat_scope(user, "api", "api"):
        # TASKS-501 F3: any other message drops the pending command
        message, _pending, reply = chat_guard.entry(user, "api", "api", message)
        if reply is not None:
            return {"success": True, "response": reply}
        return agent.process_query(message, history)


def handle_raven_message(doc=None, method=None):
    """The role first, then the body (TASKS-475c ruling 3).

    TASKS-511 F1: not web-callable any more. Over the web it loaded any
    Raven Message by name and ran it as that message's owner, so another
    agent-role user could replay the owner's ``!`` command or ``confirm``.
    The Raven Message hook calls ``handle_raven_message_internal``."""
    agent_role.require_agent_role()
    return handle_raven_message_internal(doc, method)


def handle_raven_message_internal(doc=None, method=None):
    """Hook for Raven message integration - handles @ai and @bot_name mentions in any channel
    
    Args:
        doc: Raven Message document or document name (for after_insert hook or direct call)
        method: The method that triggered the hook (e.g., "after_insert")
    """
    reply_bot = None  # TASKS-493 A7: the bot the message addressed
    # TASKS-519 F2: a message inserted while a command runs (a progress line,
    # a reply) re-enters this hook inside that command's scope; only the
    # outermost run ends the replay mark
    outermost = chat_guard.current() is None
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

        # Strip HTML to get plain text (Raven wraps messages in <p> tags); a
        # line break between paragraphs (TASKS-473 second read, finding 2).
        plain_text = _message_plain_text(doc.text)

        # TASKS-501 F3: a confirmation must be the author's NEXT message in
        # this channel: any other message of theirs here (to an agent or not)
        # drops their pending command before anything else runs.
        # TASKS-501 G4: first this message is noted as the author's latest
        # here, so a V2 job of an earlier message stores no plan after it.
        chat_guard.note_message(doc.owner, doc.channel_id, doc.name)
        if not chat_guard.is_bare_confirm(chat_guard.without_mentions(_ai_query(plain_text))):
            chat_guard.drop(doc.owner, doc.channel_id)

        # TASKS-472 E.2: the on/off switch. A message that no agent would take
        # leaves here as before, without reading any settings. A message for
        # an agent goes no further unless AI Agent Settings.enabled is 1:
        # off means no routing, no provider call, nothing posted.
        if not _agent_addressed(plain_text):
            # TASKS-501 G9: a bare confirmation addressed to no agent is not
            # the confirmation of any plan: it drops the author's plan here
            chat_guard.drop(doc.owner, doc.channel_id)
            return
        # TASKS-530: the ai handle's reply bot from AI Agent Settings (None:
        # today's names); every reply to an ai-handle message below uses it.
        # Read only after the Enabled gate (off: no read, no log line).
        _label = addressed_label(plain_text)
        ai_bot = None
        reply_bot = _reply_bot_of(_label, ai_bot)
        # TASKS-472 E.4: on, the settings must load (strictly, before any
        # routing). If the switch or the settings cannot be read: one Error
        # Log row, the bilingual reply, and nothing else.
        from raven_ai_agent.api import ai_settings
        try:
            if not ai_settings.is_enabled():
                return
            if _label == "ai":
                ai_bot = ai_reply_bot()
                reply_bot = _reply_bot_of(_label, ai_bot)
            # TASKS-475e ruling 1: right after the Enabled gate, the message's
            # author (doc.owner) must hold AI Agent User or System Manager.
            # Without it: one bilingual "no access" reply, nothing else.
            if not agent_role.user_may_chat(doc.owner):
                _reply_no_access(doc.channel_id, reply_bot)
                return
            ai_settings.load_settings()
        except ai_settings.AISettingsUnavailable as exc:
            _reply_settings_unreadable(doc.channel_id, exc, reply_bot)
            return

        # TASKS-490 A1: ids and sizes, never the text.
        app_logger().info(
            f"[AI Agent] message {doc.name} channel {doc.channel_id} user {doc.owner}: "
            f"raw {len(doc.text or '')} chars, plain {len(plain_text)} chars"
        )

        query = None
        bot_name = None

        # TASKS-527: the read-only Branch 0 audit (`@ai auditar rama 0 <pedido o
        # plan>`), before every other route: one answer, no provider, no plan.
        if _mentions(plain_text, "ai"):
            from raven_ai_agent.api.handlers import branch0_audit

            if branch0_audit.target(_typed_query(plain_text)) is not None:
                with chat_guard.chat_scope(doc.owner, doc.channel_id, typed_route(plain_text), message=doc.name):
                    _text = branch0_audit.safe_answer(_typed_query(plain_text))
                # the answer is plain text; its markdown form is made at the post
                _post_pre_reply(doc.channel_id, _text, reply_bot, audit_plain=True)
                return

        # ==================== PIPELINE V2 (feature-flagged) ====================
        # When AI Agent Settings.agent_pipeline_v2_enabled is on, @ai messages
        # are acknowledged instantly and processed by RaymondLucyAgentV2 in a
        # background job. Legacy pipeline below remains untouched when off.
        if _mentions(plain_text, "ai"):
            try:
                from raven_ai_agent.api import pipeline_v2
                if pipeline_v2.is_enabled():
                    # TASKS-493 A3: the job reads the text again
                    pipeline_v2.dispatch(
                        message_name=doc.name,
                        channel_id=doc.channel_id,
                        user=doc.owner,
                        bot_name=reply_bot,  # TASKS-493 A7
                    )
                    return
            except Exception as exc:
                app_logger().warning(  # TASKS-493 A1: class only, no traceback
                    "[AI Agent] Pipeline V2 dispatch failed; falling back to legacy: "
                    f"{type(exc).__name__}"
                )
        # ==================== END PIPELINE V2 ====================

        # ==================== PRE-PROCESSOR: Data Quality Scanner ====================
        # Run scanner FIRST for scan/validate commands - pre-flight validation
        # This bypasses routing complexity and ensures data quality checks run before operations
        if _mentions(plain_text, "ai"):
            query = _ai_query(plain_text)
            q_lower = query.lower()
            # TASKS-501 A4: the two pre-processor skills write only inside the
            # author's chat scope (their own routes), so the one shared
            # confirmation holds there too; a bare confirmation replays a
            # command this pre-processor queued, and only that.
            _pre_route = None
            if chat_guard.is_bare_confirm(query):
                for _r in ("pre:coa", "pre:dqs"):
                    # G9: tried in turn; the route's own take below drops a
                    # plan of any other route
                    _pending = chat_guard.take(doc.owner, doc.channel_id, _r, keep_other=True)
                    if _pending:
                        _pre_route = _r
                        query = chat_guard.CONFIRM_PREFIX + _pending["canonical"]
                        q_lower = query.lower()
                        break
            
            # T141: COA validation -> coa_validator skill (before DQS grabs "validate")
            if _pre_route == "pre:coa" or (_pre_route is None and (
                    re.search(r"coa[-\s]?\d{2}[-\s]?\d{3,4}", q_lower) or "validate coa" in q_lower or "validar coa" in q_lower)):
                # TASKS-501 I1: only the skill call is caught. Once the skill
                # answered, its reply is posted by the @ai reply bot and the
                # message ends here, whatever the post does.
                _coa, _router, _raised = None, None, None
                try:
                    from raven_ai_agent.skills.router import SkillRouter
                    _router = SkillRouter()
                    # TASKS-501 H3: the scope names the message (G4 supersede)
                    with chat_guard.chat_scope(doc.owner, doc.channel_id, "pre:coa", message=doc.name):
                        _coa = _router.route(query)
                except Exception as exc:
                    app_logger().warning(f"[AI Agent] pre:coa skill failed: {type(exc).__name__}")
                    _coa, _raised = None, exc
                # TASKS-501 J1: was a skill called (route() answers None for
                # "no skill" and for "the skill raised")?
                _called = _router is not None and (isinstance(_coa, dict) or _raised is not None
                                                   or bool(getattr(_router, "last_called", None)))
                _raised = _raised or getattr(_router, "last_error", None)
                _text = _pre_outcome(_pre_route == "pre:coa", "pre:coa", _called, _coa, _raised)
                if _text is not None:
                    _post_pre_reply(doc.channel_id, _text, reply_bot)
                    return
            scanner_keywords = ["scan", "validate", "pre-flight", "preflight", "repair", "solve"]
            # TASKS-501 A2: the BOM agent's repair command is not a scan
            _bom_repair = re.search(r"\b(?:bom\s+repair|repair\s+wo|reparar\s+(?:wo|orden))\b", q_lower)
            # TASKS-501 A4 (point 11): the migration skill's commands are not
            # scans either, so `scan migration` is answered once, by that skill
            _migration = re.search(r"\bscan\s+migration\b|\bmigrate\b|\bmigrar\b|\bcenso\s+migraci|\bfix\s+folio\b", q_lower)
            # TASKS-502 A7.1 / A7.5: whole words, and not when the AI Skill
            # Registry switch has the scanner off (in either spelling), a
            # replayed confirmation included
            from raven_ai_agent.skills.framework import skill_switched_off, trigger_regex

            _dqs_off = skill_switched_off(
                "data-quality-scanner"
            )
            if not _dqs_off and (_pre_route == "pre:dqs" or (_pre_route is None and any(trigger_regex(kw).search(query) for kw in scanner_keywords)
                                            and not _bom_repair and not _migration)):
                scanner_result, _called, _raised = None, False, None
                try:  # TASKS-501 I1: only the skill call is caught
                    from raven_ai_agent.skills.data_quality_scanner.skill import DataQualityScannerSkill
                    scanner = DataQualityScannerSkill()
                    with chat_guard.chat_scope(doc.owner, doc.channel_id, "pre:dqs", message=doc.name):  # H3
                        _called = True  # TASKS-501 J1
                        scanner_result = scanner.handle(query, {"channel_id": doc.channel_id})
                except Exception as exc:
                    app_logger().warning(f"[AI Agent] pre:dqs skill failed: {type(exc).__name__}")
                    scanner_result, _raised = None, exc
                _text = _pre_outcome(_pre_route == "pre:dqs", "pre:dqs", _called, scanner_result, _raised)
                if _text is not None:
                    _post_pre_reply(doc.channel_id, _text, reply_bot)
                    return
            # TASKS-501 H4: a confirmation taken for a pre-processor plan
            # whose skill did not handle it (switched off since, or it
            # failed) is answered "nothing done" and never reaches the main
            # router.
            # TASKS-501 I1 / J1: only when the route's skill was not called
            # (switched off, or no skill for it)
            if _pre_route is not None:
                _post_pre_reply(doc.channel_id, chat_guard.NOTHING_DONE, reply_bot)
                return
        # ==================== END PRE-PROCESSOR ====================

        # Check for @ai trigger (now on plain text) — route to correct agent by intent
        if _mentions(plain_text, "ai"):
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
            app_logger().info(f"[AI Agent] Query: {len(q_lower)} chars | Scanner keywords: {len(scanner_keywords)}")
            
            if any(kw in q_lower for kw in scanner_keywords):
                app_logger().info(f"[AI Agent] MATCHED scanner keywords, bot_name=None")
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
                app_logger().info(f"[AI Agent] IoT keywords matched, routing to SkillRouter")
            else:
                # Default: route unknown @ai queries to SkillRouter (NOT sales_order_bot)
                bot_name = None

        # Check for @sales_order_bot mention
        elif _mentions(plain_text, "sales_order_bot"):
            query = plain_text.replace("@sales_order_bot", "").strip()
            if not query:
                query = "help"
            bot_name = "sales_order_bot"

        # Check for @sales_order_follow_up bot
        elif _mentions(plain_text, "sales_order_follow_up"):
            query = plain_text.lower().replace("@sales_order_follow_up", "").strip()
            if not query:
                query = "help"
            bot_name = "sales_order_follow_up"

        # Check for @rnd_bot
        elif _mentions(plain_text, "rnd_bot"):
            query = plain_text.lower().replace("@rnd_bot", "").strip()
            if not query:
                query = "help"
            bot_name = "rnd_bot"

        # Check for @executive bot
        elif _mentions(plain_text, "executive"):
            query = plain_text.lower().replace("@executive", "").strip()
            if not query:
                query = "helicopter"
            bot_name = "executive"

        # Check for @iot bot (or @iot_sensor_bot, its own Raven name: finding 3)
        elif _mentions(plain_text, "iot") or _mentions(plain_text, "iot_sensor_bot"):
            query = (
                plain_text.lower().replace("@iot_sensor_bot", "").replace("@iot", "").strip()
            )
            if not query:
                query = "help"
            bot_name = "iot"

        # Check for @manufacturing or @mfg bot
        elif _mentions(plain_text, "manufacturing") or _mentions(plain_text, "mfg"):
            query = plain_text
            for tag in ["@manufacturing", "@Manufacturing", "@mfg", "@MFG"]:
                query = query.replace(tag, "")
            query = query.strip()
            if not query:
                query = "help"
            bot_name = "manufacturing_bot"

        # Check for @payment bot (also handles @ai payment)
        # Add support for @ai payment prefix - strip both prefixes
        if _AI_PAYMENT_STRIP.search(plain_text):
            # Handle @ai payment commands (TASKS-475e ruling 8: anywhere)
            query = _AI_PAYMENT_STRIP.sub("", plain_text).strip()
            if not query:
                query = "help"
            bot_name = "payment_bot"
        elif _starts_with_mention(plain_text, "payment"):
            query = plain_text
            for tag in ["@payment", "@Payment"]:
                query = query.replace(tag, "")
            query = query.strip()
            if not query:
                query = "help"
            bot_name = "payment_bot"

        # Check for @workflow or @orchestrator or @pipeline bot
        elif any(_mentions(plain_text, h) for h in ("workflow", "orchestrator", "pipeline")):
            query = plain_text
            for tag in ["@workflow", "@Workflow", "@orchestrator", "@Orchestrator", "@pipeline", "@Pipeline"]:
                query = query.replace(tag, "")
            query = query.strip()
            if not query:
                query = "help"
            bot_name = "workflow_orchestrator"

        if not query:
            return

        # TASKS-527 SF2: the Branch 0 audit for any agent handle (e.g.
        # @sales_order_bot), answered here as the @ai route does, before the
        # bot dispatch / SkillRouter / process_query (no provider), and posted
        # in its markdown form by the bot that would have answered.
        from raven_ai_agent.api.handlers import branch0_audit

        # 5b: the name as typed (rule 6), not the handle's lowercased query
        _typed = _typed_query(plain_text)
        if branch0_audit.target(_typed) is not None:
            with chat_guard.chat_scope(doc.owner, doc.channel_id, typed_route(plain_text), bot=bot_name,
                                       message=doc.name):
                _text = branch0_audit.safe_answer(_typed)
            _post_pre_reply(doc.channel_id, _text, bot_name, audit_plain=True)
            return

        user = doc.owner
        app_logger().info(
            f"[AI Agent] Routing: {bot_name} | User: {user} | message {doc.name} | "
            f"channel {doc.channel_id} | Query: {len(query)} chars"
        )

        # TASKS-490 A5: one retry episode for this message (one deadline
        # for every provider attempt, the web request's budget here); its
        # progress line comes from the bot that will answer.
        from raven_ai_agent.api import retry

        episode = contextlib.ExitStack()
        episode.enter_context(
            retry.episode(
                progress=retry.ChatProgress(doc.channel_id, lambda: _answering_bot(ai_bot or bot_name))
            )
        )

        # TASKS-501 A4: no global ignore-permissions flag any more (Frappe
        # reads it almost nowhere; each write now asks the author's own right
        # through chat_guard). The command runs in the author's chat scope.
        # A bare confirmation replays the one pending command of this author,
        # channel and route (the addressed bot), as its canonical command
        # with the confirm prefix; with none, it says so and does nothing.
        # TASKS-501 F4: the route is the handle(s) the author typed, not the
        # bot that replies (@ai and @iot both reply as iot_sensor_bot), so
        # "@iot confirm" cannot confirm a plan queued by "@ai …".
        route = typed_route(plain_text)
        # TASKS-501 G4: the scope names the message (a plan is stored only
        # while it is still the author's latest message in this channel).
        scope = chat_guard.chat_scope(user, doc.channel_id, route, bot=bot_name, message=doc.name)
        result = None
        if chat_guard.is_bare_confirm(query):
            pending = chat_guard.take(user, doc.channel_id, route)
            if pending is None:
                result = {"success": True, "response": chat_guard.NOTHING_TO_CONFIRM}
            else:
                bot_name = pending.get("bot")
                query = chat_guard.CONFIRM_PREFIX + pending["canonical"]
                scope = chat_guard.chat_scope(user, doc.channel_id, route, bot=bot_name, message=doc.name)
        try:
            episode.enter_context(scope)

            # Route to specialized agent based on bot_name
            if result is not None:
                pass
            elif bot_name == "sales_order_follow_up":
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
                # TASKS-490 A7: the audit row points at this message
                iot_agent = IoTAgent(user, channel_id=doc.channel_id, message_name=doc.name)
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
                    app_logger().info(
                        f"[AI Agent] TaskValidator result: {type(validator_result).__name__}, "
                        f"{len(validator_result) if isinstance(validator_result, dict) else 0} keys"
                    )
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
                    app_logger().error(f"[AI Agent] TaskValidator error: {type(e).__name__}")
                    result = {"success": False, "response": f"Error: {type(e).__name__}"}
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
                                app_logger().info("[AI Agent] Skill response attributed to iot_sensor_bot")
                    else:
                        agent = RaymondLucyAgent(user)
                        result = agent.process_query(query, channel_id=doc.channel_id)
                except Exception as e:
                    app_logger().error(f"[AI Agent] SkillRouter error: {type(e).__name__}")
                    agent = RaymondLucyAgent(user)
                    result = agent.process_query(query, channel_id=doc.channel_id)
        finally:
            episode.close()

        app_logger().info(f"[AI Agent] Result: success={result.get('success')}")

        # Get bot for proper message sending (TASKS-473 F.5 (3): by its Raven
        # Bot name, and a bot that is missing leaves no message for the poster)
        # TASKS-530: the ai handle answers as its set reply bot, whichever agent answered
        bot = _answering_bot(ai_bot or bot_name)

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
            default_bot = ai_bot or (_REPLY_BOT.get(bot_name, bot_name) if bot_name else "iot_sensor_bot")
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
            app_logger().info(f"[AI Agent] Published realtime event for channel {doc.channel_id}")

        app_logger().info(f"[AI Agent] Reply sent to channel {doc.channel_id}")

    except Exception as e:
        from raven_ai_agent.api import ai_settings
        if isinstance(e, ai_settings.AISettingsUnavailable):
            # An agent's own settings load failed after the check above
            # (TASKS-472 E.4): the same one row and bilingual reply.
            try:
                _reply_settings_unreadable(doc.channel_id, e, reply_bot)
            except Exception:
                pass
            return
        app_logger().error(
            f"[AI Agent] Error: {type(e).__name__} (message {getattr(doc, 'name', '-')}, "
            f"channel {getattr(doc, 'channel_id', '-')})"
        )
        error_rows.log_error(title="Raven AI Agent", message=f"AI Agent Error\n{error_rows.safe_trace(e)}")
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
    finally:
        # TASKS-519 F2: the replay mark never outlives its message
        if outermost:
            chat_guard.end_replay()
