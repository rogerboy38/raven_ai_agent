"""AI Agent Settings, read in one place (TASKS-472).

E.2  ``AI Agent Settings.enabled`` is the on/off switch of every agent path:
     ``@ai``, ``@iot`` and the named bots in ``handle_raven_message``, the
     Pipeline V2 job, and the whitelisted APIs that run an agent. When it is
     off they return before any routing or provider call: nothing is posted
     and nothing is sent outside.

The switch is a plain single-value read. It cannot fail open: a value that is
not clearly 0 or 1, or a read that raises, is ``AISettingsUnavailable``, never
"on".
"""

import frappe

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


def is_enabled() -> bool:
    """True only when ``AI Agent Settings.enabled`` is 1.

    A site that never saved the field reads None, which is off. Raises
    ``AISettingsUnavailable`` when the read fails or the value is not a check
    value: the caller must stop, never route.
    """
    try:
        value = frappe.db.get_single_value(SETTINGS_DOCTYPE, "enabled")
    except Exception as exc:
        raise AISettingsUnavailable("enabled", exc) from None
    if value in _ON:
        return True
    if value in _OFF:
        return False
    raise AISettingsUnavailable(
        "enabled", f"unexpected value of type {type(value).__name__}"
    )


def api_switched_off():
    """None when the agent may run; otherwise the value a whitelisted API returns.

    The whitelisted APIs return to their caller instead of posting, so the
    caller is told the agent is off. No routing, no provider call.
    """
    try:
        if is_enabled():
            return None
    except AISettingsUnavailable:
        pass
    return {
        "success": False,
        "response": AGENT_DISABLED_REPLY,
        "error": "AI_AGENT_DISABLED",
    }
