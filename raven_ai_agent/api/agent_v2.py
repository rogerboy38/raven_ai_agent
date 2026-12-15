"""
Agent V2 - Multi-Provider Support with Dynamic Skills
Drop-in replacement for the original agent.py with provider abstraction
and auto-learning skill system.
"""

from raven_ai_agent.api import reply_labels  # TASKS-502 A7.3
from raven_ai_agent.api import chat_guard  # TASKS-501 F1
import frappe
from raven_ai_agent.api import agent_role
from raven_ai_agent.api.app_log import app_logger  # TASKS-475e ruling 6
import json
from typing import Optional, Dict, List

# Import the provider system
from raven_ai_agent.providers import get_provider, LLMProvider
from raven_ai_agent.utils.cost_monitor import CostMonitor

# Import the skill system
from raven_ai_agent.skills import get_router, list_available_skills
from raven_ai_agent.skills.framework import TRIGGER_SCORE  # TASKS-502 A7.1
from raven_ai_agent.api import retry  # TASKS-490 review 4

# Import the Agentic Design Patterns intelligence layer (opt-in)
try:
    from raven_ai_agent.patterns import IntelligenceLayer
    PATTERNS_AVAILABLE = True
except ImportError:
    PATTERNS_AVAILABLE = False


class RaymondLucyAgentV2:
    """
    Enhanced AI Agent with Multi-Provider Support
    
    Supports: OpenAI, DeepSeek, Claude, MiniMax, Ollama
    
    Usage:
        agent = RaymondLucyAgentV2(user="user@example.com")
        result = agent.process_query("Show my pending invoices")
    """
    
    def __init__(self, user: str, provider_override: str = None):
        """
        Initialize the agent
        
        Args:
            user: Frappe user email
            provider_override: Force specific provider (ignores settings)
        """
        self.user = user
        # TASKS-472 E.4: strict; raises AISettingsUnavailable, never {}.
        self.settings = self._get_settings()

        # Get provider (override or from settings). An override may only name
        # default_provider or fallback_provider as set (TASKS-472 E.4).
        from raven_ai_agent.api import ai_settings
        in_use = ai_settings.providers_in_use(self.settings)
        provider_name = in_use[0] if in_use else ""
        if provider_override:
            if provider_override.strip().lower() in in_use:
                provider_name = provider_override.strip().lower()
            else:
                app_logger().warning(
                    "[AI Agent V2] provider override ignored: not the default or fallback provider")
        
        self.cost_monitor = CostMonitor()
        self.provider = None
        self._provider_error = None
        # TASKS-473 F.5 (5): one ref for this request, shared by every row a
        # provider failure writes (any stage, default and fallback), and the
        # statuses of the failed calls: after the first failure no later
        # stage asks a provider again, and the user is shown this ref.
        self.error_ref = ai_settings.new_ref()
        self.provider_failures = []
        # TASKS-473 (second read, finding 1): the calls (semantic stage,
        # intelligence pre-step) on which the default AND the fallback both
        # failed. Only then does the request stop with error_ref.
        self.provider_exhausted = []
        # (provider, exception) for each provider that could not be built; the
        # "not configured" rows are written when an answer needs a provider
        # (_provider_unavailable_response), as V1's call_llm does.
        self._provider_build_failures = []
        from raven_ai_agent.api.llm_call import FallbackProvider
        try:
            # Logged (TASKS-472 E.5): calls made on it by the patterns layer
            # and the dispatcher's semantic stage write their rows too. A
            # failing call is asked again of the fallback provider, within
            # the same stage and with the same ref (finding 1).
            others = [n for n in in_use if n != provider_name.lower()]
            self.provider = FallbackProvider(
                get_provider(provider_name.lower(), self.settings),
                provider_name.lower(),
                self.error_ref,
                self.provider_failures,
                exhausted=self.provider_exhausted,
                fallback_name=others[0] if others else None,
                settings=self.settings,
                factory=get_provider,
            )
            app_logger().info(f"[AI Agent V2] Using provider: {provider_name}")
        except Exception as e:
            self._provider_build_failures.append((provider_name.lower(), e))
            # Fallback to configured fallback provider
            fallback = self.settings.get("fallback_provider")
            if fallback and fallback != provider_name:
                try:
                    app_logger().warning(
                        "[AI Agent V2] Primary provider failed, using fallback: "
                        f"{self.settings.get('fallback_provider')}"
                    )
                    # Already the fallback: a failing call is final.
                    self.provider = FallbackProvider(
                        get_provider(fallback.lower(), self.settings),
                        fallback.lower(),
                        self.error_ref,
                        self.provider_failures,
                        exhausted=self.provider_exhausted,
                    )
                except Exception as e2:
                    self._provider_build_failures.append((fallback.lower(), e2))
                    # TASKS-493 A1: classes only, no exception text
                    self._provider_error = (
                        f"primary: {type(e).__name__} | fallback: {type(e2).__name__}"
                    )
            else:
                self._provider_error = type(e).__name__
        if self._provider_error:
            # Lazy failure: skills, help and other non-LLM paths must still work.
            app_logger().warning(
                "[AI Agent V2] No LLM provider available (deferred): "
                f"{len(self._provider_build_failures)} provider(s) not built"
            )
        
        self.autonomy_level = 1  # Default COPILOT
        
        # Initialize skill router
        self.skill_router = get_router(agent=self)

        # Initialize Agentic-Design-Patterns intelligence layer (opt-in).
        # Enabled when AI Agent Settings has `intelligence_layer_enabled`
        # truthy (TASKS-473 F.3: the setting only). The layer is
        # provider-agnostic and only activated for queries flagged as complex.
        self.intelligence = None
        if PATTERNS_AVAILABLE and self.provider is not None and self._intelligence_enabled():
            try:
                self.intelligence = IntelligenceLayer(
                    provider=self.provider,
                    retriever=self._memory_retriever,
                    secondary_providers=self._collect_secondary_providers(),
                )
                app_logger().info("[AI Agent V2] IntelligenceLayer activated")
            except Exception as exc:
                app_logger().warning(
                    f"[AI Agent V2] IntelligenceLayer init failed: {type(exc).__name__}"
                )
                self.intelligence = None

    def _intelligence_enabled(self) -> bool:
        # TASKS-473 F.3: AI Agent Settings.intelligence_layer_enabled only;
        # no environment variable switches on extra provider calls.
        return bool(self.settings.get("intelligence_layer_enabled"))

    def _memory_retriever(self, query: str, k: int = 5):
        """Bridge RAGRetriever → existing MemoryMixin.search_memories."""
        try:
            from raven_ai_agent.api.agent import RaymondLucyAgent
            v1 = RaymondLucyAgent(self.user)
            hits = v1.search_memories(query, limit=k, ref=getattr(self, "error_ref", None)) or []
            normalised = []
            for h in hits:
                if not isinstance(h, dict):
                    continue
                normalised.append({
                    "content": h.get("content", ""),
                    "source": h.get("source") or h.get("name") or "AI Memory",
                    "score": h.get("importance_score") or h.get("similarity") or 0.0,
                })
            return normalised
        except Exception as exc:
            app_logger().debug(f"[AI Agent V2] memory retriever error: {type(exc).__name__}")
            return []

    def _collect_secondary_providers(self) -> Dict:
        """The fallback provider for fallback chains -- only providers as set
        in AI Agent Settings, never every provider a key happens to exist for
        (TASKS-472 E.4)."""
        from raven_ai_agent.api import ai_settings
        from raven_ai_agent.api.llm_call import LoggedProvider
        secondaries: Dict = {}
        for name in ai_settings.providers_in_use(self.settings):
            if self.provider is not None and name == self.provider.name:
                continue
            try:
                inner = get_provider(name, self.settings)
            except Exception:
                continue
            # Logged with this request's ref (TASKS-473 F.5 (5)).
            secondaries[name] = LoggedProvider(
                inner, name,
                getattr(self, "error_ref", None),
                getattr(self, "provider_failures", None),
            )
        return secondaries
    
    def _provider_name(self) -> str:
        return self.provider.name if self.provider is not None else "unavailable"

    def _provider_unavailable_response(self) -> Dict:
        """No provider could be built: the same row and reply as V1's call_llm.

        TASKS-472 (second read, finding 6): one provider-error row per
        provider in use that could not be built (status "not configured",
        the exception class only, one ref shared by the rows), and the fixed
        bilingual sentence with that ref. The exception text is never shown.
        """
        from raven_ai_agent.api import ai_settings
        from raven_ai_agent.api.llm_call import (
            NOT_CONFIGURED,
            ProviderCallFailed,
            log_provider_error,
            provider_failed_reply,
            requested_model,
        )

        ref = self.error_ref  # TASKS-473 F.5 (5)
        failures = self._provider_build_failures or [
            ("unavailable", RuntimeError("no provider"))
        ]
        statuses = [
            log_provider_error(
                # TASKS-473 F.6: the model this provider would have asked for
                name, requested_model(self.settings, name), exc, ref, status=NOT_CONFIGURED
            )
            for name, exc in failures
        ]
        return {
            "success": False,
            "response": provider_failed_reply(ProviderCallFailed(ref, statuses)),
            "autonomy_level": 1,
            "context_used": {"provider_error": True},
            "provider": "unavailable",
        }

    def provider_failure_response(self) -> Dict:
        """A provider call of an earlier stage failed: stop, show its ref.

        TASKS-473 F.5 (5). Its row (or rows) already carry ``error_ref``; the
        user gets the same bilingual sentence as for a failed answer, with
        that ref, and no further provider call is made for this request.
        """
        from raven_ai_agent.api import llm_call

        # TASKS-490 review 7: the default provider's attempts in the call
        # that failed, not the episode's (earlier stages that answered)
        n = getattr(getattr(self, "provider", None), "default_attempts", 0)
        exc = llm_call.ProviderCallFailed(
            self.error_ref,
            self.provider_failures,
            n if isinstance(n, int) and not isinstance(n, bool) else 0,
        )
        return {
            "success": False,
            "error": type(exc).__name__,
            "response": llm_call.provider_failed_reply(exc),
            "autonomy_level": 1,
            "context_used": {"provider_error": True},
            "provider": self._provider_name(),
            "error_ref": self.error_ref,
        }

    def _get_settings(self) -> Dict:
        """AI Agent Settings with the provider configs, strictly (TASKS-472 E.4).

        The site-config MiniMax keys and the `{}` on failure are gone: a
        settings failure raises AISettingsUnavailable for the caller to report.
        """
        from raven_ai_agent.api import ai_settings
        return ai_settings.load_settings()

    def process_query(self, query: str, conversation_history: List[Dict] = None) -> Dict:
        """
        Main processing function - compatible with V1 API
        
        Args:
            query: User's question/command
            conversation_history: Previous messages
            
        Returns:
            {
                "success": bool,
                "response": str,
                "autonomy_level": int,
                "context_used": dict,
                "provider": str  # NEW: which provider was used
            }
        """
        # Import original agent components
        from raven_ai_agent.api.agent import RaymondLucyAgent, SYSTEM_PROMPT, CAPABILITIES_LIST
        
        query_lower = query.lower()

        # TASKS-527: the read-only Branch 0 audit, before the skills and the model
        from raven_ai_agent.api.handlers import branch0_audit
        if branch0_audit.target(query) is not None:
            return {"success": True, "response": branch0_audit.safe_answer(query), "autonomy_level": 1,
                    "context_used": {"workflow": True}, "provider": "none"}
        
        # Handle help command
        if any(h in query_lower for h in ["help", "capabilities", "what can you do"]):
            skills_help = self.skill_router.get_skills_help()
            return {
                "success": True,
                "response": f"{CAPABILITIES_LIST}\n\n{skills_help}",  # TASKS-502 A7.3: no label
                "autonomy_level": 1,
                "context_used": {"help": True},
                "provider": self._provider_name()
            }
        
        # TRY SKILLS FIRST - Route to specialized skills
        # TASKS-502 A7.1: the bar is the trigger score; a skill reaches it
        # only under the word rule (whole words; a sentence naming a
        # document needs a pattern or two trigger words)
        skill_result = self.skill_router.route(
            query, context={"user": self.user}, min_confidence=TRIGGER_SCORE
        )
        if skill_result and skill_result.get("handled"):
            skill_name = skill_result.get("skill") or "skill"
            return {
                "success": True,
                "response": f"[SKILL: {skill_name}]\n\n{skill_result.get('response', '')}",  # TASKS-502 A7.3
                "autonomy_level": 1,
                "context_used": {"skill": skill_name},
                "provider": "skill",
                "skill_used": skill_name
            }
        
        # Create temporary V1 agent for context/workflow methods
        v1_agent = RaymondLucyAgent(self.user)
        
        # Try workflow command first (deterministic — no LLM needed)
        workflow_result = v1_agent.execute_workflow_command(query)
        if workflow_result:
            return self._format_workflow_result(workflow_result)

        # Everything past this point requires a working LLM provider.
        if self.provider is None:
            return self._provider_unavailable_response()
        
        # Build context using V1 methods
        morning_briefing = v1_agent.get_morning_briefing()
        erpnext_context = v1_agent.get_erpnext_context(query)
        relevant_memories = v1_agent.search_memories(query, ref=getattr(self, "error_ref", None))
        memories_text = "\n".join([f"- {m['content']}" for m in relevant_memories])
        
        # ── Agentic-Design-Patterns: complexity-aware path ─────────────
        complexity_label = "simple"
        plan_preview = None
        rag_block = ""
        if self.intelligence is not None:
            try:
                complexity = self.intelligence.classify_complexity(query)
                complexity_label = complexity.label

                # RAG: ground the answer in vector-stored memories when the
                # query is retrieval-flavoured.
                if complexity_label == "rag":
                    rag_result = self.intelligence.answer_with_rag(
                        query, extra_context=erpnext_context, top_k=5
                    )
                    if rag_result and rag_result.used_context:
                        return {
                            "success": True,
                            "response": (
                                f"[PATTERN: RAG]\n\n"  # TASKS-502 A7.3: no computed confidence
                                f"{rag_result.answer}"
                            ),
                            "autonomy_level": 1,
                            "context_used": {
                                "pattern": "rag",
                                "sources": [r.source for r in rag_result.retrieved],
                            },
                            "provider": self._provider_name(),
                        }

                # Planning: surface a step-by-step plan for multi-step goals.
                if complexity_label == "planning":
                    plan = self.intelligence.plan(
                        goal=query,
                        context=erpnext_context[:1500] if erpnext_context else None,
                    )
                    if not plan.is_empty():
                        plan_preview = plan.as_markdown()
            except Exception as exc:
                app_logger().debug(
                    f"[AI Agent V2] IntelligenceLayer pre-step skipped: {type(exc).__name__}"
                )
        if getattr(self, "provider_exhausted", None):
            # TASKS-473 F.5 (5): a provider call above failed on the default
            # and on the fallback (second read, finding 1), each writing its
            # row with error_ref; stop here instead of asking again.
            return self.provider_failure_response()

        # Build messages
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "system", "content": f"## Context\n{morning_briefing}\n\n## ERPNext Data\n{erpnext_context}\n\n## Relevant Memories\n{memories_text}"}
        ]
        if plan_preview:
            messages.append({
                "role": "system",
                "content": (
                    "## Suggested Plan (from Planner pattern)\n"
                    "Use this as a backbone for your reply; refine if needed.\n\n"
                    + plan_preview
                ),
            })
        
        if conversation_history:
            messages.extend(conversation_history[-10:])
        
        suggested_autonomy = v1_agent.determine_autonomy(query)
        autonomy_warning = ""
        if suggested_autonomy >= 2:
            autonomy_warning = f"\n\n⚠️ This suggests LEVEL {suggested_autonomy} autonomy. Confirm before executing changes."
        
        messages.append({"role": "user", "content": query + autonomy_warning})
        
        # Call LLM: default_provider, then fallback_provider, nothing else.
        # Each provider error writes one Error Log row carrying the ref the
        # user is shown (TASKS-472 E.5).
        from raven_ai_agent.api import ai_settings, llm_call
        use_reasoning = bool(self.settings.get("deepseek_use_reasoning")) and suggested_autonomy >= 2

        def _invoke(provider, name, model, msgs, max_tokens, temperature):
            if name == "deepseek" and use_reasoning:
                # Use reasoning mode for complex operations
                result = provider.chat_with_reasoning(messages=msgs, max_tokens=max_tokens)
                return f"**Reasoning:**\n{result['reasoning']}\n\n**Answer:**\n{result['answer']}"
            return provider.chat(messages=msgs, model=model, max_tokens=max_tokens, temperature=temperature)

        try:
            answer, used = llm_call.call_llm(
                self.settings,
                messages,
                max_tokens=self.settings.get("max_tokens", 2000),
                temperature=0.3,
                invoke=_invoke,
                factory=get_provider,
                ref=self.error_ref,  # TASKS-473 F.5 (5)
            )
        except llm_call.ProviderCallFailed as e:
            # Sanitize: never leak raw provider errors (API keys echoes,
            # HTTP bodies) into chat. The Error Log rows carry e.ref.
            ref = e.ref
            # TASKS-475e ruling 6: the named logger, no request form
            app_logger().error(f"[AI Agent V2] provider failure ref={ref}")
            try:
                from raven_ai_agent.bug_reporter.collector import capture

                # TASKS-475 G.2: ref, provider, model, status and the
                # exception class only; no query, prompt or answer text.
                names = ai_settings.providers_in_use(self.settings)
                capture(
                    exception=e,
                    intent="agent_v2_llm",
                    failure_class="provider_error",
                    ref=ref,
                    provider=",".join(names),
                    model=",".join(
                        str(llm_call.requested_model(self.settings, n) or "-")
                        for n in names
                    ),
                    status=",".join(e.statuses),
                )
            except Exception:
                pass
            return {
                "success": False,
                "error": type(e).__name__,
                "response": llm_call.provider_failed_reply(e),
                "provider": self._provider_name(),
                "error_ref": ref,
            }

        if used != ai_settings.providers_in_use(self.settings)[0]:
            answer = answer + f"\n\n*[Used fallback: {used}]*"

        # Reflection: when autonomy is HIGH and intelligence is on,
        # critic-revise the draft once before returning.
        reflection_used = False
        if (
            self.intelligence is not None
            and suggested_autonomy >= 2
            and complexity_label != "simple"
        ):
            try:
                refined = self.intelligence.refine(
                    query=query,
                    draft=answer,
                    criteria=[
                        "Every ERPNext document ID mentioned must come from the supplied context.",
                        "No fabricated totals, dates, or status values.",
                        "If a destructive action is implied, surface required confirmations.",
                    ],
                    max_iterations=1,
                )
                if refined and refined.final_answer:
                    answer = refined.final_answer
                    reflection_used = bool(refined.accepted)
            except Exception as exc:
                app_logger().debug(
                    f"[AI Agent V2] Reflection skipped: {type(exc).__name__}"
                )

        return {
            "success": True,
            "response": reply_labels.strip_self_labels(answer),  # TASKS-502 A7.3
            "autonomy_level": suggested_autonomy,
            "context_used": {
                "memories": len(relevant_memories),
                "erpnext_data": bool(erpnext_context),
                "complexity": complexity_label,
                "plan_preview": bool(plan_preview),
                "reflection_accepted": reflection_used,
            },
            "provider": used,
        }

    def _format_workflow_result(self, result: Dict) -> Dict:
        """Format workflow result to match V1 API"""
        # TASKS-502 A7.3: labels from the result (reply_labels), not constants
        from raven_ai_agent.api import reply_labels

        head, level = reply_labels.prefix(result), reply_labels.autonomy(result)
        if result.get("requires_confirmation"):
            return {
                "success": True,
                "response": f"{head}{result['preview']}",
                "autonomy_level": level,
                "context_used": {"workflow": True},
                "provider": self._provider_name()
            }
        elif result.get("success"):
            return {
                "success": True,
                "response": f"{head}{result.get('message', 'Done.')}",
                "autonomy_level": level,
                "context_used": {"workflow": True},
                "provider": self._provider_name()
            }
        else:
            return {
                "success": False,
                "response": f"{head}❌ {result.get('error')}",
                "autonomy_level": level,
                "context_used": {"workflow": True},
                "provider": self._provider_name()
            }


# API Endpoints

# TASKS-501 F1: the chat channel of the two whitelisted V2 entries; G3: each
# entry has its own route, so a plan made through one is confirmed only
# through that one (both share the channel, so any other message of the
# caller on either entry drops the plan).
API_V2 = "api-v2"
API_V2_PROCESS = "api-v2:process"
API_V2_SKILL = "api-v2:skill"

@frappe.whitelist()
@retry.one_episode  # TASKS-490 review 4
def process_message_v2(message: str, conversation_history: str = None, provider: str = None) -> Dict:
    """
    API endpoint for V2 agent
    
    Args:
        message: User query
        conversation_history: JSON string of previous messages
        provider: Override provider (optional)
    """
    agent_role.require_agent_role()
    from raven_ai_agent.api import ai_settings
    off = ai_settings.api_switched_off()  # TASKS-472 E.2
    if off is not None:
        return off
    user = frappe.session.user
    try:
        agent = RaymondLucyAgentV2(user, provider_override=provider)
    except ai_settings.AISettingsUnavailable as exc:  # TASKS-472 E.4
        return ai_settings.unreadable_api_response(exc)
    
    history = json.loads(conversation_history) if conversation_history else []

    # TASKS-501 F1: a command given here is a chat command of the caller, as
    # on V1 ``process_message``: the same rights, grammar and confirmation
    # (channel "api-v2", route "api-v2:process" (G3); a bare confirmation
    # replays the caller's pending command of this route, and only that).
    with chat_guard.chat_scope(user, API_V2, API_V2_PROCESS):
        message, _pending, reply = chat_guard.entry(user, API_V2, API_V2_PROCESS, message)
        if reply is not None:
            return {"success": True, "response": reply}
        return agent.process_query(message, history)


@frappe.whitelist()
def get_available_providers() -> Dict:
    """List available and configured providers.

    TASKS-475 second read F4: the switch first. Off (or unreadable, E.4),
    it answers like every whitelisted API and reads no settings and no secret.
    On, a stored secret that will not decrypt answers that provider as not
    configured and ``unreadable``: no 500, Frappe's message is taken out of
    the message log, and the first such failure writes the one E.4 row
    (through ``error_rows``) whose ref comes back as ``error_ref``. Booleans
    only: no secret leaves.
    """
    agent_role.require_agent_role()
    from raven_ai_agent.api import ai_settings

    off = ai_settings.api_switched_off()
    if off is not None:
        return off
    try:
        settings = frappe.get_single(ai_settings.SETTINGS_DOCTYPE)
    except Exception as exc:
        return ai_settings.unreadable_api_response(
            ai_settings.AISettingsUnavailable(ai_settings.SETTINGS_DOCTYPE, exc)
        )

    error_ref = None

    def provider(name, fieldname, models):
        nonlocal error_ref
        out = {"name": name, "configured": False, "models": models}
        try:
            out["configured"] = bool(ai_settings._read_secret(settings, fieldname))
        except ai_settings.AISettingsUnavailable as exc:
            out["unreadable"] = True
            if error_ref is None:
                error_ref = ai_settings.report_settings_failure(exc)
        return out

    providers = {
        "openai": provider("OpenAI", "openai_api_key", ["gpt-4o", "gpt-4o-mini", "gpt-4-turbo"]),
        "deepseek": provider("DeepSeek", "deepseek_api_key", ["deepseek-chat", "deepseek-reasoner"]),
        "claude": provider("Claude", "claude_api_key", ["claude-3-5-sonnet", "claude-3-opus"]),
        "minimax": provider("MiniMax", "minimax_api_key", ["MiniMax-M3", "MiniMax-M3.1-Flash"]),
    }

    out = {
        "default": getattr(settings, "default_provider", "OpenAI"),
        "providers": providers,
    }
    if error_ref is not None:
        out["error_ref"] = error_ref
    return out



@frappe.whitelist()
def get_available_skills() -> Dict:
    """List available skills with their triggers"""
    agent_role.require_agent_role()
    skills = list_available_skills()
    return {
        "skills": skills,
        "count": len(skills)
    }


@frappe.whitelist()
@retry.one_episode  # TASKS-490 review 4
def route_to_skill(query: str) -> Dict:
    """
    Directly route a query to skills (bypasses LLM).
    
    Useful for testing skill routing.
    """
    agent_role.require_agent_role()
    from raven_ai_agent.api import ai_settings
    off = ai_settings.api_switched_off()  # TASKS-472 E.2
    if off is not None:
        return off
    user = frappe.session.user
    try:
        agent = RaymondLucyAgentV2(user)
    except ai_settings.AISettingsUnavailable as exc:  # TASKS-472 E.4
        return ai_settings.unreadable_api_response(exc)

    # TASKS-501 F1: the caller's chat scope, as process_message_v2.
    with chat_guard.chat_scope(user, API_V2, API_V2_SKILL):
        query, _pending, reply = chat_guard.entry(user, API_V2, API_V2_SKILL, query)
        if reply is not None:
            return {"success": True, "response": reply}
        result = agent.skill_router.route(query, context={"user": user})
    
    if result and result.get("handled"):
        return {
            "success": True,
            "skill": result["skill"],
            "response": result["response"],
            "confidence": result.get("confidence", 0)
        }
    
    return {
        "success": False,
        "message": "No skill matched this query"
    }
