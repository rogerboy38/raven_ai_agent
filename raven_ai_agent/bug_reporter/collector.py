"""
Bug Reporter — synchronous capture entry point.

Public surface: ``capture(...)``.  Always cheap.  Logs to ``error_rows.log_error``
synchronously (the request is already in trouble, this is on the failure
path).  Then enqueues an async worker job for the rest (HD Ticket / GitHub).

Never raises — this code runs from inside ``except`` blocks.
"""
from __future__ import annotations

import os
import sys
import uuid
from typing import Any, Dict, Optional

import frappe
from raven_ai_agent.api import error_rows

from .fingerprint import fingerprint


# ---- enable / config ----------------------------------------------------- #
def is_enabled() -> bool:
    """True when the bug reporter should run for this request."""
    flag = os.environ.get("RAVEN_BUG_REPORTER", "").strip().lower()
    if flag in {"0", "false", "no", "off"}:
        return False
    if flag in {"1", "true", "yes", "on"}:
        return True
    # Per-site fallback (default ON when AI Agent Settings flag is set)
    try:
        return bool(
            frappe.db.get_single_value("AI Agent Settings", "bug_reporter_enabled")
        )
    except Exception:  # noqa: BLE001
        return False


def _environment_label() -> str:
    """Short label used to tag bugs by environment (A2 strategy).

    Resolution: env var > site_config > heuristic.
    """
    label = os.environ.get("RAVEN_ENV") or ""
    if not label:
        try:
            label = (frappe.conf or {}).get("bug_reporter_environment") or ""
        except Exception:  # noqa: BLE001
            label = ""
    if not label:
        # Heuristic: if /.dockerenv present, assume container; otherwise direct bench.
        try:
            if os.path.exists("/.dockerenv"):
                label = "test"  # most Docker setups in this fleet are test/prod
            else:
                label = "server-sandbox"
        except Exception:  # noqa: BLE001
            label = "unknown"
    return str(label).strip().lower() or "unknown"


def _detect_app_from_module(module: Optional[str], path: Optional[str]) -> str:
    """Pick the app name from a Python module path or file path."""
    if module:
        for app in (
            "raven_ai_agent", "amb_w_spc", "amb_w_tds", "amb_print",
            "raven", "erpnext", "frappe",
        ):
            if module.startswith(app + ".") or module == app:
                return app
    if path:
        for app in (
            "raven_ai_agent", "amb_w_spc", "amb_w_tds", "amb_print",
            "raven", "erpnext", "frappe",
        ):
            if f"/apps/{app}/" in path:
                return app
    return "raven_ai_agent"


def _exception_class_and_module(exc: BaseException):
    """The exception's CLASS name and the module of its last frame.

    TASKS-475 G.2: nothing else is taken from the exception. Its message can
    hold a provider's answer body or the user's text, and a formatted
    traceback repeats that message (and its source lines), so neither is
    read here; the module only picks the app label.
    """
    last = getattr(exc, "__traceback__", None)
    while last and last.tb_next:
        last = last.tb_next
    module = ""
    if last is not None:
        try:
            module = str(last.tb_frame.f_globals.get("__name__", "") or "")
        except Exception:  # noqa: BLE001
            module = ""
    return exc.__class__.__name__, module


def _label(value, default: str = "-") -> str:
    """A short one-line label (bot, intent, provider, model, status, ref)."""
    if value in (None, ""):
        return default
    text = str(value).splitlines()[0] if str(value).splitlines() else default
    return text.strip()[:80] or default


def _new_ref() -> str:
    return uuid.uuid4().hex[:12]


# Error summaries used for dedup only: fixed words, never a message.
_SUMMARIES = {
    "guardrail_block": "guardrails high violation",
    "reflection_rejected": "reflection rejected after max iterations",
    "result_failure": "result failure",
    "provider_chain_exhausted": "all llm providers failed",
    "provider_error": "provider error",
}


# ---- public API ---------------------------------------------------------- #
def capture(
    *,
    severity: str = "Medium",
    bot: Optional[str] = None,
    intent: Optional[str] = None,
    user: Optional[str] = None,
    query: Optional[str] = None,
    exception: Optional[BaseException] = None,
    failure_class: str = "exception",
    result_text: Optional[str] = None,
    expected: Optional[str] = None,
    supervisor_meta: Optional[Dict] = None,
    extra: Optional[Dict] = None,
    ref: Optional[str] = None,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    status: Optional[str] = None,
) -> Optional[str]:
    """Record a bug.  Returns the fingerprint, or None when the reporter
    is disabled / fails.  Never raises.

    TASKS-475 G.2: the reporter carries the ref, the provider, the model,
    the status and the exception CLASS only, plus its own labels
    (fingerprint, environment, app, severity, bot, intent, failure class).
    ``user``, ``query``, ``result_text``, ``expected``, ``supervisor_meta``
    and ``extra`` are still accepted so no caller breaks, and are never
    read: the user's query, the prompt and any provider answer text never
    reach the Error Log row, the queued payload, the Raven Agent Bug row,
    the help-desk ticket or the GitHub issue. The Error Log row carries
    ``ref`` (a new one when the caller has none), so it shares the ref of
    the caller's own row and of the answer the user saw.
    """
    if not is_enabled():
        return None

    try:
        env = _environment_label()
        exc_class, module = ("", "")
        if exception is not None:
            exc_class, module = _exception_class_and_module(exception)

        app = _detect_app_from_module(module, None)
        failure_class = _label(failure_class, "exception")
        meta = {
            "ref": _label(ref, "") or _new_ref(),
            "provider": _label(provider),
            "model": _label(model),
            "status": _label(status),
            "exception": exc_class or "-",
        }
        bot_label = _label(bot, "?")
        intent_label = _label(intent, "?")
        severity = _label(severity, "Medium")

        fp = fingerprint(
            bot=bot,
            intent=intent,
            exception_type=exc_class or None,
            exception_module=module or None,
            error_summary=exc_class or _SUMMARIES.get(failure_class, failure_class),
            failure_class=failure_class,
        )

        # ALWAYS log to the standard Frappe Error Log first: one row, no text.
        title = (
            f"[Raven Bug:{severity}:{fp}:{env}] {bot_label}/{intent_label} "
            f"— {exc_class or failure_class}"
        )
        try:
            error_rows.log_error(
                title=title[:140],
                message=_format_error_log_body(
                    fp=fp, env=env, app=app, severity=severity,
                    bot=bot_label, intent=intent_label,
                    failure_class=failure_class, meta=meta,
                ),
                reference_doctype="Raven Agent Bug",
                reference_name=fp,
            )
        except Exception as log_exc:  # noqa: BLE001
            # Last-resort: stderr, the class only.  Never crash the agent.
            print(
                f"[bug_reporter] error_rows.log_error failed: {type(log_exc).__name__}",
                file=sys.stderr,
            )

        # Enqueue async workers (HD Ticket + GitHub + Raven Agent Bug doctype).
        # enqueue_after_commit so we don't fire jobs for transactions that get
        # rolled back.  job_name dedups identical retries within the same tick.
        try:
            payload = _build_payload(
                fp=fp, env=env, app=app, severity=severity,
                bot=bot_label, intent=intent_label,
                failure_class=failure_class, meta=meta,
            )
            frappe.enqueue(
                "raven_ai_agent.bug_reporter.tasks.publish_bug",
                queue="short",
                job_name=f"bug_reporter:{fp}",
                enqueue_after_commit=True,
                payload=payload,
            )
        except Exception as enqueue_exc:  # noqa: BLE001
            print(
                f"[bug_reporter] enqueue failed: {type(enqueue_exc).__name__}",
                file=sys.stderr,
            )

        return fp
    except Exception as outer_exc:  # noqa: BLE001
        # The reporter itself must never break the agent.
        print(
            f"[bug_reporter] capture failed: {type(outer_exc).__name__}",
            file=sys.stderr,
        )
        return None


# ---- payload helpers ----------------------------------------------------- #
def _redact_pii_for_github() -> bool:
    """Default: keep PII because rogerboy38bis is private.  Override per site."""
    try:
        v = frappe.db.get_single_value("AI Agent Settings", "bug_reporter_redact_pii_on_github")
        return bool(v) if v is not None else False
    except Exception:  # noqa: BLE001
        return False


# The only keys of the payload the worker, the help-desk ticket and the
# GitHub issue may read (TASKS-475 G.2).
PAYLOAD_KEYS = (
    "fp", "env", "app", "severity", "bot", "intent", "failure_class",
    "ref", "provider", "model", "status", "exception",
)


def _build_payload(**kw) -> Dict[str, Any]:
    """The dict the async worker receives: labels and the five fields only."""
    meta = kw["meta"]
    return {
        "fp": kw["fp"],
        "env": kw["env"],
        "app": kw["app"],
        "severity": kw["severity"],
        "bot": kw["bot"],
        "intent": kw["intent"],
        "failure_class": kw["failure_class"],
        "ref": meta["ref"],
        "provider": meta["provider"],
        "model": meta["model"],
        "status": meta["status"],
        "exception": {"type": meta["exception"]},
    }


def _format_error_log_body(**kw) -> str:
    meta = kw["meta"]
    return "\n".join(
        [
            f"ref: {meta['ref']}",
            f"provider: {meta['provider']}",
            f"model: {meta['model']}",
            f"status: {meta['status']}",
            f"exception: {meta['exception']}",
            f"Bug fingerprint: {kw['fp']}",
            f"Environment:     {kw['env']}",
            f"App:             {kw['app']}",
            f"Severity:        {kw['severity']}",
            f"Bot/Intent:      {kw['bot']} / {kw['intent']}",
            f"Failure class:   {kw['failure_class']}",
        ]
    )
