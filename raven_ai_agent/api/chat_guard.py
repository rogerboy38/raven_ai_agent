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
import hashlib
import json
import re
import time
import urllib.parse
import uuid

import frappe

from raven_ai_agent.api import agent_role

# Ten minutes: long enough to read the plan, short enough that a stale plan
# does not run (TASKS-501 RULINGS: "say your value").
PENDING_TTL = 600
CONFIRM_PREFIX = "!"
CONFIRM_WORDS = ("confirm", "confirmar")
_PENDING_KEY = "raven_chat_pending:{user}:{channel}"
# TASKS-501 G4: the author's latest message in a channel, set by the Raven
# Message hook before anything else runs
_LAST_KEY = "raven_chat_last:{user}:{channel}"
# TASKS-511 F7: the one marker that a stored plan has been taken (its name
# is the digest of the stored entry)
_TAKEN_KEY = "raven_chat_taken:{digest}"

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
    "delete": (
        "You do not have permission to delete this {doctype}. / "
        "No tiene permiso para eliminar este documento ({doctype})."
    ),
}
NOT_CONFIRMED = (
    "This command changes data and was not confirmed; nothing was changed. "
    "Send it again starting with `!`, or answer `confirm` to its plan. / "
    "Este comando modifica datos y no fue confirmado; no se cambió nada. "
    "Envíelo de nuevo empezando con `!`, o responda `confirmar` a su plan."
)
# TASKS-517 F1: a confirmation whose planned document is gone does nothing
PLANNED_GONE = (
    "The planned document no longer exists; nothing was changed. / "
    "El documento planeado ya no existe; no se cambió nada."
)
NOTHING_TO_CONFIRM = (
    "Nothing to confirm: no command of yours is waiting here. / "
    "No hay nada que confirmar: no tiene ningún comando pendiente aquí."
)
# TASKS-501 H4: a confirmation taken for a step that then could not run
NOTHING_DONE = (
    "Nothing was done: the step this confirmation was for could not run now "
    "(it is switched off, or nothing takes it). Send the command again. / No "
    "se hizo nada: el paso que confirmó no pudo ejecutarse ahora (está "
    "desactivado, o nada lo atiende). Envíe el comando de nuevo."
)
# TASKS-501 J1: a confirmed command whose skill ran and did not finish.
# Neither says "nothing was done" nor "send it again": it may have written.
COMMAND_FAILED = (
    "The command did not complete: it reported an error (ref `{ref}`). Check "
    "the document before doing anything else. / El comando no terminó: informó "
    "un error (ref `{ref}`). Revise el documento antes de hacer otra cosa."
)
COMMAND_STOPPED = (
    "The command stopped with an error and may have changed something; check "
    "the document (ref `{ref}`). / El comando se detuvo con un error y puede "
    "haber cambiado algo; revise el documento (ref `{ref}`)."
)
SUPERSEDED = (
    "Nothing has been changed, and this plan was not kept: you sent another "
    "message here after this command, or it waited too long to run. Send the "
    "command again to plan it. / No se cambió nada y este plan no se guardó: "
    "envió otro mensaje aquí después de este comando, o esperó demasiado para "
    "ejecutarse. Envíe el comando de nuevo para planearlo."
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
    __slots__ = ("user", "channel", "route", "bot", "confirmed", "message", "superseded")

    def __init__(self, user, channel, route, bot=None, message=None):
        self.user = user
        self.channel = channel or ""
        self.route = route or ""
        self.bot = bot
        self.confirmed = False
        self.message = message  # TASKS-501 G4: the Raven Message being run
        self.superseded = False


_scope = contextvars.ContextVar("raven_chat_scope", default=None)
# TASKS-517 F1: the stored plan a bare confirmation took, while its replay
# runs (set by ``take``; cleared by the next ``take``, ``drop`` and when the
# chat scope ends)
_replay = contextvars.ContextVar("raven_chat_replay", default=None)


@contextlib.contextmanager
def chat_scope(user, channel, route, bot=None, message=None):
    """Run a chat command as ``user`` (the message's author). ``message`` is
    the Raven Message that carries the command, when there is one (G4)."""
    token = _scope.set(ChatScope(user, channel, route, bot, message))
    try:
        yield _scope.get()
    finally:
        _scope.reset(token)
        _replay.set(None)  # TASKS-517 F1: the replay ends with its scope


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


def sentence(doctype: str, ptype: str) -> str:
    """The one refusal sentence for ``ptype`` (used for missing and refused alike)."""
    return _SENTENCES.get(ptype, agent_role.WRITE_REFUSAL).format(doctype=doctype)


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


def read_or_none(doctype: str, name: str):
    """TASKS-501 G5: a linked document a chat command may use only when the
    author may read it: the document, or None (unreadable or missing)."""
    try:
        return read_doc(doctype, name)
    except ChatRefused:
        return None


def read_doc(doctype: str, name: str):
    """TASKS-501 F13: a document a chat answer shows: the author's read right
    first, then the load; a missing document answers the same refusal
    sentence as an unreadable one (``ChatRefused``)."""
    require(doctype, "read", name)
    try:
        return frappe.get_doc(doctype, name)
    except Exception as exc:
        missing = getattr(frappe, "DoesNotExistError", None)
        if isinstance(missing, type) and isinstance(exc, missing):
            raise ChatRefused(sentence(doctype, "read"))
        raise


def guard(doctype: str, ptype: str, doc=None) -> None:
    """At a write site: inside chat, the command must have passed the gate
    confirmed; then the author's right on that document and action."""
    scope = current()
    if scope is not None and not scope.confirmed:
        raise ChatRefused(NOT_CONFIRMED)
    require(doctype, ptype, doc)
    # A Document inserted earlier with ignore_permissions keeps that flag
    # (reload() does not clear it), so its later submit would go unchecked
    # by Frappe: after our own check passed, Frappe checks too.
    flags = getattr(doc, "flags", None) if doc is not None and not isinstance(doc, str) else None
    if flags is not None:
        try:
            flags.ignore_permissions = False
        except Exception:
            pass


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
        "message": scope.message,
        "expires": time.time() + PENDING_TTL,
        # TASKS-511 F7: each stored plan is its own (the taken marker's name)
        "nonce": uuid.uuid4().hex,
    }
    key = _key(scope.user, scope.channel)
    try:
        if _superseded(scope):
            scope.superseded = True
            return False
        _cache().set_value(key, json.dumps(entry), expires_in_sec=PENDING_TTL)
        # TASKS-501 G4: checked again after the write. A later message whose
        # hook ran before the write is seen here (the hook notes the message
        # before it drops); one whose hook runs after the write drops it.
        if _superseded(scope):
            _forget_if_ours(key, scope.message)
            scope.superseded = True
            return False
        return True
    except Exception:
        return False


def superseded() -> bool:
    """TASKS-501 H6: True when this scope's last ``store`` kept no plan
    because the author's message was superseded (G4/H5)."""
    scope = current()
    return bool(scope is not None and scope.superseded)


def after_store(stored: bool) -> str:
    """TASKS-501 H6: the line a direct ``store`` caller shows under its plan:
    SUPERSEDED when the plan was not kept for that reason, else the confirm
    hint (as ``gate``)."""
    if not stored and superseded():
        return SUPERSEDED
    return CONFIRM_HINT.format(minutes=PENDING_TTL // 60)


def failure_reply(sentence: str, route: str, exc: BaseException = None) -> str:
    """TASKS-501 J1: ``sentence`` (COMMAND_FAILED or COMMAND_STOPPED) with a
    new ref, and one Error Log row holding the route, the exception class
    and the ref only (no exception text, no trace of the message)."""
    import uuid

    ref = uuid.uuid4().hex[:12]
    try:
        from raven_ai_agent.api import error_rows

        error_rows.log_error(
            title="Raven AI Agent chat command",
            message=f"route: {route}\nexception: {type(exc).__name__ if exc is not None else '-'}\nref: {ref}")
    except Exception:
        pass
    return sentence.format(ref=ref)


def note_message(user, channel, message_name) -> None:
    """The Raven Message hook, before anything else: ``message_name`` is now
    this author's latest message in this channel (TASKS-501 G4)."""
    if user and message_name:
        try:
            _cache().set_value(_LAST_KEY.format(user=user, channel=channel or ""), message_name,
                               expires_in_sec=PENDING_TTL)
        except Exception:
            pass


def _superseded(scope) -> bool:
    """True when the scope runs a Raven Message and the author has sent a
    later one in this channel (TASKS-501 G4: a queued V2 job must not store
    a plan after the author's next message has gone by).

    TASKS-501 H5: fail closed. With no note at all (it expired after
    PENDING_TTL, or was never written) the scope's message cannot be shown
    to be the latest, so the plan is not kept."""
    if not scope.message:
        return False
    last = _cache().get_value(_LAST_KEY.format(user=scope.user, channel=scope.channel))
    if isinstance(last, bytes):
        last = last.decode()
    return not last or last != scope.message


def _forget_if_ours(key, message) -> None:
    try:
        raw = _cache().get_value(key)
        entry = json.loads(raw) if isinstance(raw, (str, bytes)) else None
    except Exception:
        entry = None
    if isinstance(entry, dict) and entry.get("message") == message:
        _forget(key)


def take(user, channel, route, keep_other=False):
    """The pending entry of this author, channel and route, consumed; None
    when there is none, it expired, or it was queued by another route.
    TASKS-501 G9: a confirmation for another route is not the confirmation
    of that plan, so the plan is dropped too; ``keep_other`` leaves it in
    place (only for a caller that tries several routes in turn).
    TASKS-517 F1: the entry taken is the replay of this scope (``replaying``)."""
    _replay.set(None)
    entry = _take(user, channel, route, keep_other)
    if entry is not None:
        _replay.set(entry)
    return entry


def _take(user, channel, route, keep_other=False):
    """``take`` without the replay mark."""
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
        if not keep_other:
            _forget(key)
        return None
    # TASKS-511 F7: two confirmations arriving together both read the plan;
    # only the one that sets the taken marker first gets it
    try:
        won = _claim(raw)
    except Exception:
        _forget(key)
        return None
    if not won:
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


def _claim(raw) -> bool:
    """TASKS-511 F7: one atomic redis ``SET NX`` (with the plan's own expiry)
    on a marker named after this stored entry. True for the first caller
    only; a second take of the same entry gets False."""
    if isinstance(raw, str):
        data = raw.encode()
    elif isinstance(raw, bytes):
        data = raw
    else:
        data = json.dumps(raw, sort_keys=True, default=str).encode()
    cache = _cache()
    marker = cache.make_key(_TAKEN_KEY.format(digest=hashlib.sha256(data).hexdigest()))
    return bool(cache.set(marker, 1, nx=True, ex=PENDING_TTL))


def _forget(key):
    try:
        _cache().delete_value(key)
    except Exception:
        pass


def drop(user, channel) -> None:
    """Forget this author's pending command in this channel (TASKS-501 F3:
    the confirmation must be the NEXT message of the author there; any other
    message of theirs drops the plan)."""
    _replay.set(None)  # TASKS-517 F1
    if user:
        _forget(_key(user, channel))


def without_mentions(text) -> str:
    """The text without its leading @mentions (as ``fullmatch`` reads it)."""
    return re.sub(r"^(?:@[\w-]+\s+)+", "", (text or "").strip())


def entry(user, channel, route, message):
    """At a chat entry, before routing (TASKS-501 F1, F3). Returns
    ``(message, pending, reply)``: a bare confirmation becomes the pending
    command of this author, channel and route (with the prefix), or, with
    none, ``reply`` is ``NOTHING_TO_CONFIRM``; any other message first drops
    the author's pending command of this channel, then is routed unchanged."""
    if is_bare_confirm(without_mentions(message)):
        pending = take(user, channel, route)
        if pending is None:
            return None, None, NOTHING_TO_CONFIRM
        return CONFIRM_PREFIX + pending["canonical"], pending, None
    drop(user, channel)
    return message, None, None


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
    if not store(command, args, canonical) and scope.superseded:
        return f"{plan}\n\n{SUPERSEDED}"  # TASKS-501 G4
    return f"{plan}\n\n{CONFIRM_HINT.format(minutes=PENDING_TTL // 60)}"


def fullmatch(pattern: str, text: str):
    """The grammar's one matcher: the whole command, words separated by
    spaces, any case (a command inside other text does not match)."""
    text = re.sub(r"\s+", " ", (text or "").strip())
    # the handle's own mention (``@workflow run …``) addresses, it is not
    # part of the command
    text = re.sub(r"^(?:@[\w-]+ )+", "", text)
    return re.fullmatch(pattern, text, re.IGNORECASE)


def run(confirmed: bool, command: str, args: dict, canonical: str, plan: str, rights, action):
    """One chat write: every right in ``rights`` ((doctype, ptype, doc)
    triples; ``doc`` None asks the DocType) first, then the confirmation,
    then ``action()``. Returns the plan text while it waits, else what
    ``action`` returns. A refusal raises ``ChatRefused``."""
    for doctype, ptype, doc in rights:
        require(doctype, ptype, doc)
    reply = gate(confirmed, command, args, canonical, plan)
    if reply is not None:
        return reply
    return action()


def refusing(fn):
    """Decorator for a chat ``process_command``-style method that answers
    text: a ``ChatRefused`` becomes its sentence."""
    import functools

    @functools.wraps(fn)
    def wrapper(*a, **k):
        try:
            return fn(*a, **k)
        except ChatRefused as refused:
            return str(refused)

    return wrapper


# TASKS-501 A4 (stock Batches by chat): the lot app owns lots now.
BATCH_REFUSAL = (
    "Lots are not made or chosen by chat any more: a lot (and its stock Batch) comes "
    "from the lot app (Lot / Sub-lot made from the Work Order). / Los lotes ya no se "
    "crean ni se eligen por chat: un lote (y su Batch de inventario) viene de la app de "
    "lotes (Lote / Sublote creado desde la orden de trabajo)."
)
LOT_NEEDED = (
    "Name the lot to finish into: add `lot <lot>` to the command. The lot comes from the "
    "lot app (Lot / Sub-lot made from the Work Order); chat does not make or pick one. / "
    "Indique el lote de destino: agregue `lote <lote>` al comando. El lote viene de la app "
    "de lotes (Lote / Sublote creado desde la orden de trabajo); el chat no crea ni elige uno."
)
LOT_OTHER_ITEM = (
    "That lot is not a lot of the item this Work Order makes. / "
    "Ese lote no es del artículo que fabrica esta orden de trabajo."
)


# TASKS-511 F9 (ruled): chat does not pick lots for a Delivery Note
DN_LOTS_IN_FORM = (
    "Delivery Note {dn} was saved as a draft with no lot: its items {items} carry "
    "lots, and chat does not pick lots. A person picks the lots in the Delivery Note "
    "form (where the shipping check and the hold apply) and submits it there. / La "
    "nota de entrega {dn} se guardó en borrador sin lote: sus artículos {items} llevan "
    "lote, y el chat no elige lotes. Una persona elige los lotes en el formulario de la "
    "nota de entrega (donde aplican la revisión de envío y la retención) y la valida ahí."
)


# TASKS-511 F9: what a plan says for a Delivery Note with lot items
DN_DRAFT_EN = (
    "a draft Delivery Note with no lots (items {items} carry lots; a person picks "
    "the lots in the Delivery Note form and submits it there)"
)
DN_DRAFT_ES = (
    "una nota de entrega en borrador sin lotes (los artículos {items} llevan lote; "
    "una persona elige los lotes en el formulario de la nota de entrega y la valida ahí)"
)


def plan_lot_items(doctype: str, name) -> list:
    """TASKS-511 F9: for a plan, ``lot_items`` of the source document
    (Sales Order, Quotation), read only when the author may read it; else
    an empty list (the command's own read check then refuses)."""
    if not may(doctype, "read", name):
        return []
    try:
        return lot_items(frappe.get_doc(doctype, name))
    except Exception:
        return []


def lot_items(doc) -> list:
    """TASKS-511 F9: inside a chat scope, the item codes of ``doc``'s rows
    that carry a lot or a serial number (``Item.has_batch_no`` /
    ``has_serial_no``); outside chat, an empty list."""
    if current() is None:
        return []
    out = []
    for row in doc.get("items") or []:
        code = row.item_code
        if code in out:
            continue
        if frappe.db.get_value("Item", code, "has_batch_no") or frappe.db.get_value(
            "Item", code, "has_serial_no"
        ):
            out.append(code)
    return out


STOCK_NOT_READABLE = "not readable by you / sin permiso de lectura"


def stock_qty(item_code, warehouse):
    """TASKS-511 F2: a Bin stock quantity a chat answer may show: the
    ``actual_qty`` (0 when there is no Bin) when the author may read Bin,
    else None (show ``STOCK_NOT_READABLE``, never a number)."""
    if not may("Bin", "read"):
        return None
    return frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": warehouse}, "actual_qty") or 0


def strip_lots(dn, lots) -> None:
    """TASKS-511 D2: on the rows of ``lots``, before the insert: no lot, no
    serial number, no bundle, and ``use_serial_batch_fields`` 0. ERPNext's
    validate (``set_missing_item_details`` -> ``get_item_details`` ->
    ``update_stock``, erpnext/stock/get_item_details.py) picks a lot into
    ``batch_no`` when Stock Settings ``auto_create_serial_and_batch_bundle_for_outward``
    is on and the row uses the serial/batch fields; with the row's flag off
    it picks none. A person picks the lots in the form."""
    for row in dn.get("items") or []:
        if row.item_code in lots:
            row.use_serial_batch_fields = 0
            row.batch_no = None
            row.serial_no = None
            row.serial_and_batch_bundle = None


def keep_lots_out(dn, lots) -> None:
    """TASKS-511 D2: after the insert, if anything still put a lot, a serial
    number or a bundle on a row of ``lots``, clear it and save the draft
    once (the author's write right; validate picks none with the flag off)."""
    if any(row.item_code in lots and (getattr(row, "batch_no", None) or getattr(row, "serial_no", None)
                                      or getattr(row, "serial_and_batch_bundle", None))
           for row in dn.get("items") or []):
        strip_lots(dn, lots)
        guard("Delivery Note", "write", dn)
        dn.save()


def require_lot(lot: str, item_code: str) -> None:
    """A named lot must be an existing stock Batch the author may read, of
    ``item_code``; a plain read, never a create or a pick."""
    require("Batch", "read", lot)
    try:
        batch_item = frappe.db.get_value("Batch", lot, "item")
    except Exception:
        batch_item = None
    if batch_item != item_code:
        raise ChatRefused(LOT_OTHER_ITEM)


def word(text: str, *phrases: str) -> bool:
    """TASKS-501 A4: True when any phrase stands as whole words in ``text``
    ("issue" is not in "issues", "submit" is not in "submitted")."""
    low = (text or "").lower()
    return any(
        re.search(r"(?<![\w-])" + re.escape(p.lower()) + r"(?![\w-])", low) for p in phrases
    )


def named_lot(text: str):
    """The lot a command names (`lot <id>` / `lote <id>`), or None."""
    m = re.search(r"(?<![\w-])(?:lot|lote)\s+([^\s,;]+)", text or "", re.IGNORECASE)
    return m.group(1) if m else None


def put_into_lot(se, item_code: str, lot: str) -> None:
    """Set ``lot`` on the finished/received rows of ``item_code``."""
    for row in (se.get("items") or []):
        if row.item_code == item_code and not getattr(row, "s_warehouse", None):
            row.use_serial_batch_fields = 1
            row.batch_no = lot


def lot_for(item_code: str, text: str):
    """For a lot-tracked item: the lot the command names, checked (an
    existing Batch of that item the author may read); ``LOT_NEEDED`` raised
    when none is named. For other items: None."""
    if not frappe.db.get_value("Item", item_code, "has_batch_no"):
        return None
    lot = named_lot(text)
    if not lot:
        raise ChatRefused(LOT_NEEDED)
    require_lot(lot, item_code)
    return lot


# TASKS-501 A4: writes that went straight to the tables (raw SQL) are not
# done by chat any more.
NOT_BY_CHAT = (
    "This change is not done by chat (it wrote straight to the tables, past every "
    "check). Do it in the document's form. / Este cambio no se hace por chat (escribía "
    "directo en las tablas, sin ninguna validación). Hágalo en el formulario del documento."
)


def name_token(name) -> str:
    """TASKS-511 D1: a resolved document name as ONE grammar token, for a
    stored canonical command. A name may hold spaces (a Sales Order name can
    carry the customer's name); percent-encoded, the confirm replays the
    planned document itself through the same grammar."""
    return urllib.parse.quote(name or "", safe="-._")


def from_token(token) -> str:
    """TASKS-511 D1: the name a grammar token stands for (``name_token``
    undone; a typed id comes back unchanged)."""
    return urllib.parse.unquote(token or "")


def resolved(value, fallback: str) -> str:
    """A resolver's answer when it is a name, else the typed name."""
    return value if isinstance(value, str) and value else fallback


def replaying():
    """TASKS-517 F1: the stored plan (its entry) whose confirmation is being
    replayed in this chat scope, else None (a typed command, ``!`` included)."""
    scope = current()
    entry = _replay.get()
    # TASKS-519 F2: only the scope's own plan (its author and channel)
    if scope is None or not isinstance(entry, dict) or (
            entry.get("user") != scope.user or (entry.get("channel") or "") != scope.channel):
        return None
    return entry


def end_replay() -> None:
    """TASKS-519 F2: forget the replay mark (the Raven Message hook calls this
    when it ends, so a mark taken where no scope opened after it does not
    reach the next message on the worker thread)."""
    _replay.set(None)


def planned(doctype: str, name, resolve=None) -> str:
    """TASKS-517 F1: the document a write command acts on. On the replay of
    a stored plan, the exact name the plan stored, which must still exist
    (else ``ChatRefused(PLANNED_GONE)``; the plan was used up when taken);
    no partial or fuzzy lookup runs. Otherwise ``resolve(name)`` as before
    (the typed name when it finds none), or ``name`` with no resolver."""
    if replaying() is not None:
        try:
            found = frappe.db.exists(doctype, name) if isinstance(name, str) and name else None
        except Exception:
            found = None
        if not name or found != name:  # an empty stored name is no plan either
            raise ChatRefused(PLANNED_GONE)
        return name
    return resolved(resolve(name), name) if resolve is not None else name
