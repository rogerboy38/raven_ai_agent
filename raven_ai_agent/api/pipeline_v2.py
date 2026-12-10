"""
Pipeline V2 — async dispatch of @ai chat commands to RaymondLucyAgentV2.

Phase R1 of the "raven smarter" remake (see RAVEN_SMARTER_REVIEW.md):
- Instant acknowledgement message, then processing in a background job
  (frappe.enqueue) instead of blocking Raven Message.after_insert.
- One dispatcher: skills-first (COA / Data Quality Scanner behavior is
  preserved because SkillRouter runs inside RaymondLucyAgentV2.process_query),
  then patterns IntelligenceLayer, then provider LLM with fallback chain.
- Every command writes an AI Routing Audit Log row.

Enabled per-site via AI Agent Settings.agent_pipeline_v2_enabled.
"""

import time
import uuid

import frappe

from raven_ai_agent.api.app_log import app_logger  # TASKS-490 A1

ACK_TEXT = "🤔 Working on it…"

# TASKS-490 A5: the job's own limit; its retry budget is
# api/retry.py JOB_BUDGET (this minus a 60 s margin).
JOB_TIMEOUT = 300

DEFAULT_BOTS = ("sales_order_bot", "iot_sensor_bot")


def _get_reply_bot_doc():
    """First existing Raven Bot we can send through (legacy parity).

    TASKS-473 F.5 (3): a bot that is missing makes Frappe's get_doc throw,
    which also queues a red "Raven Bot <name> not found" message for the
    poster; that entry is taken out again.
    """
    from raven_ai_agent.api import ai_settings

    for bot in DEFAULT_BOTS:
        shown = ai_settings.messages_shown()
        try:
            return frappe.get_doc("Raven Bot", bot)
        except Exception:
            ai_settings.forget_messages_since(shown)
            continue
    return None


def _insert_bot_message(channel_id: str, text: str):
    """Send via Raven Bot.send_message (markdown -> HTML, attribution,
    realtime). Falls back to a raw Raven Message insert if no bot exists."""
    bot = _get_reply_bot_doc()
    if bot is not None:
        try:
            message_name = bot.send_message(
                channel_id=channel_id, text=text, markdown=True
            )
            if not message_name:
                raise ValueError("bot.send_message returned no message name")
            return frappe.get_doc("Raven Message", message_name)
        except Exception as exc:
            app_logger().warning(  # TASKS-493 A1: class only, no traceback
                "[Pipeline V2] bot.send_message failed; falling back to raw insert: "
                f"{type(exc).__name__}"
            )
    doc = frappe.get_doc(
        {
            "doctype": "Raven Message",
            "channel_id": channel_id,
            "text": text,
            "message_type": "Text",
            "is_bot_message": 1,
            **({"bot": bot.name} if bot is not None else {}),
        }
    )
    doc.insert(ignore_permissions=True)
    try:
        from raven_ai_agent.api.channel_utils import publish_message_created_event

        publish_message_created_event(doc, channel_id)
    except Exception:
        pass
    return doc


def is_enabled(settings=None) -> bool:
    """Cheap flag check usable inside the after_insert hook."""
    try:
        value = frappe.db.get_single_value(
            "AI Agent Settings", "agent_pipeline_v2_enabled"
        )
        return bool(int(value or 0))
    except Exception:
        return False


def dispatch(message_name: str, channel_id: str, query: str, user: str) -> None:
    """Called from handle_raven_message. Ack + enqueue. Must stay fast."""
    request_id = uuid.uuid4().hex[:12]
    ack_name = None
    try:
        if frappe.db.get_single_value("AI Agent Settings", "pipeline_ack_enabled"):
            ack = _insert_bot_message(channel_id, ACK_TEXT)
            ack_name = ack.name
    except Exception as exc:
        app_logger().warning(f"[Pipeline V2] ack insert failed: {type(exc).__name__}")  # TASKS-493 A1: class only, no traceback

    frappe.enqueue(
        "raven_ai_agent.api.pipeline_v2.process_command",
        queue="short",
        timeout=JOB_TIMEOUT,
        request_id=request_id,
        message_name=message_name,
        channel_id=channel_id,
        query=query,
        user=user,
        ack_name=ack_name,
    )


def process_command(
    request_id: str,
    message_name: str,
    channel_id: str,
    query: str,
    user: str,
    ack_name: str = None,
) -> None:
    """Background job: run V2 agent, reply, audit. Never raises."""
    from raven_ai_agent.api import ai_settings, dispatcher

    # TASKS-472 E.2: the switch is read again when the job runs. A job
    # enqueued before the agent was switched off routes nothing, calls no
    # provider and posts nothing; only its own acknowledgement is taken back.
    settings_failure = None
    try:
        enabled = ai_settings.is_enabled()
    except ai_settings.AISettingsUnavailable as exc:
        enabled, settings_failure = True, exc  # E.4: reported and answered below
    if not enabled:
        if ack_name:
            try:
                frappe.delete_doc("Raven Message", ack_name, ignore_permissions=True, force=True)
                frappe.db.commit()
            except Exception:
                pass
        return

    started = time.monotonic()
    status, intent, skill, error_text, response = "Failed", None, None, None, None

    try:
        if settings_failure is not None:
            raise settings_failure
        from raven_ai_agent.api import retry

        # TASKS-490 A5: one retry episode for this message, with the job's
        # budget; the progress line comes from the bot that will answer.
        with retry.episode(
            budget=retry.JOB_BUDGET,
            progress=retry.ChatProgress(channel_id, _get_reply_bot_doc),
        ):
            result = dispatcher.route(query, user)
        response = result.get("response") or "I could not produce an answer."
        status = "Routed" if result.get("success") else "Failed"
        skill = result.get("skill_used")
        intent = result.get("stage") or (
            (result.get("context_used") or {}).get("pattern") or ("skill" if skill else "llm")
        )
    except ai_settings.AISettingsUnavailable as exc:
        # TASKS-472 E.4: one Error Log row and the bilingual reply; no route.
        error_text = f"{type(exc).__name__}: {exc.where}: {exc.cause_class}"
        response = ai_settings.settings_unreadable_reply(ai_settings.report_settings_failure(exc))
    except Exception as exc:
        error_text = f"{type(exc).__name__}: {exc}"
        app_logger().error(f"[Pipeline V2] {request_id} failed: {type(exc).__name__}")  # TASKS-493 A1: class only, no traceback
        response = (
            "⚠️ Something went wrong while processing your request. "
            f"It has been logged (ref `{request_id}`)."
        )
        try:
            from raven_ai_agent.bug_reporter.collector import capture

            # TASKS-475 G.2: the ref the user is shown and the exception class
            # only; no query.
            capture(exception=exc, intent="pipeline_v2", failure_class="exception", ref=request_id)
        except Exception:
            pass

    latency_ms = int((time.monotonic() - started) * 1000)

    try:
        _insert_bot_message(channel_id, response)
    except Exception as exc:
        app_logger().error(f"[Pipeline V2] {request_id} reply insert failed: {type(exc).__name__}")  # TASKS-493 A1: class only, no traceback

    if ack_name:
        try:
            frappe.delete_doc("Raven Message", ack_name, ignore_permissions=True, force=True)
        except Exception:
            pass

    write_audit_row(
        {
            "request_id": request_id,
            "source_channel": channel_id,
            "routing_status": status,
            "resolved_intent": intent,
            "selected_skill": skill,
            "raw_input": query[:2000],
            "latency_ms": latency_ms,
            "error_text": error_text,
            "reference_doctype": "Raven Message",
            "reference_name": message_name,
        }
    )

    frappe.db.commit()


def write_audit_row(fields: dict) -> bool:
    """Insert one AI Routing Audit Log row; never raises (TASKS-490 A7: the
    one writer, shared by V2 and @iot). False when the insert failed."""
    try:
        frappe.get_doc({"doctype": "AI Routing Audit Log", **fields}).insert(
            ignore_permissions=True
        )
        return True
    except Exception as exc:
        app_logger().warning(
            f"[AI Agent] {fields.get('request_id')} audit insert failed: {type(exc).__name__}"
        )
        return False
