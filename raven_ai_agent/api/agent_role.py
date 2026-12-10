"""The role the agent's file-extraction and memory-consolidation APIs require
(TASKS-475b ruling 1).

``AI Agent User`` is shipped by this app as a fixture
(``raven_ai_agent/fixtures/role.json``), so install and migrate create it.
A caller passes when they hold ``AI Agent User`` or ``System Manager``.

The check is the first thing those whitelisted APIs do: before the
``enabled`` switch, before any settings or secret read, before any enqueue.
A refusal is ``frappe.PermissionError`` (HTTP 403) with a sentence in
English and Spanish; it writes no Error Log row and reads nothing else.
Roles that cannot be read count as not held.

Memory consolidation covers only the caller's own memory notes (AI Memory
rows whose ``user`` is the caller) unless the caller is a System Manager.

TASKS-475c ruling 3: every whitelisted function of the app that is not a
guest endpoint starts with one of these checks as its first statement:
``require_agent_role()`` (AI Agent User or System Manager) or
``require_system_manager()`` (System Manager only: the migration fixer's
APIs, ``import_bom`` and the bug reporter's setup calls). Where Python code
of the app also calls a whitelisted function (the chat path, document hooks,
scheduled jobs), it calls a plain inner function without the check, so the
rule gates the web call only. ``tests/test_t475c_r3_whitelist_lock.py``
walks every ``@frappe.whitelist`` and holds the table of classes.

TASKS-475c rulings 1 and 2: ``require_read(doctype, name)`` refuses (403) a
caller who may not read that one document.

TASKS-475d ruling 3: a missing document and a refused one get the same
answer. Frappe's permission check on a document name loads the document, and
for a missing one ``frappe.throw``s "<DocType> <name> not found", which also
queues that sentence in ``frappe.local.message_log`` (it would reach the
caller as ``_server_messages``). ``may`` takes out whatever the check queued,
so the refusal leaves the same status, sentence, ``exc_type`` and
``_server_messages`` whether the document is missing or refused.

TASKS-475d ruling (a): the two invoice fixers accept System Manager OR
Accounts Manager (``require_system_or_accounts_manager``); the other System
Manager functions stay System Manager only.

TASKS-475d ruling 2: PO extraction needs WRITE permission on the Sales
Order and a File attached to that Sales Order (``is_attached_to``); every
extraction refusal is the one sentence ``EXTRACTION_REFUSAL``, so a refused,
missing or elsewhere-attached File and a refused or missing Sales Order all
answer alike. TASKS-475d (d): ``extract_po_from_attachment`` computes its
checks as booleans (``may``, ``is_attached_to``) and raises from one
``refuse`` line, so even Frappe's traceback is the same for every refusal.
"""

import frappe

AGENT_ROLE = "AI Agent User"
SYSTEM_MANAGER = "System Manager"
ACCOUNTS_MANAGER = "Accounts Manager"

ROLE_REFUSAL = (
    "You need the AI Agent User role (or System Manager) to use this. / "
    "Necesita el rol AI Agent User (o System Manager) para usar esto."
)
OTHER_USER_REFUSAL = (
    "Only a System Manager can consolidate another user's memory notes. / "
    "Solo un System Manager puede consolidar las notas de memoria de otro usuario."
)
SYSTEM_MANAGER_REFUSAL = (
    "You need the System Manager role to use this. / "
    "Necesita el rol System Manager para usar esto."
)
ACCOUNTS_REFUSAL = (
    "You need the System Manager or Accounts Manager role to use this. / "
    "Necesita el rol System Manager o Accounts Manager para usar esto."
)
READ_REFUSAL = (
    "You do not have permission to read this {doctype}. / "
    "No tiene permiso para leer este documento ({doctype})."
)
WRITE_REFUSAL = (
    "You do not have permission to change this {doctype}. / "
    "No tiene permiso para modificar este documento ({doctype})."
)
EXTRACTION_REFUSAL = (
    "You may not run a purchase order extraction for this Sales Order. / "
    "No puede ejecutar una extracción de orden de compra para esta orden de venta."
)
# TASKS-490 A9 (VM3 479 m2): submitting a document named by the caller.
SUBMIT_REFUSAL = (
    "You do not have permission to submit this {doctype}. / "
    "No tiene permiso para validar este documento ({doctype})."
)
# TASKS-493 A2 (VM3 major 2): inserting a document of a DocType.
CREATE_REFUSAL = (
    "You do not have permission to create a {doctype}. / "
    "No tiene permiso para crear un documento ({doctype})."
)
REFUSAL_TITLE = "Not permitted / No permitido"
# TASKS-475e ruling 1: the one reply a chat author without the role gets.
CHAT_REFUSAL = (
    "You do not have access to the AI agent (role AI Agent User needed). / "
    "No tiene acceso al agente de IA (se necesita el rol AI Agent User)."
)


def _caller_roles() -> frozenset:
    """The session user's roles; empty when they cannot be read."""
    try:
        roles = frappe.get_roles()
    except Exception:
        return frozenset()
    if not isinstance(roles, (list, tuple, set, frozenset)):
        return frozenset()
    return frozenset(r for r in roles if isinstance(r, str))


def holds_agent_role() -> bool:
    roles = _caller_roles()
    return AGENT_ROLE in roles or SYSTEM_MANAGER in roles


def is_system_manager() -> bool:
    return SYSTEM_MANAGER in _caller_roles()


def user_may_chat(user) -> bool:
    """TASKS-475e ruling 1: True only when ``user`` (a Raven Message's
    author) holds AI Agent User or System Manager. A user that is empty or
    not a string, or roles that cannot be read, count as no access."""
    if not (isinstance(user, str) and user):
        return False
    try:
        roles = frappe.get_roles(user)
    except Exception:
        return False
    if not isinstance(roles, (list, tuple, set, frozenset)):
        return False
    return AGENT_ROLE in roles or SYSTEM_MANAGER in roles


def session_user():
    """The session user's name, or None when it cannot be read."""
    try:
        user = frappe.session.user
    except Exception:
        return None
    return user if isinstance(user, str) and user else None


def refuse(message: str):
    """Raise ``frappe.PermissionError`` (HTTP 403) carrying ``message``.

    The message is also queued for the caller's screen, as ``frappe.throw``
    does; a failure to queue it never stops the refusal.
    """
    try:
        frappe.msgprint(message, title=REFUSAL_TITLE, indicator="red")
    except Exception:
        pass
    raise frappe.PermissionError(message)


def require_agent_role() -> None:
    """Refuse (403) a caller holding neither AI Agent User nor System Manager."""
    if not holds_agent_role():
        refuse(ROLE_REFUSAL)


def require_system_manager() -> None:
    """Refuse (403) a caller who is not a System Manager (TASKS-475c ruling 3).

    AI Agent User alone does not pass.
    """
    if not is_system_manager():
        refuse(SYSTEM_MANAGER_REFUSAL)


def require_system_or_accounts_manager() -> None:
    """Refuse (403) a caller holding neither System Manager nor Accounts
    Manager (TASKS-475d ruling (a): the two invoice fixers).

    AI Agent User alone does not pass.
    """
    roles = _caller_roles()
    if SYSTEM_MANAGER not in roles and ACCOUNTS_MANAGER not in roles:
        refuse(ACCOUNTS_REFUSAL)


def _messages_shown():
    """How many entries ``frappe.local.message_log`` holds now; None when it
    holds no list."""
    try:
        log = frappe.local.message_log
    except Exception:
        return None
    return len(log) if isinstance(log, list) else None


def _forget_messages_since(shown) -> None:
    """Trim ``frappe.local.message_log`` back to its first ``shown`` entries."""
    if shown is None:
        return
    try:
        log = frappe.local.message_log
        if isinstance(log, list) and len(log) > shown:
            del log[shown:]
    except Exception:
        pass


def may(doctype: str, name, ptype: str) -> bool:
    """True only when Frappe answers exactly True to ``ptype`` on that one
    document.

    A name that is empty or not a string counts as no permission (an empty
    one would otherwise ask only the DocType-level permission), and so do a
    document that does not exist and a check that fails. TASKS-475d ruling 3:
    any message the check queued (Frappe's "not found" for a missing
    document) is taken out again, so nothing tells a missing document from a
    refused one.
    """
    if not (isinstance(name, str) and name):
        return False
    shown = _messages_shown()
    try:
        return frappe.has_permission(doctype, ptype, doc=name) is True
    except Exception:
        return False
    finally:
        _forget_messages_since(shown)


def require_read(doctype: str, name, refusal: str = None) -> None:
    """Refuse (403) a caller without read permission on that one document
    (TASKS-475c rulings 1 and 2; see ``may``). A missing document gets the
    same answer (TASKS-475d ruling 3)."""
    if not may(doctype, name, "read"):
        refuse(refusal or READ_REFUSAL.format(doctype=doctype))


def require_write(doctype: str, name, refusal: str = None) -> None:
    """Refuse (403) a caller without write permission on that one document
    (TASKS-475d ruling 2; see ``may``)."""
    if not may(doctype, name, "write"):
        refuse(refusal or WRITE_REFUSAL.format(doctype=doctype))


def require_submit(doctype: str, name, refusal: str = None) -> None:
    """Refuse (403) a caller without submit permission on that one document
    (TASKS-490 A9, VM3 479 m2; see ``may``): a missing document gets the
    same answer."""
    if not may(doctype, name, "submit"):
        refuse(refusal or SUBMIT_REFUSAL.format(doctype=doctype))


def may_create(doctype: str) -> bool:
    """TASKS-493 A2: True only when Frappe answers exactly True to "create"
    on that DocType for the caller; a failing check counts as no."""
    shown = _messages_shown()
    try:
        return frappe.has_permission(doctype, "create") is True
    except Exception:
        return False
    finally:
        _forget_messages_since(shown)


def require_create(doctype: str) -> None:
    """TASKS-493 A2: refuse (403) a caller who may not create a ``doctype``."""
    if not may_create(doctype):
        refuse(CREATE_REFUSAL.format(doctype=doctype))


def own_user(user):
    """TASKS-493 A6: whose memory or search a caller-supplied ``user`` may
    mean. A System Manager gets ``user`` as given (None stays None: every
    user, where the function allows it). Anyone else gets the session user
    whatever they passed: the argument is ignored, without an error. Roles
    that cannot be read count as not a System Manager.

    TASKS-493 R6: fails closed. A session user that cannot be read, or is
    Guest, is refused (403) before anything else: the answer is never None
    ("every user") for want of a caller."""
    caller = session_user()
    if caller is None or caller == "Guest":
        refuse(ROLE_REFUSAL)
    if is_system_manager():
        return user
    return caller


# TASKS-490 review 6: the refusal sentence per permission type.
_REFUSALS = {"read": READ_REFUSAL, "write": WRITE_REFUSAL, "submit": SUBMIT_REFUSAL}
# TASKS-493 A10: the same sentences when no DocType was given (a reference
# name without its type read "…this None").
_REFUSALS_NO_DOCTYPE = {
    "read": (
        "You do not have permission to read this document. / "
        "No tiene permiso para leer este documento."
    ),
    "write": (
        "You do not have permission to change this document. / "
        "No tiene permiso para modificar este documento."
    ),
    "submit": (
        "You do not have permission to submit this document. / "
        "No tiene permiso para validar este documento."
    ),
}


def refusal(doctype: str, name, ptype: str):
    """None when the caller may ``ptype`` that one document (see ``may``);
    else its one refusal sentence, the same for a missing document. For the
    functions that answer a refusal instead of raising it."""
    if may(doctype, name, ptype):
        return None
    if not (isinstance(doctype, str) and doctype.strip()):
        return _REFUSALS_NO_DOCTYPE[ptype]  # TASKS-493 A10
    return _REFUSALS[ptype].format(doctype=doctype)


def require(doctype: str, name, ptype: str) -> None:
    """Refuse (403) unless the caller may ``ptype`` that one document."""
    message = refusal(doctype, name, ptype)
    if message:
        refuse(message)


def is_attached_to(file_name, doctype: str, name) -> bool:
    """True only when the File ``file_name`` exists and is attached to
    exactly that document (``attached_to_doctype`` and ``attached_to_name``
    both equal). Any message the read queued is taken out (ruling 3)."""
    if not all(isinstance(v, str) and v for v in (file_name, doctype, name)):
        return False
    shown = _messages_shown()
    try:
        row = frappe.db.get_value(
            "File",
            file_name,
            ["attached_to_doctype", "attached_to_name"],
            as_dict=True,
        )
    except Exception:
        return False
    finally:
        _forget_messages_since(shown)
    if not row:
        return False
    return (
        row.get("attached_to_doctype") == doctype
        and row.get("attached_to_name") == name
    )


def consolidation_scope(user=None):
    """Whose memory notes a consolidation call may cover.

    Returns the user whose notes are consolidated, or None for every user
    (a System Manager who names nobody). Refuses (403) a caller without the
    role, and a caller who is not a System Manager naming another user: the
    call is refused rather than quietly narrowed, so the caller is never
    told "completed" for a run that did not cover what they asked.
    """
    require_agent_role()
    if is_system_manager():
        return user or None
    caller = session_user()
    if caller is None:
        refuse(ROLE_REFUSAL)
    if user and user != caller:
        refuse(OTHER_USER_REFUSAL)
    return caller
