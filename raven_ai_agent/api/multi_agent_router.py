"""
Multi-Agent Router for Sequential Agent Pipelines.

Handles complex commands that require coordinating multiple agents
in sequence, aggregating their responses into a single reply.
"""

import re
import logging
from typing import Optional, List, Dict, Any, Callable

# Import with try/except for frappe dependency (Import guard as per requirements)
try:
    from raven_ai_agent.utils.context_manager import ContextStore, get_context_store
    from raven_ai_agent.utils.agent_bus import (
        AgentBus, AgentEvent, get_bus,
        EVENT_AGENT_START, EVENT_AGENT_COMPLETE, EVENT_AGENT_ERROR
    )
    CONTEXT_MANAGER_AVAILABLE = True
except ImportError:
    CONTEXT_MANAGER_AVAILABLE = False

logger = logging.getLogger(__name__)


# Multi-agent command patterns
MULTI_AGENT_PATTERNS = [
    # "workflow run SO-XXXX" - triggers sales + manufacturing + payment check
    (r'^workflow\s+run\s+SO-', 'workflow_run'),
    (r'^execute\s+workflow\s+SO-', 'workflow_run'),
    
    # "full status SO-XXXX" - sales + delivery + payment combined
    (r'^full\s+status\s+SO-', 'full_status'),
    (r'^complete\s+status\s+SO-', 'full_status'),
    (r'^detailed\s+status\s+SO-', 'full_status'),
    
    # "diagnose and fix SO-XXXX" - diagnose + suggest workflow actions
    (r'^diagnose\s+and\s+fix\s+SO-', 'diagnose_and_fix'),
    (r'^diagnose\s+&\s*fix\s+SO-', 'diagnose_and_fix'),
    
    # "morning briefing" - sales summary + pending WOs + overdue payments
    (r'^morning\s+briefing$', 'morning_briefing'),
    (r'^daily\s+briefing$', 'morning_briefing'),
    (r'^briefing$', 'morning_briefing'),
]


def is_multi_agent_command(command: str) -> bool:
    """
    Check if a command requires multiple agents.
    
    Args:
        command: The user command to check
        
    Returns:
        True if command requires multi-agent handling
    """
    command_lower = command.lower().strip()
    
    for pattern, _ in MULTI_AGENT_PATTERNS:
        if re.search(pattern, command_lower, re.IGNORECASE):
            return True
    
    return False


def _extract_so_from_command(command: str) -> Optional[str]:
    """
    Extract Sales Order name from command.
    
    Args:
        command: The command string
        
    Returns:
        The SO name if found, None otherwise
    """
    match = re.search(r'SO-[\w\-\.\s]+', command, re.IGNORECASE)
    if match:
        return match.group(0).strip()
    return None


def build_agent_pipeline(command: str, pipeline_type: str = None) -> List[Dict[str, str]]:
    """
    Build an ordered list of agent steps for a multi-agent command.
    
    Args:
        command: The multi-agent command
        
    Returns:
        List of step dicts with 'agent' and 'sub_command' keys
    """
    command_lower = command.lower().strip()
    so_name = _extract_so_from_command(command)
    
    # Determine pipeline type (unless caller resolved it, e.g. semantic router)
    if pipeline_type is None:
        for pattern, ptype in MULTI_AGENT_PATTERNS:
            if re.search(pattern, command_lower, re.IGNORECASE):
                pipeline_type = ptype
                break
    
    if pipeline_type is None:
        return []
    
    # Build pipeline based on type
    if pipeline_type == 'workflow_run':
        return [
            {"agent": "sales_order_followup", "sub_command": f"status {so_name}"},
            {"agent": "manufacturing", "sub_command": f"list open WO for SO {so_name}"},
            {"agent": "payment", "sub_command": f"check payment {so_name}"},
        ]
    
    elif pipeline_type == 'full_status':
        return [
            {"agent": "sales_order_followup", "sub_command": f"status {so_name}"},
            {"agent": "sales_order_followup", "sub_command": f"delivery status {so_name}"},
            {"agent": "payment", "sub_command": f"payment status {so_name}"},
        ]
    
    elif pipeline_type == 'diagnose_and_fix':
        return [
            {"agent": "sales_order_followup", "sub_command": f"diagnose {so_name}"},
            {"agent": "data_quality_scanner", "sub_command": f"validate {so_name}"},
            {"agent": "workflow_orchestrator", "sub_command": f"suggest actions for {so_name}"},
        ]
    
    elif pipeline_type == 'morning_briefing':
        return [
            {"agent": "sales_order_followup", "sub_command": "list sales orders summary"},
            {"agent": "manufacturing", "sub_command": "list pending work orders"},
            {"agent": "payment", "sub_command": "list overdue payments"},
        ]
    
    return []


def _execute_single_step(
    step: Dict[str, str],
    context: Dict[str, Any],
    event_bus: Optional[Any] = None,
    correlation_id: Optional[str] = None
) -> Dict[str, Any]:
    """
    Execute a single pipeline step.
    
    Args:
        step: Dict with 'agent' and 'sub_command'
        context: Context from previous steps
        event_bus: Optional event bus for publishing events
        correlation_id: Correlation ID for tracing
        
    Returns:
        Dict with 'success', 'result', and optionally 'error'
    """
    agent_name = step.get('agent', '')
    sub_command = step.get('sub_command', '')
    
    # Publish start event
    if event_bus and CONTEXT_MANAGER_AVAILABLE:
        try:
            event_bus.publish_and_dispatch(AgentEvent(
                event_type=EVENT_AGENT_START,
                source_agent=agent_name,
                payload={'command': sub_command, 'context': context},
                correlation_id=correlation_id,
            ))
        except Exception:
            pass
    
    # Import agent dynamically to avoid frappe dependency at module level
    result = None
    error = None
    
    try:
        # R2: execute via the V2 agent (the old import from api.router was a
        # dead module whose handle_raven_message(doc, method) signature could
        # not accept a plain command string — pipeline steps always failed).
        from raven_ai_agent.api.agent_v2 import RaymondLucyAgentV2

        exec_user = (context or {}).get("user") or "Administrator"
        agent = RaymondLucyAgentV2(user=exec_user)
        v2_result = agent.process_query(sub_command)
        result = v2_result.get("response") if isinstance(v2_result, dict) else str(v2_result)

    except Exception as e:
        error = str(e)
        logger.error(f"Error executing step {agent_name}: {type(e).__name__}")
        
        # Publish error event
        if event_bus and CONTEXT_MANAGER_AVAILABLE:
            try:
                event_bus.publish_and_dispatch(AgentEvent(
                    event_type=EVENT_AGENT_ERROR,
                    source_agent=agent_name,
                    payload={'command': sub_command, 'error': error},
                    correlation_id=correlation_id,
                ))
            except Exception:
                pass
    
    # Publish complete event
    if event_bus and CONTEXT_MANAGER_AVAILABLE:
        try:
            event_bus.publish_and_dispatch(AgentEvent(
                event_type=EVENT_AGENT_COMPLETE,
                source_agent=agent_name,
                payload={'command': sub_command, 'result': result, 'success': result is not None},
                correlation_id=correlation_id,
            ))
        except Exception:
            pass
    
    return {
        'success': result is not None,
        'result': result,
        'error': error,
        'agent': agent_name,
    }


def execute_pipeline(
    pipeline: List[Dict[str, str]],
    user: str,
    context: Optional[Any] = None
) -> str:
    """
    Execute a pipeline of agent steps in order.
    
    Args:
        pipeline: List of step dicts from build_agent_pipeline
        user: The user executing the pipeline
        context: Session context from ContextStore
        
    Returns:
        Aggregated response from all steps
    """
    if not pipeline:
        return "No pipeline steps to execute."
    
    # Get event bus
    event_bus = None
    correlation_id = None
    
    if CONTEXT_MANAGER_AVAILABLE:
        try:
            event_bus = get_bus()
            # Generate correlation ID for this pipeline
            import uuid
            correlation_id = str(uuid.uuid4())
        except Exception:
            pass
    
    # Initialize accumulated context
    accumulated_context = {
        'user': user,
        'previous_results': [],
    }
    
    results = []
    
    for i, step in enumerate(pipeline):
        logger.info(  # TASKS-490 A1: the agent, not the sub-command text
            f"Executing pipeline step {i+1}/{len(pipeline)}: "
            f"{step.get('agent') if isinstance(step, dict) else type(step).__name__}"
        )
        
        # Execute step
        step_result = _execute_single_step(
            step=step,
            context=accumulated_context,
            event_bus=event_bus,
            correlation_id=correlation_id,
        )
        
        results.append(step_result)
        
        # Add to accumulated context (non-fatal - continue on error)
        if step_result.get('result'):
            accumulated_context['previous_results'].append({
                'agent': step_result['agent'],
                'result': step_result['result'],
            })
    
    # Update context store if available
    if CONTEXT_MANAGER_AVAILABLE and context:
        try:
            store = get_context_store()
            ctx = store.get_or_create(user)
            ctx.update(
                intent='pipeline',
                agent='multi_agent_router',
                command='multi_agent_pipeline',
            )
        except Exception:
            pass
    
    # Format aggregated response
    return _format_pipeline_response(results, pipeline)


def _format_pipeline_response(
    results: List[Dict[str, Any]],
    pipeline: List[Dict[str, str]]
) -> str:
    """
    Format pipeline results into a single response.
    
    Args:
        results: List of step results
        pipeline: Original pipeline steps
        
    Returns:
        Formatted response string
    """
    if not results:
        return "No results to display."

    successful = sum(1 for r in results if r.get('success'))
    total = len(results)
    badge = "✅" if successful == total else ("⚠️" if successful else "❌")

    AGENT_LABELS = {
        "sales_order_followup": "📦 Sales Order",
        "manufacturing": "🏭 Manufacturing",
        "payment": "💳 Payments",
    }

    lines = [f"📋 **Pipeline Report** — {badge} {successful}/{total} steps", ""]

    for i, (step, result) in enumerate(zip(pipeline, results), 1):
        agent = step.get('agent', 'unknown')
        label = AGENT_LABELS.get(agent, f"🔹 {agent.replace('_', ' ').title()}")

        if result.get('success'):
            body = _distill_step_text(result.get('result', ''))
            lines.append(f"**{i}. {label}**")
            lines.append("")
            lines.append(body if body else "_Done._")
        else:
            lines.append(f"**{i}. {label}** — ❌ failed")
            error = result.get('error')
            if error:
                lines.append("")
                lines.append(f"> {error}")
        lines.append("")

    return "\n".join(lines).rstrip()


_TAG_RE = re.compile(r"\[(?:CONFIDENCE|AUTONOMY|SKILL|PATTERN)[^\]]*\]\s*")


def _distill_step_text(text: str) -> str:
    """Strip internal routing tags and surplus blank lines from a step
    result so pipeline reports read like a human wrote them."""
    if not text:
        return ""
    text = _TAG_RE.sub("", str(text))
    # collapse 3+ newlines, trim edges
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text


def handle_multi_agent_command(command: str, user: str) -> Optional[str]:
    """
    Entry point for handling multi-agent commands.
    
    Args:
        command: The user command
        user: The user identifier
        
    Returns:
        Result string if handled, None if not a multi-agent command
    """
    # Check if this is a multi-agent command
    if not is_multi_agent_command(command):
        return None
    
    # Build the pipeline
    pipeline = build_agent_pipeline(command)
    
    if not pipeline:
        logger.warning(f"Could not build pipeline for a command of {len(command or '')} chars")
        return None
    
    # Get context if available
    context = None
    if CONTEXT_MANAGER_AVAILABLE:
        try:
            store = get_context_store()
            context = store.get_or_create(user)
        except Exception:
            pass
    
    # Execute pipeline
    result = execute_pipeline(pipeline, user, context)
    
    return result


# ---------------------------------------------------------------------------
# Agentic-Design-Patterns: semantic Coordinator fallback (Chapter 7)
# ---------------------------------------------------------------------------
def coordinator_specs():
    """AgentSpec catalog for the Coordinator pattern.

    Mirrors the regex-driven pipelines above so the Coordinator can route
    natural-language phrasings the regex layer doesn't catch.
    """
    try:
        from raven_ai_agent.patterns import AgentSpec
    except ImportError:
        return []

    return [
        AgentSpec(
            name="workflow_run",
            description=(
                "Run the complete 8-step manufacturing-to-payment cycle for "
                "a Sales Order (WO -> SE -> SO -> Sales WO -> SE -> DN -> SI -> PE)."
            ),
            examples=[
                "kick off the full workflow for SO-00752",
                "execute the full cycle on SO-00800",
            ],
        ),
        AgentSpec(
            name="full_status",
            description=(
                "Return a combined sales + delivery + payment status report "
                "for a Sales Order."
            ),
            examples=[
                "give me the complete status of SO-00752",
                "where do we stand on SO-00800 across sales, delivery, and payments",
            ],
        ),
        AgentSpec(
            name="diagnose_and_fix",
            description=(
                "Diagnose pipeline gaps for a Sales Order or Quotation and "
                "suggest the next workflow actions."
            ),
            examples=[
                "what's wrong with SO-00752 and how do I fix it",
                "diagnose pipeline issues on SAL-QTN-0901 and propose fixes",
            ],
        ),
        AgentSpec(
            name="morning_briefing",
            description=(
                "Produce the daily Lucy-protocol briefing digest. Use ONLY "
                "when the user asks for their briefing/digest/day summary. "
                "Do NOT use for requests to list specific documents such as "
                "invoices, payments, orders, or work orders — those belong "
                "to the general agent."
            ),
            examples=["give me my morning briefing", "what's on my plate today"],
        ),
    ]


_DOC_ANCHORED_KEYS = {"workflow_run", "full_status", "diagnose_and_fix"}
_SO_ID_RE = re.compile(r"\b(?:SO|SAL-ORD|SAL-QTN)[-\s]?\d", re.IGNORECASE)
_BRIEFING_RE = re.compile(
    r"\b(briefing|brief|digest|resumen|agenda|plate|d[ií]a)\b", re.IGNORECASE
)


def semantic_guard(key: str, command: str) -> bool:
    """Sanity-check a Coordinator decision before executing a pipeline.

    - Doc-anchored pipelines are meaningless without an SO/QTN id.
    - morning_briefing must only fire on briefing-ish phrasing, never on
      "show my pending invoices"-style listing requests (observed misroute:
      25-31s pipeline for a 6s LLM answer)."""
    if key in _DOC_ANCHORED_KEYS:
        return bool(_SO_ID_RE.search(command or ""))
    if key == "morning_briefing":
        return bool(_BRIEFING_RE.search(command or ""))
    return True


def semantic_route(command: str, provider) -> Optional[str]:
    """Use the Coordinator pattern to map a free-form user request to one of
    the multi-agent pipeline keys.  Returns the matched key or None.

    Used as a SECOND-CHANCE router: only invoke this when the regex layer
    in `is_multi_agent_command()` returns False.
    """
    try:
        from raven_ai_agent.patterns import Coordinator
    except ImportError:
        return None

    specs = coordinator_specs()
    if not specs:
        return None

    decision = Coordinator(provider, agents=specs).decide(command)
    if (decision.agent in {s.name for s in specs}
            and decision.confidence >= 0.75
            and semantic_guard(decision.agent, command)):
        logger.info(
            "Coordinator pattern matched %s (confidence=%.2f) for a command of %d chars",
            decision.agent, decision.confidence, len(command or ""),
        )
        return decision.agent
    return None
