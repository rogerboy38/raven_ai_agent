"""TASKS-501 A1, A2, A4: the one rights-and-confirmation layer for every chat
command that writes.

Rights. ``require(doctype, ptype, doc)`` asks Frappe whether the AUTHOR of the
chat message (the user of the chat scope; outside a chat scope, the session
user) holds ``ptype`` on that one document: ``create`` to insert, ``submit``
to submit, ``cancel`` to cancel, ``write`` to change, ``read`` on every
source. ``doc`` is a document name, a Document, or None for a DocType-level
``create``. A missing document and a refused one give the same sentence
(``agent_role``'s sentences; any "not found" message the check queued is taken
out again), so a refusal tells nothing about existence. A refusal raises
``ChatRefused``, whose text is that sentence.

Confirmation. A chat command that writes first answers with its plan (the
document type, the name or source, the quantity where stock moves) and stores
ONE pending entry for (author, channel): the route (the handle it came
through), the command id, the parsed arguments and the canonical command
rebuilt from those arguments, never the message text. It acts only when

- the command itself starts with the confirm prefix ``!`` (matched exactly at
  the start of the command), or
- the NEXT message to the same route, from the same author in the same
  channel, is exactly ``confirm`` or ``confirmar`` (trimmed, any case), within
  ``PENDING_TTL`` seconds. The entry is consumed once; a bare confirmation with
  no entry of this author, channel and route answers ``NOTHING_TO_CONFIRM``.

A confirm word inside other text is not a confirmation.

Scope. The chat entries (Raven messages, V2 jobs, ``process_message``) run a
command inside ``chat_scope(user, channel, route)``. Inside a scope, every
write site calls ``guard`` (rights AND a confirmed command); a write reached
without the gate is refused (``NOT_CONFIRMED``), so a command that is not in
the grammar cannot write by accident. Outside a scope (internal callers, REST
twins that check their own caller) ``gate`` lets the call through and
``guard`` asks the rights only.
"""

import contextlib
import contextvars
import json
import re
import time

import frappe

from raven_ai_agent.api import agent_role

# Ten minutes: long enough to read the plan, short enough that a stale plan
# does not run (TASKS-501 RULINGS: "say your value").
PENDING_TTL = 600
CONFIRM_PREFIX = "!"
CONFIRM_WORDS = ("confirm", "confirmar")
_PENDING_KEY = "raven_chat_pending:{user}:{channel}"

CANCEL_REFUSAL = (
    "You do not have permission to cancel this {doctype}. / "
    "No tiene permiso para cancelar este documento ({doctype})."
)
_SENTENCES = {
    "read": agent_role.READ_REFUSAL,
    "write": agent_role.WRITE_REFUSAL,
    "submit": agent_role.SUBMIT_REFUSAL,
    "cancel": CANCEL_REFUSAL,
    "create": agent_role.CREATE_REFUSAL,
}
NOT_CONFIRMED = (
    "This command changes data and was not confirmed; nothing was changed. "
    "Send it again starting with `!`, or answer `confirm` to its plan. / "
    "Este comando modifica datos y no fue confirmado; no se cambió nada. "
    "Envíelo de nuevo empezando con `!`, o responda `confirmar` a su plan."
)
NOTHING_TO_CONFIRM = (
    "Nothing to confirm: no command of yours is waiting here. / "
    "No hay nada que confirmar: no tiene ningún comando pendiente aquí."
)
CONFIRM_HINT = (
    "Nothing has been changed yet. To go ahead, answer `confirm` (or send the "
    "command again starting with `!`) within {minutes} minutes. / "
    "Aún no se cambió nada. Para continuar responda `confirmar` (o envíe el "
    "comando de nuevo empezando con `!`) dentro de {minutes} minutos."
)
# TASKS-501 A4: documents whose submit fires other apps' hooks.
STAMPING_NOTE = (
    "Submitting it runs other apps' hooks, including the external stamping "
    "(e-invoice) provider. / Al validarlo se ejecutan los hooks de otras apps, "
    "incluido el proveedor externo de timbrado (factura electrónica)."
)


class ChatRefused(Exception):
    """A chat command refused before anything was written; ``str()`` is the
    bilingual sentence the author is shown."""


class ChatScope:
    __slots__ = ("user", "channel", "route", "bot", "confirmed")

    def __init__(self, user, channel, route, bot=None):
        self.user = user
        self.channel = channel or ""
        self.route = route or ""
        self.bot = bot
        self.confirmed = False


_scope = contextvars.ContextVar("raven_chat_scope", default=None)


@contextlib.contextmanager
def chat_scope(user, channel, route, bot=None):
    """Run a chat command as ``user`` (the message's author)."""
    token = _scope.set(ChatScope(user, channel, route, bot))
    try:
        yield _scope.get()
    finally:
        _scope.reset(token)


def current():
    """The chat scope of this call, or None outside chat."""
    return _scope.get()


# ---------------------------------------------------------------- rights ----

def _user():
    scope = current()
    if scope is not None:
        return scope.user if isinstance(scope.user, str) and scope.user else None
    return agent_role.session_user()


def may(doctype: str, ptype: str, doc=None) -> bool:
    """True only when Frappe answers exactly True for the author on that one
    document, or, with ``doc`` None, on the DocType (for a document not made
    yet). An empty name, a missing document, a failing check or an unknown
    author count as no."""
    user = _user()
    if user is None or not (isinstance(doctype, str) and doctype):
        return False
    if doc is not None and not (isinstance(doc, str) and doc) and not hasattr(doc, "doctype"):
        return False
    shown = agent_role._messages_shown()
    try:
        return frappe.has_permission(doctype, ptype, doc=doc, user=user) is True
    except Exception:
        return False
    finally:
        agent_role._forget_messages_since(shown)


def refusal(doctype: str, ptype: str, doc=None):
    """None when the author may; else the one sentence (missing alike)."""
    if may(doctype, ptype, doc):
        return None
    return _SENTENCES.get(ptype, agent_role.WRITE_REFUSAL).format(doctype=doctype)


def require(doctype: str, ptype: str, doc=None) -> None:
    """Raise ``ChatRefused`` unless the author may ``ptype`` that document."""
    message = refusal(doctype, ptype, doc)
    if message:
        raise ChatRefused(message)


def require_system_manager() -> None:
    """Raise ``ChatRefused`` unless the author is a System Manager."""
    user = _user()
    try:
        roles = frappe.get_roles(user) if user else []
    except Exception:
        roles = []
    if not isinstance(roles, (list, tuple, set, frozenset)) or agent_role.SYSTEM_MANAGER not in roles:
        raise ChatRefused(agent_role.SYSTEM_MANAGER_REFUSAL)


def guard(doctype: str, ptype: str, doc=None) -> None:
    """At a write site: inside chat, the command must have passed the gate
    confirmed; then the author's right on that document and action."""
    scope = current()
    if scope is not None and not scope.confirmed:
        raise ChatRefused(NOT_CONFIRMED)
    require(doctype, ptype, doc)


# ---------------------------------------------------------- confirmation ----

def split_confirm(text):
    """(confirmed, command): ``confirmed`` when the command starts with the
    confirm prefix, matched exactly at the start; the command without it."""
    t = (text or "").strip()
    if t.startswith(CONFIRM_PREFIX):
        return True, t[len(CONFIRM_PREFIX):].strip()
    return False, t


def is_bare_confirm(text) -> bool:
    """A message that is only the confirm word (trimmed, any case)."""
    return isinstance(text, str) and text.strip().lower() in CONFIRM_WORDS


def _key(user, channel):
    return _PENDING_KEY.format(user=user, channel=channel or "")


def _cache():
    return frappe.cache()


def store(command: str, args: dict, canonical: str) -> bool:
    """Keep one pending entry for the scope's author and channel (it replaces
    an older one). False outside chat or when it cannot be stored."""
    scope = current()
    if scope is None or not scope.user:
        return False
    entry = {
        "route": scope.route,
        "bot": scope.bot,
        "command": command,
        "args": args or {},
        "canonical": canonical,
        "user": scope.user,
        "channel": scope.channel,
        "expires": time.time() + PENDING_TTL,
    }
    try:
        _cache().set_value(_key(scope.user, scope.channel), json.dumps(entry), expires_in_sec=PENDING_TTL)
        return True
    except Exception:
        return False


def take(user, channel, route):
    """The pending entry of this author, channel and route, consumed; None
    when there is none, it expired, or it was queued by another route (that
    one is left in place for its own route)."""
    key = _key(user, channel)
    try:
        raw = _cache().get_value(key)
    except Exception:
        return None
    if not raw:
        return None
    try:
        entry = json.loads(raw) if isinstance(raw, (str, bytes)) else dict(raw)
    except (TypeError, ValueError):
        entry = None
    if not isinstance(entry, dict):
        _forget(key)
        return None
    if entry.get("user") != user or (entry.get("channel") or "") != (channel or ""):
        return None
    if entry.get("route") != route:
        return None
    _forget(key)
    try:
        if float(entry.get("expires") or 0) < time.time():
            return None
    except (TypeError, ValueError):
        return None
    if not isinstance(entry.get("canonical"), str) or not entry["canonical"]:
        return None
    return entry


def _forget(key):
    try:
        _cache().delete_value(key)
    except Exception:
        pass


def gate(confirmed: bool, command: str, args: dict, canonical: str, plan: str):
    """Before a command writes. Returns None when it may go ahead (outside
    chat, or confirmed: the scope is marked confirmed), else the reply to
    post: the plan, with the confirm hint, and the pending entry stored."""
    scope = current()
    if scope is None:
        return None
    if confirmed:
        scope.confirmed = True
        return None
    store(command, args, canonical)
    return f"{plan}\n\n{CONFIRM_HINT.format(minutes=PENDING_TTL // 60)}"


def fullmatch(pattern: str, text: str):
    """The grammar's one matcher: the whole command, words separated by
    spaces, any case (a command inside other text does not match)."""
    return re.fullmatch(pattern, re.sub(r"\s+", " ", (text or "").strip()), re.IGNORECASE)
