"""AI Agent Settings, read in one place (TASKS-472).

E.2  ``AI Agent Settings.enabled`` is the on/off switch of every agent path:
     ``@ai``, ``@iot`` and the named bots in ``handle_raven_message``, the
     Pipeline V2 job, and the whitelisted APIs that run an agent. When it is
     off they return before any routing or provider call: nothing is posted
     and nothing is sent outside.

E.4  No silent fallback. ``load_settings()`` is the only place the agent's
     provider settings come from: AI Agent Settings, read strictly. If it
     cannot load (a read that raises, a provider name that is unset or
     unknown, or a stored secret of a provider in use that fails to decrypt)
     it raises ``AISettingsUnavailable``; the caller writes one Error Log row
     (``report_settings_failure``) and answers in English and Spanish
     (``settings_unreadable_reply``). No key is ever taken from site config or
     the environment, and no provider is used but ``default_provider`` and
     ``fallback_provider`` as set.

The switch is a plain single-value read. It cannot fail open: a value that is
not clearly 0 or 1, or a read that raises, is ``AISettingsUnavailable``, never
"on".
"""

import uuid

import frappe
from raven_ai_agent.api.app_log import app_logger  # TASKS-490 A1
from raven_ai_agent.api import error_rows

SETTINGS_DOCTYPE = "AI Agent Settings"

# Shown only by the whitelisted APIs, which return a value to their caller
# instead of posting a message. The chat paths post nothing when off.
AGENT_DISABLED_REPLY = (
    "The AI agent is switched off in AI Agent Settings. / "
    "El agente de IA está apagado en AI Agent Settings."
)

_ON = (1, "1", True)
_OFF = (0, "0", None, "", False)


class AISettingsUnavailable(Exception):
    """AI Agent Settings, or a value the agent needs from it, could not be read.

    Carries the field that failed and the exception CLASS only: the original
    message of a decryption failure names the field and the key path, and a
    provider-side message can echo a key, so neither is kept here.
    """

    def __init__(self, where: str, cause=None):
        self.where = where
        if isinstance(cause, BaseException):
            self.cause_class = type(cause).__name__
        else:
            self.cause_class = str(cause or "unreadable")
        super().__init__(
            f"AI Agent Settings could not be read ({where}: {self.cause_class})"
        )


def _read_check(fieldname: str) -> bool:
    """A Check field of AI Agent Settings, read strictly: True only for 1.

    None (never saved) is 0. A read that raises, or a value that is not a
    check value, is ``AISettingsUnavailable``, never "on".
    """
    try:
        value = frappe.db.get_single_value(SETTINGS_DOCTYPE, fieldname)
    except Exception as exc:
        raise AISettingsUnavailable(fieldname, exc) from None
    if value in _ON:
        return True
    if value in _OFF:
        return False
    raise AISettingsUnavailable(
        fieldname, f"unexpected value of type {type(value).__name__}"
    )


def is_enabled() -> bool:
    """True only when ``AI Agent Settings.enabled`` is 1.

    A site that never saved the field reads None, which is off. Raises
    ``AISettingsUnavailable`` when the read fails or the value is not a check
    value: the caller must stop, never route.
    """
    return _read_check("enabled")


# TASKS-530: the default reply bot for the ai handle (a Link to Raven Bot)
AI_REPLY_BOT_FIELD = "ai_reply_bot"


def ai_reply_bot_setting():
    """TASKS-530: the Raven Bot named in AI Agent Settings' "Default Reply Bot
    (ai handle)", or None: empty, never saved, not a name, or a read that
    fails. None means today's reply bots answer, so a failed read here never
    stops an answer (whether the agent runs is ``is_enabled``'s business)."""
    try:
        value = frappe.db.get_single_value(SETTINGS_DOCTYPE, AI_REPLY_BOT_FIELD)
    except Exception:
        return None
    return value if isinstance(value, str) and value.strip() else None


def job_may_run() -> bool:
    """TASKS-473 F.2: the first thing a scheduled job of the agent asks.

    True only when ``enabled`` is 1. Off: False, and the job does nothing.
    A switch that cannot be read is never on: one Error Log row (E.4), False.
    """
    try:
        return is_enabled()
    except AISettingsUnavailable as exc:
        report_settings_failure(exc)
        return False


# TASKS-475e ruling 7: while the settings cannot be read, each document hook
# kind writes at most one Error Log row per hour per site, not one per save.
HOOK_ROW_TTL = 3600  # seconds
HOOK_ROW_KEY = "raven_ai_agent:settings_unreadable_row:{kind}"


def _first_hook_row_this_hour(kind: str) -> bool:
    """True when this hook kind has written no settings row in the last hour
    (and marks it now). One atomic Redis SET NX EX on the site's own key
    (``frappe.cache.make_key``). A cache that fails answers True: the row is
    written (fail visible)."""
    try:
        cache = frappe.cache
        key = cache.make_key(HOOK_ROW_KEY.format(kind=kind))
        return cache.set(key, 1, ex=HOOK_ROW_TTL, nx=True) is not None
    except Exception:
        return True


# TASKS-490 A3: the CRM hooks' own switch (default 0, like
# ``daily_summary_enabled``).
CRM_HOOKS_FIELD = "crm_hooks_enabled"


def hook_may_run(kind: str) -> bool:
    """``job_may_run`` for the Lead, Opportunity and Communication hooks.

    True only when ``enabled`` is 1 AND ``crm_hooks_enabled`` is 1 (TASKS-490
    A3; ``enabled`` is read first, and off leaves the second unread). Off:
    False, no row. A switch that cannot be read: False, and the one Error Log
    row (E.4) only when this ``kind`` has written none in the last hour
    (TASKS-475e ruling 7). The save goes on.
    """
    try:
        return is_enabled() and _read_check(CRM_HOOKS_FIELD)
    except AISettingsUnavailable as exc:
        if _first_hook_row_this_hour(kind):
            report_settings_failure(exc)
        return False


def crm_job_may_run() -> bool:
    """TASKS-490 A3: a job queued by a CRM hook asks again when it runs.

    True only when ``enabled`` and ``crm_hooks_enabled`` are both 1, so a job
    queued before either switch went off does nothing. A value that cannot
    be read is never on: one Error Log row (E.4), False.
    """
    try:
        return is_enabled() and _read_check(CRM_HOOKS_FIELD)
    except AISettingsUnavailable as exc:
        report_settings_failure(exc)
        return False


# TASKS-501 A3 (VM3 major 3; the owner's ruling 3 on REPLY-493): every CRM
# entry (the 18 whitelisted tools, the CRM chat skill and the other readers
# of Lead, Opportunity, Contact and Communication) answers this one sentence
# and writes no row unless ``enabled`` and ``crm_hooks_enabled`` are both 1.
CRM_AGENT_OFF_REPLY = "CRM agent is off. / El agente CRM está apagado."
CRM_AGENT_OFF = "CRM_AGENT_OFF"


def crm_enabled() -> bool:
    """True only when ``enabled`` and ``crm_hooks_enabled`` are both 1
    (``enabled`` first; off leaves the second unread). Raises
    ``AISettingsUnavailable`` when a value cannot be read: never "on"."""
    return is_enabled() and _read_check(CRM_HOOKS_FIELD)


def crm_switched_off():
    """None when the CRM agent may run; else what a CRM tool returns.

    Off: ``{"ok": False, "error": CRM_AGENT_OFF_REPLY, "code":
    "CRM_AGENT_OFF"}``, nothing written. A switch that cannot be read: E.4,
    one Error Log row and the bilingual settings sentence with its ref."""
    try:
        if crm_enabled():
            return None
    except AISettingsUnavailable as exc:
        ref = report_settings_failure(exc)
        return {
            "ok": False,
            "error": settings_unreadable_reply(ref),
            "code": "AI_SETTINGS_UNREADABLE",
            "error_ref": ref,
        }
    return {"ok": False, "error": CRM_AGENT_OFF_REPLY, "code": CRM_AGENT_OFF}


def crm_off_sentence():
    """None when the CRM agent may run; else the sentence a chat path
    answers (the off sentence, or the settings sentence with its ref)."""
    off = crm_switched_off()
    return None if off is None else off["error"]


def daily_summary_may_run() -> bool:
    """TASKS-473b (a): the daily summary job runs only when ``enabled`` is 1
    AND ``daily_summary_enabled`` is 1.

    ``enabled`` is read first: off, and ``daily_summary_enabled`` is not read.
    The old field ``generate_daily_summaries`` is hidden and gates nothing.
    A value that cannot be read is never on: one Error Log row (E.4), False.
    """
    try:
        return is_enabled() and _read_check("daily_summary_enabled")
    except AISettingsUnavailable as exc:
        report_settings_failure(exc)
        return False


def api_switched_off():
    """None when the agent may run; otherwise the value a whitelisted API returns.

    The whitelisted APIs return to their caller instead of posting, so the
    caller is told the agent is off. No routing, no provider call. A switch
    that cannot be read is E.4: one Error Log row and the bilingual answer.
    """
    try:
        if is_enabled():
            return None
    except AISettingsUnavailable as exc:
        return unreadable_api_response(exc)
    return {
        "success": False,
        "response": AGENT_DISABLED_REPLY,
        "error": "AI_AGENT_DISABLED",
    }


# ---------------------------------------------------------------- E.4 ----
PROVIDERS = ("openai", "deepseek", "claude", "minimax", "ollama")

# The secrets each provider needs. Only the providers in use (default and
# fallback) have theirs read, so a stale ciphertext of an unused provider can
# neither stop the agent nor hide the fields beside it.
# TASKS-475b ruling 2: only fields AI Agent Settings has. MiniMax uses its
# DocType key alone; Ollama takes no key, so nothing is read for it.
SECRET_FIELDS = {
    "openai": ("openai_api_key",),
    "deepseek": ("deepseek_api_key",),
    "claude": ("claude_api_key",),
    "minimax": ("minimax_api_key",),
    "ollama": (),
}

# Plain fields handed to the providers and agents as they are. Fields the
# DocType does not have on a site read None.
PLAIN_FIELDS = (
    "model",
    "deepseek_model",
    "deepseek_use_reasoning",
    "claude_model",
    "minimax_group_id",
    "minimax_model",
    "ollama_base_url",
    "ollama_model",
    "intelligence_layer_enabled",
    "provider_retries",  # TASKS-490 A5 (api/retry.py reads it from here)
)

SETTINGS_ERROR_TITLE = "AI Agent Settings could not be read"


def new_ref() -> str:
    """The reference shown to the user and written into the Error Log row."""
    return uuid.uuid4().hex[:12]


def _provider_name(doc, fieldname: str, required: bool) -> str:
    raw = doc.get(fieldname)
    if raw in (None, ""):
        if required:
            raise AISettingsUnavailable(fieldname, "not set")
        return ""
    if not isinstance(raw, str):
        raise AISettingsUnavailable(fieldname, f"value of type {type(raw).__name__}")
    name = raw.strip().lower()
    if name not in PROVIDERS:
        raise AISettingsUnavailable(fieldname, "unknown provider")
    return name


def messages_shown():
    """How many entries ``frappe.local.message_log`` holds now; None when it
    holds no list."""
    log = getattr(getattr(frappe, "local", None), "message_log", None)
    return len(log) if isinstance(log, list) else None


def forget_messages_since(shown) -> None:
    """Trim ``frappe.local.message_log`` back to the ``shown`` entries it had.

    TASKS-473 F.5 (2): Frappe's ``decrypt`` (and ``get_doc`` for a missing
    document) ``frappe.throw``s, and the throw also queues a red message that
    reaches the poster with the request. When the caller handles the failure
    itself, that message is taken out again, as the lot app does: the entries
    that were there before stay, in their order.
    """
    if shown is None:
        return
    log = getattr(getattr(frappe, "local", None), "message_log", None)
    if isinstance(log, list) and len(log) > shown:
        frappe.local.message_log = log[:shown]


def _read_secret(doc, fieldname: str):
    """A stored secret, decrypted; None when nothing is stored.

    ``get_password(..., raise_exception=False)`` would return None for a
    ciphertext that fails to decrypt, which is exactly the silent case: so a
    field that holds a value is read with raise_exception=True and a failure
    stops the load. Frappe's own "Failed to decrypt key ..." message is taken
    out of the message log (F.5 (2)): only the bilingual reply is shown.
    """
    if not doc.get(fieldname):
        return None
    shown = messages_shown()
    try:
        return doc.get_password(fieldname)
    except Exception as exc:
        forget_messages_since(shown)
        raise AISettingsUnavailable(fieldname, exc) from None


def providers_in_use(settings: dict) -> list:
    """default_provider, then fallback_provider when set and different."""
    out = []
    for key in ("default_provider", "fallback_provider"):
        name = (settings.get(key) or "").strip().lower()
        if name and name not in out:
            out.append(name)
    return out


def load_settings() -> dict:
    """AI Agent Settings as the dict the providers take; raises AISettingsUnavailable.

    Provider names come back lower case. ``max_tokens`` and
    ``confidence_threshold`` keep their usual defaults; nothing else is filled
    in from anywhere but the document.
    """
    try:
        doc = frappe.get_single(SETTINGS_DOCTYPE)
    except Exception as exc:
        raise AISettingsUnavailable(SETTINGS_DOCTYPE, exc) from None
    default = _provider_name(doc, "default_provider", required=True)
    fallback = _provider_name(doc, "fallback_provider", required=False)
    out = {"default_provider": default, "fallback_provider": fallback}
    for f in PLAIN_FIELDS:
        out[f] = doc.get(f)
    out["max_tokens"] = doc.get("max_tokens") or 2000
    out["confidence_threshold"] = doc.get("confidence_threshold") or 0.7
    for name in providers_in_use(out):
        for f in SECRET_FIELDS[name]:
            out[f] = _read_secret(doc, f)
    return out


def report_settings_failure(exc: "AISettingsUnavailable") -> str:
    """Write the one Error Log row for a settings failure; return its ref.

    Title, field, exception class and ref only: no secret, no message text.
    """
    ref = new_ref()
    try:
        error_rows.log_error(
            title=SETTINGS_ERROR_TITLE,
            message=f"ref: {ref}\nfield: {exc.where}\nexception: {exc.cause_class}",
        )
    except Exception:
        app_logger().error(f"[AI Agent] {SETTINGS_ERROR_TITLE} (ref {ref})")
    return ref


def settings_unreadable_reply(ref: str) -> str:
    return (
        "⚠️ The AI settings could not be read, so the AI agent did nothing. "
        f"The error is in the Error Log (ref `{ref}`).\n"
        "⚠️ No se pudo leer la configuración de IA, así que el agente de IA no "
        f"hizo nada. El error está en el Error Log (ref `{ref}`)."
    )


def unreadable_api_response(exc: "AISettingsUnavailable") -> dict:
    """What a whitelisted API returns when the settings cannot load."""
    ref = report_settings_failure(exc)
    return {
        "success": False,
        "response": settings_unreadable_reply(ref),
        "error": "AI_SETTINGS_UNREADABLE",
        "error_ref": ref,
    }
