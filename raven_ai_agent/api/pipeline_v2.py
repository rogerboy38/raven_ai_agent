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

import contextlib
import time
import uuid

import frappe

from raven_ai_agent.api.app_log import app_logger  # TASKS-490 A1

ACK_TEXT = "🤔 Working on it…"

# TASKS-490 A5: the job's own limit; its retry budget is
# api/retry.py JOB_BUDGET (this minus a 60 s margin).
JOB_TIMEOUT = 300

DEFAULT_BOTS = ("sales_order_bot", "iot_sensor_bot")


def _get_reply_bot_doc(bot_name: str = None):
    """The Raven Bot to send through: ``bot_name`` (TASKS-493 A7: the bot the
    message addressed) when it exists, else the first existing of
    DEFAULT_BOTS (today's order, the fallback).

    TASKS-473 F.5 (3): a bot that is missing makes Frappe's get_doc throw,
    which also queues a red "Raven Bot <name> not found" message for the
    poster; that entry is taken out again.
    """
    from raven_ai_agent.api import ai_settings

    named = (bot_name,) if isinstance(bot_name, str) and bot_name else ()
    for bot in named + tuple(b for b in DEFAULT_BOTS if b not in named):
        shown = ai_settings.messages_shown()
        try:
            return frappe.get_doc("Raven Bot", bot)
        except Exception:
            ai_settings.forget_messages_since(shown)
            continue
    return None


def _insert_bot_message(channel_id: str, text: str, bot: str = None):
    """Send via Raven Bot.send_message (markdown -> HTML, attribution,
    realtime). Falls back to a raw Raven Message insert if no bot exists.

    TASKS-493 A7: ``bot`` is the Raven Bot the message addressed; when it is
    missing (or not given), today's order (DEFAULT_BOTS) answers."""
    bot = _get_reply_bot_doc(bot)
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


def dispatch(
    message_name: str,
    channel_id: str,
    query: str = None,
    user: str = None,
    bot_name: str = None,
) -> None:
    """Called from handle_raven_message. Ack + enqueue. Must stay fast.

    TASKS-493 A3: the job's arguments carry the Raven Message's name, never
    its text (RQ shows a job's arguments in its own log lines and in the
    failed-job registry); the worker reads the text again. ``query`` is
    accepted for old callers and not enqueued.

    TASKS-493 A7: ``bot_name`` is the Raven Bot the message addressed; the
    acknowledgement, the progress line and the answer come from it."""
    request_id = uuid.uuid4().hex[:12]
    ack_name = None
    try:
        if frappe.db.get_single_value("AI Agent Settings", "pipeline_ack_enabled"):
            ack = _insert_bot_message(channel_id, ACK_TEXT, bot_name)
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
        user=user,
        ack_name=ack_name,
        bot_name=bot_name,
    )


def _query_of(message_name: str) -> str:
    """TASKS-493 A3: the command text of that Raven Message, read in the
    worker as the chat hook reads it (plain text, the @ai mention taken
    out). Raises when the message cannot be read."""
    from raven_ai_agent.api.agent import _ai_query, _message_plain_text

    text = frappe.db.get_value("Raven Message", message_name, "text")
    if not isinstance(text, str) or not text:
        raise LookupError("message text unavailable")
    return _ai_query(_message_plain_text(text))


def audit_text(query_len, exc=None, ref=None, where=None, trace_lines=None) -> str:
    """TASKS-493 A3: the ``error_text`` of a V2 audit row, as the @iot row
    keeps it: the length of the question, the exception class, the ref. No
    question, no exception text.

    TASKS-502 A7.1 / A7.4: then the episode's trace (``route_trace.lines``):
    each skill offered that declined, each failed provider attempt with its
    cause word, the provider that answered and the number of calls."""
    lines = [f"length: {query_len if isinstance(query_len, int) else '-'}"]
    if exc is not None:
        lines.append(f"exception: {type(exc).__name__}")
    if where:
        lines.append(f"field: {where}")
    lines.append(f"ref: {ref}")
    lines += list(trace_lines or [])
    return "\n".join(lines)


def process_command(
    request_id: str,
    message_name: str,
    channel_id: str,
    query: str = None,
    user: str = None,
    ack_name: str = None,
    bot_name: str = None,
) -> None:
    """Background job: run V2 agent, reply, audit. Never raises.

    TASKS-493 A7: the progress line and the reply come from ``bot_name``
    (the bot the message addressed); a job queued before the deploy has none
    and answers as before (DEFAULT_BOTS).

    TASKS-493 A3: a job queued by this code has no ``query``: the text is
    read again from the Raven Message. A job queued before the deploy still
    carries ``query`` and runs with it."""
    from raven_ai_agent.api import ai_settings, dispatcher, route_trace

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
    query_len = len(query) if isinstance(query, str) else None
    # TASKS-502 A7.1 / A7.4: the trace of this message, for its audit row
    trace_scope = contextlib.ExitStack()
    trace = trace_scope.enter_context(route_trace.trace())

    try:
        if settings_failure is not None:
            raise settings_failure
        from raven_ai_agent.api import retry

        if query is None:
            query = _query_of(message_name)
            query_len = len(query)

        # TASKS-490 A5: one retry episode for this message, with the job's
        # budget; the progress line comes from the bot that will answer.
        from raven_ai_agent.api import chat_guard

        # TASKS-501 A4: the command runs in its author's chat scope (route
        # "v2:<bot>"); a bare confirmation replays only this author's pending
        # command of this channel and route, else says there is none.
        # TASKS-501 G4: the scope names the message, so a plan is stored
        # only while it is still the author's latest message here.
        route = f"v2:{bot_name or '-'}"
        with retry.episode(
            budget=retry.JOB_BUDGET,
            progress=retry.ChatProgress(channel_id, lambda: _get_reply_bot_doc(bot_name)),
        ), chat_guard.chat_scope(user, channel_id, route, bot=bot_name, message=message_name):
            routed = query
            pending = None
            if chat_guard.is_bare_confirm(_without_mentions(query)):
                pending = chat_guard.take(user, channel_id, route)
                routed = (chat_guard.CONFIRM_PREFIX + pending["canonical"]) if pending else None
            else:
                # TASKS-501 F3: the confirmation must be the next message
                chat_guard.drop(user, channel_id)
            if routed is None:
                result = {"success": True, "response": chat_guard.NOTHING_TO_CONFIRM}
            else:
                result = dispatcher.route(routed, user)
        response = result.get("response") or "I could not produce an answer."
        status = "Routed" if result.get("success") else "Failed"
        skill = result.get("skill_used")
        intent = result.get("stage") or (
            (result.get("context_used") or {}).get("pattern") or ("skill" if skill else "llm")
        )
    except ai_settings.AISettingsUnavailable as exc:
        # TASKS-472 E.4: one Error Log row and the bilingual reply; no route.
        error_text = audit_text(query_len, exc, request_id, where=exc.where)
        response = ai_settings.settings_unreadable_reply(ai_settings.report_settings_failure(exc))
    except Exception as exc:
        error_text = audit_text(query_len, exc, request_id)  # TASKS-493 A3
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

    trace_lines = route_trace.lines(trace)
    trace_scope.close()
    latency_ms = int((time.monotonic() - started) * 1000)

    try:
        _insert_bot_message(channel_id, response, bot_name)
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
            # TASKS-493 A3: no question text (raw_input stays empty); length,
            # class and ref, as the @iot row
            "latency_ms": latency_ms,
            # TASKS-502 A7.1 / A7.4: then the trace's lines (no text)
            "error_text": (error_text or audit_text(query_len, None, request_id))
            + "".join("\n" + line for line in trace_lines),
            "reference_doctype": "Raven Message",
            "reference_name": message_name,
        }
    )

    frappe.db.commit()


def _without_mentions(text) -> str:
    """The text without its @mentions (a V2 job reads the message again,
    mention included)."""
    import re

    return re.sub(r"(?<![\w.@])@[\w-]+", " ", text or "").strip()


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
