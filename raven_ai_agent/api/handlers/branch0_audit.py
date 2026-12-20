"""TASKS-527: ``auditar rama 0 <pedido o plan>`` / ``audit rama 0 <order or plan>``.

A READ-ONLY chat command: Branch 0 (planning) of the complete test, audited
on stored fields by fixed rules, answered in ONE plain-text Spanish message
built from templates. No model or provider is reached; nothing is inserted,
saved, submitted, cancelled, commented, assigned, enqueued or cached; no plan
is stored (there is nothing to confirm); no whitelisted function.

Rights (TASKS-511 F2 pattern). Every read asks the chat author's own read
right first (``chat_guard.may``: the chat scope's user, else the session
user), DocType by DocType and, for a document, on that document. A refused
read answers "no legible para ti / not readable by you" on the lines of the
checks that needed it; the other checks still answer. Documents of a list the
author may not read are left out without their names (the TASKS-511 census
rule). Comments and Versions of a document are read when the author may read
that document (what Frappe's own form shows a reader of it).

Who may ask: a holder of AI Agent User or System Manager who may read
Production Plan; anyone else gets the standing refusal.

Names: the typed name is taken as typed; it must exist exactly as a Sales
Order or a Production Plan (``frappe.db.exists`` returning that same name):
no resolver, no LIKE, no prefix. An unknown and an unreadable name get the
same bilingual sentence.

Text: no amount of money (no total, rate, price, valuation), and no person:
a user appears only as a role label derived from their roles. No count of
documents the author may not read: such a DocType answers "no legible para
ti" with no number.

A check whose read is refused is not judged: its line goes to the group
"No legible para ti / not readable by you" (never under a grade). An
unreadable GATE is a gap: the state stops before it and the next step says it
could not be checked by this asker and which DocType reader to ask.

C1 (Hugh's ruling, fix round 2) reads the Production Plan's workflow state
(Draft, Awaiting Production, Awaiting Quality, Confirmed, Submitted,
Cancelled), in the field the Workflow names (workflow_state_field); the
confirmation steps are the workflow's own forward transitions (TASKS-538,
ruling 81: one step, Production's, on a site with the one-step workflow;
two on a site that still has Quality's); the confirmers come from the
forward moves of the current round
(Version rows of that field, else the "Workflow" Comments
``frappe.model.workflow.apply_workflow`` adds, then the warehouse field
amb_production_confirmed_by). With no active workflow on Production Plan,
C1 is "not checkable" and R0.6 is not reached.

W7 (Hugh's ruling, grade I): a plan-made order whose product is a component of
another order of the same plan, when its target warehouse carries the hold
flag (Warehouse ``custom_qc_hold``, a permission-level-1 field) and is not
where the consuming order takes that component from (the consuming order's
required-items row for it, ``source_warehouse``, else the order's own Source
Warehouse).

TASKS-528 (Hugh's rulings on REPLY-527): a plan submitted before the
workflow existed passes C1 with "sin confirmación registrada" (I); O2 fails
only a template; an empty packing plan is O5 grade I; W4 is a problem only
when both production_plant_amb and the order's own custom_plant_code are
empty (else an I line names the field the lot number will use); no autonomy
prefix before the first line on any route; C2 (grade P, not a gate): the
plan's rows or switches changed after a confirmation (labels, time, role; no
row values).

TASKS-534 (rulings 76, 77): C2 skips the Submit's own Version row; a C1
confirmer whose role is not the step's is marked "(sin el rol del paso)";
W4 with production_plant_amb set reads that plant record's own id (under
the read right) and fails when it has no leading digits; P5 passes a
consolidated sub-assembly row whose Qty to Order is the sum of its parents'
needs.

Not built (W5 no construido): W5 "the plant fits the product" waits for the
owner's ruling on how an item's form is read (TASKS-527 W5 report). It does
not appear in the answer.

The answer is PLAIN text (fields named by their labels). Only the chat post,
which Raven renders as markdown, goes through ``for_raven``: names escaped and
blank lines so the findings render as a list. API callers get the plain text.
"""

import json
import re

import frappe

from raven_ai_agent.api import agent_role, chat_guard

GRAMMAR = r"(?:auditar|audit) rama 0 (?P<name>\S.*)"

NOT_READABLE = "no legible para ti / not readable by you"
UNKNOWN = (
    "No encuentro un pedido de venta ni un plan de producción llamado «{name}» que puedas leer. / "
    "I find no Sales Order or Production Plan named «{name}» that you may read."
)
# the line limit of one answer (finding lines; the header and the count are extra)
LIMIT = 40
MAX_PLANS = 3

SETTINGS = "AMB Plan Work Order Defaults"
ITEM_PLANT_FIELD = "custom_plant_code1"  # Item "Plant Code" (amb_w_tds fixture)
WO_PLANT_FIELD = "production_plant_amb"  # Work Order "Production Plant AMB" (a site custom field)
PLANT_DOCTYPE = "Production Plant AMB"  # the record production_plant_amb links to (amb_w_tds)
PLANT_ID_FIELD = "production_plant_id"
NO_PLANT_RECORD = "el registro de planta no existe / the plant record does not exist"
NO_PLANT_ID = "el registro de planta no tiene id de planta / the plant record has no plant id"
WO_OWN_PLANT_FIELD = "custom_plant_code"  # Work Order "Plant Code" (spc and rnd fixtures)
ROW_FIELDS = ("plant_code", "production_plant", "item_group", "item_code", "source_warehouse",
              "wip_warehouse", "fg_warehouse", "skip_material_transfer")
PLAN_DEFAULTS_PREFIX = "Work Order plant defaults ("
SCHEDULED = "Scheduled"
LOT = "Batch AMB"

# W5 no construido (see the module docstring): no check, no line.
GRADES = (("D", "defecto de la app"), ("P", "hueco del procedimiento"),
          ("S", "descuido de una persona"), ("I", "información"))
UNREADABLE_GROUP = "No legible para ti / not readable by you"

# C1: the Production Plan workflow (built by the warehouse app, TASKS-528)
WF_DONE = ("Confirmed", "Submitted")
WF_AWAITING = {"Awaiting Production": "Producción", "Awaiting Quality": "Calidad"}
NO_WORKFLOW = ("no verificable: este sitio no tiene el flujo de confirmación / "
               "not checkable: this site has no confirmation workflow")
# an unreadable gate: the DocType named in its next step, and the role label
# that reads it when one fits (otherwise the gate's own role)
UNREAD_DOCTYPE = {"pedidos de venta": "Sales Order", "la tabla AMB Plan Work Order Defaults": SETTINGS}
UNREAD_ROLE = {"Sales Order": "Ventas", SETTINGS: "Sistemas"}
HOLD_FIELD = "custom_qc_hold"  # Warehouse "QC Hold Warehouse" (rnd fixture), permission level 1
HOLD_PERMLEVEL = 1
NO_HOLD_FIELD = ("no verificable: este sitio no tiene la marca de retención en Almacén / "
                 "not checkable: this site has no hold flag on Warehouse")

# the labels of the Work Order fields W6 names (ERPNext 16.17 work_order.json)
FIELD_LABELS = {
    "source_warehouse": "Source Warehouse",
    "wip_warehouse": "Work-in-Progress Warehouse",
    "fg_warehouse": "Target Warehouse",
    "skip_transfer": "Skip Material Transfer",
    "use_multi_level_bom": "Use Multi-Level BOM",
}


def _md(text):
    """Markdown-safe text, so no name renders as emphasis, code, a link, a
    heading or a quote: backslash, _ * ` [ ] ( ) # > backslash-escaped, a
    leading -, + or <digits>. escaped, and ~ written as &#126; (Frappe's
    md_to_html keeps a backslash before ~)."""
    out = re.sub(r"([\\_*`\[\]()#>])", r"\\\1", str(text))
    out = re.sub(r"^(\s*)([-+])", r"\1\\\2", out)
    out = re.sub(r"^(\s*\d+)\.", r"\1\\.", out)
    return out.replace("~", "&#126;")

# role labels, first match wins (rule 5); never a name or an id
ROLE_LABELS = (
    ("Ventas", {"Sales User", "Sales Manager", "Sales Master Manager"}),
    ("Planeación", {"Planeacion", "Planning", "Production Planner"}),
    ("Producción", {"Manufacturing User", "Manufacturing Manager", "Production Manager",
                    "Production User", "Plant Supervisor", "Shop Floor Operator"}),
    ("Calidad", {"Quality Manager", "Quality User", "Quality Inspector", "Quality Engineer",
                 "Lab Technician"}),
    ("Almacén", {"Stock User", "Stock Manager", "Warehouse Manager", "Warehouse User",
                 "Warehouse Operator", "Warehouse Supervisor"}),
    ("Sistemas", {"System Manager"}),
)
OTHER_USER = "otro usuario"

P3_FIELDS = (
    ("ignore_existing_ordered_qty", "Consider Projected Qty in Calculation (RM)"),
    ("skip_available_sub_assembly_item", "Consider Projected Qty in Calculation"),
    ("consider_minimum_order_qty", "Consider Minimum Order Qty"),
    ("include_safety_stock", "Include Safety Stock"),
    ("reserve_stock", "Reserve Stock"),
)

# C2: the plan's tables and switches watched after a confirmation, by label
# (ERPNext 16.17 production_plan.json; sub_assembly_items has no label there)
C2_TABLES = {"po_items": "Assembly Items", "sub_assembly_items": "Sub Assembly Items", "mr_items": "Raw Materials",
             "sales_orders": "Sales Orders", "material_requests": "Material Requests"}
C2_SWITCHES = dict(P3_FIELDS, for_warehouse="For Warehouse", include_non_stock_items="Include Non Stock Items",
                   include_subcontracted_items="Include Subcontracted Items",
                   combine_items="Consolidate Sales Order Items", combine_sub_items="Consolidate Sub Assembly Items",
                   sub_assembly_warehouse="Sub Assembly Warehouse",
                   project="Project", company="Company",  # ruling 79 (TASKS-537)
                   get_items_from="Get Items From")  # SF1 owner ruling (TASKS-537)


def _watched():
    """TASKS-532 (ruling 73): the rows and switches C2 watches, as label
    maps (fields, tables). ONE definition with the warehouse app: its
    ``pp_workflow.WATCHED_FIELDS`` / ``WATCHED_TABLES`` (the set its reset to
    Draft uses) when that app is importable, else this app's copy
    (``C2_SWITCHES`` / ``C2_TABLES``); tests/test_t532_watched_drift.py
    fails when the copy and the warehouse constants differ."""
    try:
        from rnd_warehouse_management.rnd_warehouse_management import pp_workflow

        fields, tables = pp_workflow.WATCHED_FIELDS, pp_workflow.WATCHED_TABLES
        if isinstance(fields, dict) and isinstance(tables, dict):
            return fields, tables
    except Exception:
        pass
    return C2_SWITCHES, C2_TABLES


NO_HISTORY = ("no verificable: el plan de producción no guarda historial de cambios / "
              "not checkable: the production plan keeps no change history")
UNRECORDED = "confirmación sin registro en el flujo"
# the next-state names apply_workflow writes in a "Workflow" Comment, in the actor's language
# (English, and the Spanish shipped by the warehouse app / Frappe)
WF_COMMENT_NAMES = {"Draft": "Draft", "Borrador": "Draft", "Awaiting Production": "Awaiting Production",
                    "En espera de Producción": "Awaiting Production", "Awaiting Quality": "Awaiting Quality",
                    "En espera de Calidad": "Awaiting Quality", "Confirmed": "Confirmed", "Confirmado": "Confirmed"}
# the forward transitions that ARE confirmations: (from, to) -> the awaiting state confirmed
WF_FORWARD = {("Awaiting Production", "Awaiting Quality"): "Awaiting Production",
              ("Awaiting Quality", "Confirmed"): "Awaiting Quality"}
# the states that still carry each confirmation (TASKS-528 round 2d)
WF_CARRIES = {"Awaiting Production": ("Awaiting Quality", "Confirmed", "Submitted"),
              "Awaiting Quality": ("Confirmed", "Submitted")}
NO_EDIT_ROLE = "(sin el rol de edición)"  # TASKS-537: the editor held none of the state's editing roles
NO_STEP_ROLE = "(sin el rol del paso)"  # ruling 76: the confirmer did not hold the step's role
CONFIRMER_FIELD = "amb_production_confirmed_by"  # warehouse app: the Production confirmer, emptied on send-back


# ------------------------------------------------------------------ entry ----

def target(text):
    """The typed name when ``text`` is the whole audit command, else None.
    A leading ``!`` changes nothing (there is nothing to confirm)."""
    _confirmed, command = chat_guard.split_confirm(text)
    m = chat_guard.fullmatch(GRAMMAR, command)
    return m.group("name").strip() if m else None


def answer_if_command(text):
    """The one answer when ``text`` is the audit command, else None."""
    name = target(text)
    if name is None:
        return None
    return answer(name)


FAILED = (
    "La auditoría de la rama 0 no pudo terminar; no se cambió nada. / "
    "The Branch 0 audit could not finish; nothing was changed."
)


def safe_answer(text):
    """``answer_if_command`` for the chat routes: an unexpected error answers
    one fixed sentence (its class goes to the app log only; no Error Log row,
    no exception text in the chat)."""
    try:
        return answer_if_command(text)
    except Exception as exc:
        try:
            from raven_ai_agent.api.app_log import app_logger

            app_logger().warning(f"[Branch0Audit] failed: {type(exc).__name__}")
        except Exception:
            pass
        return FAILED


def _heading_lines():
    return {f"{grade} ({label}):" for grade, label in GRADES} | {f"{UNREADABLE_GROUP}:"}


def for_raven(text):
    """The plain answer made ready for a Raven post with markdown rendering
    (``send_message(markdown=True)`` -> ``frappe.utils.md_to_html``): names
    escaped line by line (a finding keeps its list dash), the fixed group
    headings kept as they are, and a blank line after the first line and
    around each heading so the findings render as a list. API callers get
    the plain text."""
    heads = _heading_lines()
    out = []
    for line in str(text).split("\n"):
        if line in heads:
            out += ["", line, ""]
        elif line.startswith("- "):
            out.append("- " + _md(line[2:]))
        elif line == "":
            out.append("")
        else:
            if out and out[-1] != "":
                out.append("")  # a paragraph after a list (the cut notice, the count) or a second block
            out.append(_md(line))
            if len(out) == 1 or line.startswith("Rama 0 "):
                out.append("")
    text = "\n".join(out)
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text.strip("\n")


def answer(name):
    """The audit of ``name`` (a Sales Order or a Production Plan), as text."""
    refused = _who_may_ask()
    if refused:
        return refused
    doctype = _exact(name)
    if doctype is None:
        return UNKNOWN.format(name=name)
    return Audit(doctype, name).run()


def _who_may_ask():
    user = chat_guard._user()
    if not agent_role.user_may_chat(user):
        return agent_role.CHAT_REFUSAL
    if not chat_guard.may("Production Plan", "read"):
        return chat_guard.sentence("Production Plan", "read")
    return None


def _exact(name):
    """"Sales Order" or "Production Plan" when that exact name exists and the
    author may read it; else None (missing and refused alike)."""
    for doctype in ("Sales Order", "Production Plan"):
        try:
            found = frappe.db.exists(doctype, name)
        except Exception:
            found = None
        if found == name:
            return doctype if chat_guard.may(doctype, "read", name) else None
    return None


# ---------------------------------------------------------------- helpers ----

def role_label(user):
    """The role label of ``user`` (rule 5), never the user itself."""
    roles = _roles(user)
    for label, names in ROLE_LABELS:
        if roles & names:
            return label
    return OTHER_USER


def _mint_digit(value):
    """The plant digit the lot minter takes from a Work Order's own Plant Code
    (amb_w_spc batch_amb: ``get_plant_code_for_batch`` returns the value when
    it is set, then the mint keeps ``re.match(r"\\d+", str(value))``, else "1"),
    or None when that rule would fall to Mix's "1" because the value has no
    leading digits (a word such as "Dry", blank, spaces). Mirrored here, not
    imported: the lot app is not a dependency."""
    if not value:
        return None
    m = re.match(r"\d+", str(value))
    return m.group() if m else None


def _exists(doctype, name):
    """The record exists (``frappe.db.exists``; MariaDB compares names
    without case). A failing lookup counts as existing, so it gives "no
    legible", never a false "no existe"."""
    try:
        return bool(frappe.db.exists(doctype, name))
    except Exception:
        return True


def _plant_digit(plant_id):
    """The digit the lot minter takes from a Production Plant AMB record
    (batch_amb ``get_plant_code_for_batch``: ``str(plant.production_plant_id)``
    only when the id is truthy, then the mint's ``re.match(r"\\d+", ...)``,
    else "1"), or None when the id is empty or has no leading digits (ruling
    77: a problem, never Mix's "1" by accident)."""
    if not plant_id:
        return None
    return _mint_digit(str(plant_id))


def _version_data(v):
    """A Version row's ``data`` as a dict ({} when it does not parse: no step, no edit). TASKS-548 item 7: a row nested
    too deeply for the decoder (about 200,000 levels; Python 3.14 raises RecursionError, "Stack overflow ... while
    decoding") is unreadable like any other, so the audit answers instead of failing whole."""
    try:
        data = json.loads(_g(v, "data") or "{}")
    except (TypeError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _label_of_role(role):
    """The label of one role name (never a user), or None."""
    for label, names in ROLE_LABELS:
        if role in names:
            return label
    return None


def _roles(user):
    if not (isinstance(user, str) and user):
        return set()
    try:
        roles = frappe.get_roles(user)
    except Exception:
        return set()
    return {r for r in roles if isinstance(r, str)} if isinstance(roles, (list, tuple, set, frozenset)) else set()


def _f(value):
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _q(value):
    """A quantity as text (never money)."""
    v = _f(value)
    return str(int(v)) if v == int(v) else f"{v:g}"


def _rows(doc, table):
    return list(doc.get(table) or []) if doc is not None else []


def _g(row, field):
    if isinstance(row, dict):
        return row.get(field)
    getter = getattr(row, "get", None)
    if callable(getter):
        try:
            return getter(field)
        except Exception:
            pass
    return getattr(row, field, None)


def _all(doctype, **kw):
    try:
        return list(frappe.get_all(doctype, **kw) or [])
    except Exception:
        return []


def _value(doctype, name, fields):
    """``frappe.db.get_value`` as a dict ({} when there is none)."""
    try:
        out = frappe.db.get_value(doctype, name, list(fields), as_dict=True)
    except Exception:
        return {}
    if out is None:
        return {}
    if isinstance(out, dict):
        return out
    return {f: getattr(out, f, None) for f in fields}


def _half_unit():
    """Half a unit of Production Plan Sub Assembly Item ``qty``'s precision
    (ERPNext rounds each occurrence to it: production_plan.py:1924, :1964),
    plus a little for float sums; precision 3 when it cannot be read."""
    try:
        p = frappe.get_precision("Production Plan Sub Assembly Item", "qty")
    except Exception:
        p = None
    if isinstance(p, bool) or not isinstance(p, int) or not 0 <= p <= 9:
        p = 3
    return 0.5 * 10 ** -p + 1e-9


def _states_at(datas, field, now):
    """The workflow state each Version row was saved in (a list, one per
    row in ``datas``, oldest first): the old value of its own move of
    ``field`` when it has one (the warehouse reset saves the edit and the
    move to Draft in one row), else the state after the latest move before
    it; before the first move, that move's old value; with no move at all,
    the document's state ``now``."""
    moves = [next((c for c in d.get("changed") or [] if isinstance(c, (list, tuple)) and len(c) > 2
                   and c[0] == field), None) for d in datas]
    first = next((m for m in moves if m), None)
    cur = first[1] if first else now
    out = []
    for m in moves:
        if m:
            out.append(m[1])
            cur = m[2]
        else:
            out.append(cur)
    return out


def _edit_roles(workflow, state):
    """The workflow's editing roles of ``state`` (Workflow Document State
    ``allow_edit``, in their order), read straight on the table as C1 reads
    the Workflow (no framework cache); [] when none can be read."""
    if not (workflow and state):
        return []
    rows = _all("Workflow Document State", filters={"parent": workflow, "parenttype": "Workflow", "state": state},
                fields=["allow_edit", "idx"], order_by="idx asc")
    return [r for r in (_g(row, "allow_edit") for row in rows) if isinstance(r, str) and r]


def _editor_label(user, roles):
    """TASKS-537: an editor's label by the first editing role of the state
    the user holds (one with a label); else role_label, marked NO_EDIT_ROLE
    when the state's editing roles were read and the user holds none."""
    held = _roles(user)
    for role in roles or ():
        if role in held and _label_of_role(role):
            return _label_of_role(role)
    if roles and not held.intersection(roles):
        return f"{role_label(user)} {NO_EDIT_ROLE}"
    return role_label(user)


# TASKS-544 item 7 (ruling 94): the warehouse app's pp_workflow.ENABLE_REFERENCE, which record_move writes whole into
# every Version row of a move `enable` made by UPDATE (tests/test_t544_enable_marker.py fails when the two differ)
ENABLE_REFERENCE = {"doctype": "Workflow", "docname": "Production Plan Confirmation", "label": "enable"}


def _by_enable(data):
    """TASKS-541 item 4: the Version row the warehouse app's `enable` inserts for a move it made by UPDATE
    (rnd pp_workflow.record_move: ``updater_reference`` = ENABLE_REFERENCE). A move only: its owner (who ran enable)
    is never a confirmer, requester or editor. TASKS-544 (ruling 94): all three of ENABLE_REFERENCE's values must
    match (doctype "Workflow", docname "Production Plan Confirmation", label "enable"); other keys are ignored."""
    ref = data.get("updater_reference")
    return isinstance(ref, dict) and all(ref.get(k) == v for k, v in ENABLE_REFERENCE.items())


def _watched_labels(data, field, switches, tables):
    """The watched switches and tables a Version row's data changed, as their labels in definition order (the state
    field itself never counts)."""
    labels = []
    for change in data.get("changed") or []:
        if isinstance(change, (list, tuple)) and change and change[0] in switches and change[0] != field:
            labels.append(switches[change[0]])
    for key in ("added", "removed", "row_changed"):
        for change in data.get(key) or []:
            if isinstance(change, (list, tuple)) and change and change[0] in tables:
                labels.append(tables[change[0]])
    order = list(switches.values()) + list(tables.values())
    return sorted(set(labels), key=order.index)


# TASKS-541 (ruling 84): the C1 I line of a Confirmed (or later) plan whose Production confirmer also made the
# latest request of the round, or the latest watched change before the confirmation (roles only, never a name)
ONE_PERSON = "la confirmación de Producción la dio la misma persona que {what}: el plan no tuvo dos personas"
ONE_PERSON_REQUEST = "pidió la confirmación"
ONE_PERSON_EDIT = "hizo el último cambio vigilado del plan antes de confirmarlo"


def _is_submit(data, field):
    """The Version row of a Submit: its change moves the state field to
    Submitted, or docstatus 0 -> 1. C2 skips it (TASKS-534): Frappe writes it
    after on_submit (document.py run_post_save_methods: on_submit, then
    save_version), so it carries ERPNext's own on_submit writes
    (add_reference_to_raw_materials sets mr_items.sub_assembly_item_reference,
    a Raw Materials row_changed); the workflow's Submit (apply_workflow)
    reloads the plan from the database first, so it carries no edit."""
    for change in data.get("changed") or []:
        if isinstance(change, (list, tuple)) and len(change) > 2:
            if change[0] == field and change[2] == "Submitted":
                return True
            if change[0] == "docstatus" and str(change[1]) == "0" and str(change[2]) == "1":
                return True
    return False


class _Flow:
    """TASKS-538 (ruling 81): the confirmation steps as the active workflow's
    own Workflow Transition rows name them, read straight on the table as C1
    reads the Workflow (no framework cache).
    - ``forward``: {(from, to): the awaiting state confirmed}: a transition
      out of an awaiting state (WF_AWAITING) to a state that is not Draft or
      Cancelled. Two-step: Awaiting Production -> Awaiting Quality and
      Awaiting Quality -> Confirmed; one-step: Awaiting Production ->
      Confirmed. A move from a step into an awaiting state the workflow no
      longer has (Awaiting Quality after ruling 81) still counts as that
      step's confirmation: it was one when it was made.
    - ``steps``: the awaiting states that have a forward transition, in
      WF_AWAITING's order; the only confirmations C1 names.
    - ``carries``: {step: the states that still carry its confirmation}.
    - ``roles``: {step: [allowed role, ...]} in the rows' order.
    With no transition read: today's two-step flow (WF_FORWARD, WF_CARRIES),
    no roles."""

    def __init__(self, workflow):
        rows = _all("Workflow Transition", filters={"parent": workflow, "parenttype": "Workflow"},
                    fields=["state", "next_state", "allowed", "idx"], order_by="idx asc") if workflow else []
        forward, roles = {}, {}
        for row in rows:
            frm, to, role = _g(row, "state"), _g(row, "next_state"), _g(row, "allowed")
            if frm in WF_AWAITING and to and to not in ("Draft", "Cancelled", frm):
                forward[(frm, to)] = frm
                if isinstance(role, str) and role and role not in roles.setdefault(frm, []):
                    roles[frm].append(role)
        if not forward:
            self.forward, self.carries, self.roles = dict(WF_FORWARD), dict(WF_CARRIES), {}
            self.steps = tuple(WF_AWAITING)
            return
        self.steps = tuple(st for st in WF_AWAITING if st in roles or st in forward.values())
        for gone in (st for st in WF_AWAITING if st not in self.steps):
            for step in self.steps:
                forward.setdefault((step, gone), step)
        self.forward, self.roles = forward, roles
        self.carries = {step: tuple(sorted(self._after(step, set()))) for step in self.steps}

    def _after(self, state, seen):
        out = set()
        for (frm, to), _st in self.forward.items():
            if frm == state and to not in seen:
                seen.add(to)
                out.add(to)
                if to in WF_AWAITING:
                    out |= self._after(to, seen)
        if "Confirmed" in out:
            out.add("Submitted")
        return out


def _step_label(user, allowed):
    """The label of the step's allowed role the user holds; else role_label,
    marked NO_STEP_ROLE when the step's roles were read and the user holds
    none of them (ruling 76: a record from before, or a direct write)."""
    held = _roles(user)
    for role in allowed or ():
        if role in held and _label_of_role(role):
            return _label_of_role(role)
    if allowed and not held.intersection(allowed):
        return f"{role_label(user)} {NO_STEP_ROLE}"
    return role_label(user)


class _Unread:
    """A gate that could not be read: false (a gap), with the check id."""

    def __init__(self, cid):
        self.cid = cid

    def __bool__(self):
        return False


class Finding:
    __slots__ = ("cid", "grade", "doc", "text", "first")

    def __init__(self, cid, grade, doc, text, first=False):
        self.cid, self.grade, self.doc, self.text, self.first = cid, grade, doc, text, first

    def line(self):
        return f"- {self.cid} {self.doc}: {self.text}"


# ------------------------------------------------------------------ audit ----

class Audit:
    """One run of the command. ``findings`` are the lines that are not OK;
    ``ok`` counts the checks that passed (one per check and document);
    ``state`` maps a check id to True (all passed), False (a line) or None
    (not run)."""

    def __init__(self, doctype, name):
        self.doctype, self.name = doctype, name

    # -- reads (the author's rights first) --
    def may(self, doctype, name=None):
        return chat_guard.may(doctype, "read", name)

    def doc(self, doctype, name):
        if not name:
            return None
        return chat_guard.read_or_none(doctype, name)

    # -- run --
    def run(self):
        # the demand is the plan's OWN orders (Hugh's ruling "the demand"); a
        # typed Sales Order finds the plan(s) naming it, then their own orders
        if self.doctype == "Production Plan":
            plans = [self.name]
        else:
            plans = self._plans_naming([self.name])
        if not plans:
            return self._block(None, [self.name])
        shown = plans[:MAX_PLANS]
        blocks = [self._block(p, self._plan_orders(self.doc("Production Plan", p))) for p in shown]
        if len(plans) > len(shown):
            blocks.append(f"(otros {len(plans) - len(shown)} planes no auditados en este mensaje; "
                          f"audítalos por su nombre)")
        return "\n\n".join(blocks)

    def _block(self, plan_name, orders):
        demand = self._demand(orders)
        r = _Run(self, plan_name, demand)
        r.strays = self._strays(demand)
        r.check_all()
        return r.render()

    # -- the demand --
    def _plan_orders(self, plan):
        out = []
        for table in ("sales_orders", "po_items", "prod_plan_references"):
            for row in _rows(plan, table):
                so = _g(row, "sales_order")
                if so and so not in out:
                    out.append(so)
        return out

    def _plans_naming(self, orders):
        """Readable, not cancelled Production Plans that name any of ``orders``,
        newest first."""
        found = []
        for child in ("Production Plan Sales Order", "Production Plan Item", "Production Plan Item Reference"):
            for row in _all(child, filters={"sales_order": ["in", list(orders)], "parenttype": "Production Plan"},
                            fields=["parent"]):
                p = _g(row, "parent")
                if p and p not in found:
                    found.append(p)
        out = []
        for p in found:
            if not self.may("Production Plan", p):
                continue  # left out without its name (census rule)
            v = _value("Production Plan", p, ["docstatus", "creation"])
            if v.get("docstatus") == 2:
                continue
            out.append((str(v.get("creation") or ""), p))
        return [p for _c, p in sorted(out, reverse=True)]

    def _demand(self, orders):
        """The orders of the demand: the plan's own ``orders`` the author may
        read. {name: Sales Order document}."""
        docs = {}
        self.blind_orders = []  # named orders the author may not read (no name shown, no count)
        self.missing_orders = []  # named orders that do not exist (the name is the plan's own row)
        for so in orders:
            d = self.doc("Sales Order", so)
            if d is not None:
                docs[so] = d  # every own order stays, a cancelled one too (O1 "pedido cancelado")
            elif not frappe.db.exists("Sales Order", so):
                self.missing_orders.append(so)  # an existence check, not a read of the order
            else:
                self.blind_orders.append(so)
        return docs

    def _strays(self, docs):
        """O7, the wide look (grade I): every other readable, not cancelled
        Sales Order with the same customer, item and delivery date as one of
        the demand's orders and not in it. [(name, own order, document)];
        unreadable ones are neither named nor counted."""
        keys = {}
        for so, d in docs.items():
            for it in _rows(d, "items"):
                key = (d.get("customer"), _g(it, "item_code"), str(_g(it, "delivery_date") or d.get("delivery_date") or ""))
                keys.setdefault(key, so)
        items = sorted({k[1] for k in keys if k[1]})
        out = {}
        if items:
            for row in _all("Sales Order Item", filters={"item_code": ["in", items], "docstatus": ["!=", 2],
                                                           "parenttype": "Sales Order"},
                            fields=["parent", "item_code", "delivery_date"]):
                parent = _g(row, "parent")
                if not parent or parent in docs:
                    continue
                if not self.may("Sales Order", parent):
                    continue
                customer = _value("Sales Order", parent, ["customer"]).get("customer")
                own = keys.get((customer, _g(row, "item_code"), str(_g(row, "delivery_date") or "")))
                if own and parent not in out:
                    d = self.doc("Sales Order", parent)
                    if d is not None and d.get("docstatus") != 2:
                        out[parent] = (own, d)
        return [(so, own, d) for so, (own, d) in sorted(out.items())]


class _Run:
    """The checks of one plan (or of the orders alone when no plan names them)."""

    def __init__(self, audit, plan_name, demand):
        self.a = audit
        self.plan_name = plan_name
        self.demand = demand
        self.plan = audit.doc("Production Plan", plan_name) if plan_name else None
        self.findings = []
        self.ok = 0
        self.state = {}
        self.work_orders = []  # readable Work Order documents of the plan
        self.wo_unreadable = 0
        self.wo_count = 0
        self.sub_expected = None  # P6: the items the chain should have rows for (None: not known)
        self.settings_rows = None  # W6/W8: rows of the settings table; None when not readable
        self.settings_why = ""
        self.unread_dt = {}  # check -> the DocType its refused read was on
        self.c1_step = None  # (step, role) when C1 stops the state
        self.one_person = []  # TASKS-541 (ruling 84): the C1 I lines of a confirmer who also requested or edited
        self.strays = []  # O7: [(order, own order, document)]

    # -- recording --
    def bad(self, cid, grade, doc, text, first=False):
        self.findings.append(Finding(cid, grade, doc, text, first))
        self.state[cid] = False

    def good(self, cid):
        self.ok += 1
        self.state.setdefault(cid, True)

    def unreadable(self, cid, grade, doc, what=""):
        """A check whose read is refused: not judged, filed under the
        unreadable group (``grade`` is kept for the record only). A gate
        that could not be read is a gap: it stops the state."""
        self.findings.append(Finding(cid, "U", doc, f"{what}: {NOT_READABLE}" if what else NOT_READABLE))
        self.unread_dt.setdefault(cid, UNREAD_DOCTYPE.get(what, what) or "")
        if self.state.get(cid) is not False:
            self.state[cid] = "U"

    def info(self, cid, doc, text):
        """An information line about a check that passed (does not fail it)."""
        self.findings.append(Finding(cid, "I", doc, text))

    def passed(self, *cids):
        """True when every check passed; an ``_Unread`` (false) when none
        failed but one could not be read; else False."""
        if any(self.state.get(c) is not True and self.state.get(c) != "U" for c in cids):
            return False
        for c in cids:
            if self.state.get(c) == "U":
                return _Unread(c)
        return True

    # -- all checks --
    def check_all(self):
        self.check_orders()
        self.check_strays()
        if self.plan is not None:
            self.check_plan()
            self.check_confirmations()
            self.check_orders_made()
        elif self.plan_name:
            self.unreadable("P1", "S", self.plan_name, "Production Plan")
        self.check_around()

    # ------------------------------------------------------------ orders ----
    def check_orders(self):
        a = self.a
        subject = self.plan_name or a.name
        if getattr(a, "blind_orders", None):
            for cid, grade in (("O1", "S"), ("O2", "S"), ("O3", "I"), ("O4", "I"), ("O5", "P"), ("O6", "P")):
                self.unreadable(cid, grade, subject, "pedidos de venta")
        elif not self.demand and self.plan_name and not getattr(a, "missing_orders", None):
            self.bad("O1", "S", subject, "el plan no nombra ningún pedido de venta")
        for so in getattr(a, "missing_orders", None) or []:
            self.bad("O1", "S", so, "el plan nombra un pedido que no existe")
        item_ok = a.may("Item")
        named = self._named_by_plans()
        groups = {}
        for so, d in self.demand.items():
            # O1
            ds = d.get("docstatus")
            if ds == 1:
                self.good("O1")
            elif ds == 2:
                self.bad("O1", "S", so, "pedido cancelado")
            else:
                self.bad("O1", "S", so, "borrador, falta Submit")
            # O2
            for it in _rows(d, "items"):
                code = _g(it, "item_code")
                if not item_ok:
                    self.unreadable("O2", "S", so, "Item")
                    break
                v = _value("Item", code, ["variant_of", "has_variants"])
                # TASKS-528 ruling: only a template fails; a variant or a plain item passes
                if v.get("has_variants"):
                    self.bad("O2", "S", so, f"el artículo {code} es una plantilla, no una variante")
                else:
                    self.good("O2")
                key = (d.get("customer"), code, str(_g(it, "delivery_date") or d.get("delivery_date") or ""))
                groups.setdefault(key, set()).add(so)
            # O4
            if not (d.get("po_no") or "").strip():
                self.bad("O4", "I", so, "orden de compra del cliente vacía")
            else:
                self.good("O4")
            # O5
            self._o5(so, d)
            # O6
            if so in named:
                self.good("O6")
            else:
                self.bad("O6", "P", so, "ningún plan de producción legible para ti nombra este pedido")
        # O3
        for (_customer, code, date), sos in sorted(groups.items(), key=lambda kv: (str(kv[0][1]), kv[0][2])):
            if len(sos) > 1:
                self.bad("O3", "I", code, f"{len(sos)} pedidos del mismo cliente, artículo y entrega {date}: "
                                          + ", ".join(sorted(sos)))
            else:
                self.good("O3")

    def _o5(self, so, d):
        plan = _rows(d, "custom_pack_plan")
        items = _rows(d, "items")
        if not plan:
            self.bad("O5", "I", so, "sin renglones de plan de empaque")  # TASKS-528 ruling: grade I
            return
        sums = {}
        for row in plan:
            key = _g(row, "so_item_row") or (_g(items[0], "name") if len(items) == 1 else None)
            sums[key] = sums.get(key, 0.0) + _f(_g(row, "group_net_kg"))
        wrong = []
        for it in items:
            total = sums.get(_g(it, "name"))
            if total is None or abs(total - _f(_g(it, "qty"))) > 0.001:
                wrong.append(f"renglón {_g(it, 'idx') or '?'} pide {_q(_g(it, 'qty'))} kg, el plan de empaque suma "
                             f"{_q(total or 0)} kg")
        if wrong:
            self.bad("O5", "S", so, "; ".join(wrong))
        else:
            self.good("O5")

    def check_strays(self):
        """O7 (grade I, a warning): never a gate, never fails P1."""
        if not self.strays:
            self.good("O7")
        where = "el plan" if self.plan_name else "la auditoría"
        for so, own, d in self.strays:
            state = "Draft" if d.get("docstatus") == 0 else (d.get("status") or "Submitted")
            self.bad("O7", "I", so, f"mismo cliente, artículo y fecha de entrega que {own}, y no está en {where} "
                                    f"(estado {state})")

    def _named_by_plans(self):
        """The orders of the demand that a readable, not cancelled plan names."""
        named = set()
        for p in self.a._plans_naming(list(self.demand)):
            doc = self.plan if p == self.plan_name else self.a.doc("Production Plan", p)
            named.update(self.a._plan_orders(doc))
        return named

    # -------------------------------------------------------------- plan ----
    def check_plan(self):
        a, plan, pn = self.a, self.plan, self.plan_name
        po = _rows(plan, "po_items")
        sub = _rows(plan, "sub_assembly_items")
        # P1
        names = set(a._plan_orders(plan))
        missing = sorted(so for so in self.demand if so not in names)
        planned = {}
        for row in po:
            planned[_g(row, "item_code")] = planned.get(_g(row, "item_code"), 0.0) + _f(_g(row, "planned_qty"))
        ordered = {}
        for so, d in self.demand.items():
            if so not in names:
                continue
            for it in _rows(d, "items"):
                code = _g(it, "item_code")
                if code in planned:
                    ordered[code] = ordered.get(code, 0.0) + _f(_g(it, "stock_qty") or _g(it, "qty"))
        p1 = []
        if missing:
            p1.append("no nombra " + ", ".join(missing))
        for code in sorted(planned):
            if abs(planned[code] - ordered.get(code, 0.0)) > 0.001:
                p1.append(f"{code}: planeado {_q(planned[code])}, pedidos {_q(ordered.get(code, 0.0))}")
        if not po:
            self.state["ASSEMBLY"] = False
        else:
            self.state["ASSEMBLY"] = True
        if getattr(a, "blind_orders", None):
            self.unreadable("P1", "S", pn, "pedidos de venta")  # not judged on the orders it cannot read
        elif p1:
            self.bad("P1", "S", pn, "; ".join(p1))
        else:
            self.good("P1")
        # P2
        bom_ok, item_ok = a.may("BOM"), a.may("Item")
        for row in po:
            code, bom = _g(row, "item_code"), _g(row, "bom_no")
            if not (bom_ok and item_ok):
                self.unreadable("P2", "S", pn, "BOM")
                break
            default = _value("Item", code, ["default_bom"]).get("default_bom")
            b = _value("BOM", bom, ["is_active", "is_default", "docstatus"]) if bom and a.may("BOM", bom) else None
            if b is None and bom:
                self.unreadable("P2", "S", bom, "BOM")
                continue
            why = []
            if not bom:
                why.append("sin BOM")
            else:
                if bom != default:
                    why.append(f"{bom} no es la BOM por defecto del artículo {code}")
                if not b.get("is_active"):
                    why.append(f"{bom} no está activa")
                if b.get("docstatus") != 1:
                    why.append(f"{bom} no está validada")
            if why:
                self.bad("P2", "S", pn, "; ".join(why))
            else:
                self.good("P2")
        if not po:
            self.state.setdefault("P2", None)
        # P3
        on = [f"{label} = {plan.get(field)}" for field, label in P3_FIELDS if plan.get(field)]
        if on:
            self.bad("P3", "P", pn, "activadas: " + "; ".join(on))
        else:
            self.good("P3")
        # P4
        if len(po) > 1:
            self.bad("P4", "P", pn, f"{len(po)} renglones de artículo terminado: {len(po)} órdenes Mix")
        else:
            self.good("P4")
        # P5
        needs = {}
        for row in sub:
            why = []
            if _g(row, "type_of_manufacturing") != "In House":
                why.append(f"tipo {_g(row, 'type_of_manufacturing') or '-'}, no In House")
            if not _g(row, "bom_no"):
                why.append("sin BOM")
            if abs(_f(_g(row, "qty")) - _f(_g(row, "required_qty"))) > 0.001:
                # TASKS-534: with Consolidate Sub Assembly Items ERPNext sums Qty to Order over every parent's
                # need and keeps the first need as Required Qty: the row passes when it is that sum
                need = self._consolidated_need(row, po, sub, needs) if plan.get("combine_sub_items") else False
                if need is None and not why:
                    self.unreadable("P5", "S", pn, "BOM")
                    continue
                if need is None or need is False or abs(_f(_g(row, "qty")) - need[0]) > _half_unit() * max(need[1], 1):
                    why.append(f"a ordenar {_q(_g(row, 'qty'))}, requerido {_q(_g(row, 'required_qty'))}")
            if why:
                self.bad("P5", "S", pn, f"sub-ensamble {_g(row, 'production_item')} (renglón {_g(row, 'idx') or '?'}): "
                                        + "; ".join(why))
            else:
                self.good("P5")
        # P6
        self._p6(po, sub)
        # P7
        by_item = {}
        for row in sub:
            by_item.setdefault(_g(row, "production_item"), []).append(row)
        for code, rows in sorted(by_item.items(), key=lambda kv: str(kv[0])):
            if len(rows) > 1:
                keys = {(_g(r, "fg_warehouse"), _g(r, "bom_no"), _g(r, "type_of_manufacturing")) for r in rows}
                self.bad("P7", "I", pn, f"{code} en {len(rows)} renglones de sub-ensamble: con «Consolidate Sub "
                                        f"Assembly Items» {len(keys)} orden(es), sin ella {len(rows)}")
            else:
                self.good("P7")
        # P8
        if plan.get("for_warehouse"):
            self.good("P8")
        else:
            self.bad("P8", "I", pn, "For Warehouse vacío")
        manufacture = sorted({_g(r, "item_code") for r in _rows(plan, "mr_items")
                              if _g(r, "material_request_type") == "Manufacture"})
        if manufacture:
            self.bad("P8", "I", pn, "materias primas de tipo Manufacture: " + ", ".join(manufacture))
        # P9
        for row in po:
            if _g(row, "sales_order"):
                self.good("P9")
            else:
                self.bad("P9", "I", pn, f"el renglón de ensamble {_g(row, 'item_code')} no tiene pedido de venta")

    def _consolidated_need(self, row, po, sub, cache):
        """(sum, occurrences) of the need of ``row``'s (item, BOM) over the
        whole plan, as ERPNext 16.17.0 makes the occurrences that
        combine_subassembly_items adds up (production_plan.py:1176
        ``existing_row.qty += flt(row.qty)``); None when a BOM on the way
        cannot be read under the asker's read right. The tree is walked once
        per plan (``cache``) by ``_sub_assembly_needs``. ``sub`` is unused:
        the need comes from the Assembly Items and the BOMs, top down."""
        if "needs" not in cache:
            cache["needs"] = self._sub_assembly_needs(po)
        needs = cache["needs"]
        if needs is None:
            return None
        return needs.get((_g(row, "production_item"), _g(row, "bom_no")), (0.0, 0))

    def _sub_assembly_needs(self, po):
        """{(item, BOM): (unrounded sum, occurrences)} mirroring ERPNext
        16.17.0 production_plan.py:
        - get_sub_assembly_items (method) :1051-1083: for each Assembly Items
          row, its ``planned_qty`` (:1078, not pending_qty), skipping a BOM
          with Track Semi Finished Goods (:1061-1068);
        - get_sub_assembly_items (function) :1912-1990 over bom.py
          get_children :1545-1583: per BOM Item line with a BOM (``bom_no
          as value``, expandable :1580), need = stock_qty / the parent BOM's
          quantity (:1579) * the parent's UNROUNDED need (:1928); a row is
          made only when the line is not a phantom (:1947), and the walk goes
          on into the line's own BOM either way (:1974-1985), with the
          unrounded need. Each row's Qty to Order is the need rounded to the
          field's precision (:1924, :1964, :1118).
        BOMs (phantoms included) are read with the asker's read right."""
        if not self.a.may("BOM"):
            return None
        boms = {}

        def bom(name):
            if name not in boms:
                doc = self.a.doc("BOM", name)
                boms[name] = None if doc is None else (
                    doc, _f(_g(doc, "quantity")) or 1.0,
                    [(_g(it, "item_code"), _g(it, "bom_no"), _f(_g(it, "stock_qty")), _g(it, "is_phantom_item"))
                     for it in _rows(doc, "items")])
            return boms[name]

        needs = {}

        def walk(name, to_produce, depth):
            b = bom(name)
            if b is None:
                return False
            _doc, quantity, lines = b
            for code, child_bom, stock_qty, phantom in lines:
                if not child_bom or depth > 20:  # not expandable (bom.py:1580); a cycle cannot validate in ERPNext
                    continue
                need = stock_qty / quantity * to_produce
                if not phantom:
                    total, n = needs.get((code, child_bom), (0.0, 0))
                    needs[(code, child_bom)] = (total + need, n + 1)
                if not walk(child_bom, need, depth + 1):
                    return False
            return True

        for r in po:
            top = _g(r, "bom_no")
            if not top:
                continue
            b = bom(top)
            if b is None:
                return None
            if _g(b[0], "track_semi_finished_goods"):
                continue
            if not walk(top, _f(_g(r, "planned_qty")), 0):
                return None
        return needs

    def _p6(self, po, sub):
        a, pn = self.a, self.plan_name
        if not (a.may("BOM") and a.may("Item")):
            self.unreadable("P6", "I", pn, "BOM")
            return
        expected, manufacture, unreadable = set(), set(), set()
        seen = set()

        def explode(bom, depth):
            if not bom or bom in seen or depth > 10:
                return
            seen.add(bom)
            doc = a.doc("BOM", bom)
            if doc is None:
                unreadable.add(bom)
                return
            for it in _rows(doc, "items"):
                code = _g(it, "item_code")
                if _g(it, "is_phantom_item"):
                    # TASKS-537: ERPNext makes no row for a phantom but walks its BOM (the line's own BOM, as P5:
                    # production_plan.py:1947 and :1974-1985), so its components are expected, not the phantom
                    explode(_g(it, "bom_no"), depth + 1)
                    continue
                v = _value("Item", code, ["default_bom", "default_material_request_type"])
                if v.get("default_bom"):
                    expected.add(code)
                    explode(v.get("default_bom"), depth + 1)
                elif v.get("default_material_request_type") == "Manufacture":
                    manufacture.add(code)

        for row in po:
            explode(_g(row, "bom_no"), 0)
        if unreadable:
            self.unreadable("P6", "I", pn, "BOM")
            return
        self.sub_expected = expected
        have = {_g(r, "production_item") for r in sub}
        missing = sorted(expected - have)
        if missing:
            self.bad("P6", "I", pn, "cadena incompleta, sin renglón: " + ", ".join(missing))
        if manufacture:
            self.bad("P6", "I", pn, "sin BOM pero de tipo Manufacture: " + ", ".join(sorted(manufacture)))
        if not missing and not manufacture:
            self.good("P6")

    # ----------------------------------------------------- confirmations ----
    def check_confirmations(self):
        """C1: the Production Plan's workflow state (Hugh's ruling). The active
        workflow is the active Workflow on Production Plan (no framework cache)."""
        pn, plan = self.plan_name, self.plan
        # the lookup of frappe.model.workflow.get_workflow_name, made straight
        # on the table, so no framework cache key is written (rule 1)
        wf = _value("Workflow", {"document_type": "Production Plan", "is_active": 1},
                    ["name", "workflow_state_field", "creation"])
        workflow = wf.get("name")
        if not workflow:
            self.bad("C1", "P", pn, NO_WORKFLOW)
            self.c1_step = ("instalar el flujo de confirmación del plan de producción (C1)", "Sistemas")
            return
        field = wf.get("workflow_state_field") or "workflow_state"
        state = plan.get(field) or ""
        took = self._confirmations(pn, field, workflow)
        self._c2(pn, took, field, workflow)
        if not state and plan.get("docstatus") == 1:
            state = "Submitted"  # no state stored on a submitted plan
        if state in WF_DONE:
            confirmed = [f"{WF_AWAITING[st]} por {took[st][0]}" for st in self.flow.steps if st in took]
            if confirmed:
                self.good("C1")
                self.info("C1", pn, "confirmado en el flujo: " + "; ".join(confirmed))
                for text in self.one_person:  # TASKS-541 (ruling 84)
                    self.info("C1", pn, text)
            elif state == "Submitted" and self._before_workflow(plan, wf):
                # TASKS-528 ruling: a plan from before the workflow: passes, with this note
                self.good("C1")
                self.info("C1", pn, "sin confirmación registrada (plan enviado antes del flujo de confirmación)")
            else:
                self.bad("C1", "P", pn, UNRECORDED)
                self.c1_step = ("revisar cómo llegó el plan a su estado sin confirmaciones en el flujo (C1)",
                                "Planeación")
            return
        if state in WF_AWAITING and state not in self.flow.steps:
            # TASKS-538: a state the workflow no longer has (Awaiting Quality after ruling 81, before `enable` moved
            # the plan): no step is missing, the plan must be moved by the warehouse app's enable
            self.bad("C1", "P", pn, f"el plan está en un estado que su flujo ya no tiene (estado {state})")
            self.c1_step = ("volver a activar el flujo de confirmación del plan (enable) (C1)", "Sistemas")
            return
        if state in WF_AWAITING:
            role = WF_AWAITING[state]
            self.bad("C1", "P", pn, f"falta la confirmación de {role}")
            self.c1_step = (f"confirmar el plan en su flujo (C1, estado {state})", role)
            return
        self.bad("C1", "P", pn, f"el plan no está confirmado (estado {state or '-'})")
        steps = " y ".join(WF_AWAITING[st] for st in self.flow.steps)
        self.c1_step = (f"enviar el plan a confirmación de {steps} en su flujo (C1)", "Planeación")

    @staticmethod
    def _plan_keeps_history():
        """Production Plan's meta has Track Changes on (Frappe writes Version
        rows only then: document.py save_version)."""
        try:
            return bool(frappe.get_meta("Production Plan").track_changes)
        except Exception:
            return False

    @staticmethod
    def _before_workflow(plan, wf):
        """The plan was created before (or with) the Workflow record:
        ``plan.creation <= Workflow.creation``. Not ``modified``: ERPNext's
        Production Plan.set_status writes status with update_modified on
        (Work Orders, Material Requests, close, reopen, produced qty), so an
        old plan's modified moves past the workflow; a plan created after it
        reaches Submitted only through it (or with it switched off)."""
        made, born = str(wf.get("creation") or ""), str(plan.get("creation") or "")
        return bool(made and born and born <= made)

    def _confirmations(self, pn, field="workflow_state", workflow=None):
        """{awaiting state: (role label, time or "")} for each confirmation of
        the CURRENT round, read with the read right on the plan (what its
        form shows its reader). Only forward transitions count: Production
        = Awaiting Production -> Awaiting Quality, Quality = Awaiting Quality
        -> Confirmed; the round starts at the last move into Draft (a
        send-back) or out of it into Awaiting Production (a request: the
        warehouse app's enable resets waiting plans to Draft by SQL, which
        leaves no record, so only the new request marks the round). The
        workflow has no other way into Awaiting Production, so for comments
        (which name only the next state) any move into it counts. On top, a
        confirmation counts only while the plan's current state still carries
        it (Production: Awaiting Quality, Confirmed, Submitted; Quality:
        Confirmed, Submitted), so a reset with no record drops it. Sources, in order:
        1. Version rows of the state field (old and new value both checked);
        2. else the "Workflow" Comments apply_workflow writes (content = the
           next state, translated in the actor's language);
        then the warehouse field amb_production_confirmed_by (the current
        round's Production confirmer; emptied on send-back) when no record
        names one. Completed Workflow Action rows are NOT used: a send-back
        completes them too, and a second round creates none.
        The label is the role the user took THAT step in (TASKS-532): the
        allowed role of the workflow's own transition for the step, when the
        user holds it; else (not held, or no transition read) the user's
        first-match role label."""
        moves = []  # (time, from or None, to, owner, by enable)
        versions = []  # (time, owner, data): TASKS-541, the latest watched change before the confirmation
        for v in _all("Version", filters={"ref_doctype": "Production Plan", "docname": pn},
                      fields=["data", "owner", "creation"], order_by="creation asc"):
            data = _version_data(v)
            versions.append((str(_g(v, "creation") or ""), _g(v, "owner"), data))
            for change in data.get("changed") or []:
                if isinstance(change, (list, tuple)) and len(change) > 2 and change[0] == field:
                    moves.append((str(_g(v, "creation") or ""), change[1], change[2], _g(v, "owner"),
                                  _by_enable(data)))
        if not [m for m in moves if not m[4]]:
            # TASKS-541 (SF-c): enable's rows alone (rnd record_move writes them with Track Changes off too) are no
            # record of the steps: the Comments are read, merged in time with enable's moves
            comments = []
            for c in _all("Comment", filters={"reference_doctype": "Production Plan", "reference_name": pn,
                                              "comment_type": "Workflow"},
                          fields=["content", "owner", "creation"], order_by="creation asc"):
                to = WF_COMMENT_NAMES.get(str(_g(c, "content") or "").strip())
                if to:
                    comments.append((str(_g(c, "creation") or ""), None, to, _g(c, "owner"), False))
            merged = sorted(moves + comments, key=lambda m: m[0])
            # a comment names only the next state: the previous move's (comment or enable row) is its "from"
            moves = [m if m[4] or i == 0 else (m[0], merged[i - 1][2], m[2], m[3], m[4])
                     for i, m in enumerate(merged)]
        moves.sort(key=lambda m: m[0])
        start = max((i for i, m in enumerate(moves) if m[2] in ("Draft", "Awaiting Production")), default=-1)
        flow = self.flow = _Flow(workflow)
        allowed = flow.roles
        took = {}
        by = {}  # the awaiting state confirmed -> (time, owner) of its move
        for when, old, new, owner, enable in moves[start + 1:]:
            for (frm, to), confirmed in flow.forward.items():
                if new == to and (old is None or old == frm) and not enable:  # TASKS-541: enable's row is no step
                    took[confirmed] = (_step_label(owner, allowed.get(confirmed)), when)  # newest of the round wins
                    by[confirmed] = (when, owner)
        if "Awaiting Production" not in took and self.plan is not None and self.plan.get(CONFIRMER_FIELD):
            took["Awaiting Production"] = (_step_label(self.plan.get(CONFIRMER_FIELD),
                                                       allowed.get("Awaiting Production")), "")
        # a confirmation is current only while the plan's state still carries it: any reset that left no record
        # (the warehouse enable's SQL reset to Draft) leaves the plan in Draft or Awaiting Production
        plan = self.plan if self.plan is not None else {}
        now = plan.get(field) or ("Submitted" if plan.get("docstatus") == 1 else "")
        took = {st: v for st, v in took.items() if st in flow.carries and now in flow.carries[st]}
        self.one_person = self._one_person(moves[start] if start >= 0 else None, by, took, versions, field)
        return took

    @staticmethod
    def _one_person(request, by, took, versions, field):
        """TASKS-541 (ruling 84): the C1 I lines when the current round's Production confirmer (the owner of its
        recorded move) is also the owner of the round's request (the move into Awaiting Production that starts the
        round, after any send-back), or of the latest Version row changing a watched switch or table created before
        the confirmation (any round: an edit made in Draft counts). Nothing when the confirmation has no record (the
        confirmer field alone) or no owner."""
        step = "Awaiting Production"
        if step not in took or step not in by:
            return []
        when, confirmer = by[step]
        if not confirmer or not when:
            return []
        what = []
        if request is not None and request[2] == step and not request[4] and request[0] <= when \
                and request[3] == confirmer:
            what.append(ONE_PERSON_REQUEST)
        switches, tables = _watched()
        edits = [owner for t, owner, data in versions
                 if t and t < when and not _by_enable(data) and _watched_labels(data, field, switches, tables)]
        if edits and edits[-1] == confirmer:
            what.append(ONE_PERSON_EDIT)
        return [ONE_PERSON.format(what=" e ".join(what))] if what else []

    def _c2(self, pn, took, field, workflow=None):
        """C2 (grade P, not a gate): the plan's rows (Assembly Items, Sub
        Assembly Items, Raw Materials) or its switches changed after the first
        confirmation of the current round was given. From the plan's Version
        rows created after that time, read under the read right on the plan
        as C1 is: the labels changed, the time and the role label; never a
        row value. With no workflow, C2 is not reached (says nothing)."""
        times = sorted((t, st) for st, (_r, t) in took.items() if t)
        if not times:  # nothing to compare against (no confirmation, or one with no time)
            self.good("C2")
            return
        if not self._plan_keeps_history():
            self.bad("C2", "P", pn, NO_HISTORY)
            return
        since, first = times[0]
        switches, tables = _watched()  # TASKS-532: the warehouse app's definition when it is installed
        lines = []
        rows = _all("Version", filters={"ref_doctype": "Production Plan", "docname": pn},
                    fields=["data", "owner", "creation"], order_by="creation asc")
        # TASKS-537: the editor is labelled by the workflow's editing role of the state the edit was saved in
        states = _states_at([_version_data(v) for v in rows], field, (self.plan or {}).get(field))
        edit_roles = {}
        for v, at in zip(rows, states):
            when = str(_g(v, "creation") or "")
            if not when or when <= since:
                continue
            data = _version_data(v)
            if _is_submit(data, field):  # TASKS-534: the Submit's own writes (ERPNext on_submit), never an edit
                continue
            if _by_enable(data):  # TASKS-541 item 4: enable's record of a move, never an edit
                continue
            labels = _watched_labels(data, field, switches, tables)
            if labels:
                if at not in edit_roles:
                    edit_roles[at] = _edit_roles(workflow, at)
                who = _editor_label(_g(v, "owner"), edit_roles[at])
                lines.append(f"{', '.join(labels)} cambiado el {when[:16]} por {who}, después "
                             f"de la confirmación de {WF_AWAITING[first]} ({since[:16]})")
        if lines:
            for text in lines:
                self.bad("C2", "P", pn, text)
        else:
            self.good("C2")

    # ------------------------------------------------------- orders made ----
    def check_orders_made(self):
        a, plan, pn = self.a, self.plan, self.plan_name
        po = _rows(plan, "po_items")
        sub = _rows(plan, "sub_assembly_items")
        in_house = [r for r in sub if _g(r, "type_of_manufacturing") == "In House"]
        expected = len(po) + len(in_house)
        if not a.may("Work Order"):
            for cid, grade in (("W1", "S"), ("W2", "P"), ("W3", "D"), ("W4", "D"), ("W6", "D"),
                               ("W7", "I"), ("W8", "D"), ("W10", "S")):
                self.unreadable(cid, grade, pn, "Work Order")
            self._w9()
            return
        names = [_g(r, "name") for r in _all("Work Order", filters={"production_plan": pn, "docstatus": ["!=", 2]},
                                             fields=["name"], order_by="creation asc")]
        self.wo_count = len(names)
        for n in names:
            d = a.doc("Work Order", n)
            if d is None:
                self.wo_unreadable += 1
            else:
                self.work_orders.append(d)
        # W1
        if plan.get("docstatus") != 1:
            self.bad("W1", "S", pn, "el plan sigue en borrador, falta Submit")
        elif self.wo_unreadable:
            # no count of documents the author may not read (TASKS-527 S4)
            self.unreadable("W1", "S", pn, "Work Order")
        elif self.wo_count != expected:
            self.bad("W1", "S", pn, f"{self.wo_count} órdenes de trabajo para {expected} renglones del plan")
        else:
            self.good("W1")
        if self.work_orders:
            self._w2(po)
            self._w3(po, sub)
            self._w4_w6_w8()
            self._w7()
            self._w10()
        self._w9()

    def _w2(self, po):
        pn = self.plan_name
        for code in sorted({_g(r, "item_code") for r in po}):
            want = sum(_f(_g(r, "planned_qty")) for r in po if _g(r, "item_code") == code)
            wos = [w for w in self.work_orders if w.get("production_item") == code
                   and w.get("production_plan_item") in {_g(r, "name") for r in po}]
            if len(wos) != 1:
                self.bad("W2", "P", pn, f"{len(wos)} órdenes para el artículo terminado {code}, se espera una")
            elif abs(_f(wos[0].get("qty")) - want) > 0.001:
                self.bad("W2", "P", wos[0].name, f"cantidad {_q(wos[0].get('qty'))}, el plan pide {_q(want)}")
            else:
                self.good("W2")

    def _w3(self, po, sub):
        rows = {_g(r, "name"): ("po", r) for r in po}
        rows.update({_g(r, "name"): ("sub", r) for r in sub})
        for w in self.work_orders:
            key = w.get("production_plan_sub_assembly_item") or w.get("production_plan_item")
            kind, row = rows.get(key, (None, None))
            if row is None:
                self.bad("W3", "D", w.name, "no corresponde a ningún renglón del plan")
                continue
            item = _g(row, "item_code") if kind == "po" else _g(row, "production_item")
            qty = _g(row, "planned_qty") if kind == "po" else _g(row, "qty")
            why = []
            if w.get("production_item") != item:
                why.append(f"artículo {w.get('production_item')}, el renglón dice {item}")
            if w.get("bom_no") != _g(row, "bom_no"):
                why.append(f"BOM {w.get('bom_no') or '-'}, el renglón dice {_g(row, 'bom_no') or '-'}")
            if abs(_f(w.get("qty")) - _f(qty)) > 0.001:
                why.append(f"cantidad {_q(w.get('qty'))}, el renglón dice {_q(qty)}")
            if why:
                self.bad("W3", "D", w.name, "; ".join(why))
            else:
                self.good("W3")

    def _settings(self):
        """The rows of the settings table read through the document API with
        the author's read right; None (and the reason) when not readable."""
        try:
            exists = frappe.db.exists("DocType", SETTINGS)
        except Exception:
            exists = None
        if not exists:
            self.settings_why = "la tabla AMB Plan Work Order Defaults no está instalada"
            return None
        doc = self.a.doc(SETTINGS, SETTINGS)
        if doc is None:
            self.settings_why = "U"
            return None
        return [{f: _g(r, f) for f in ROW_FIELDS} for r in _rows(doc, "plants")]

    def _w4_w6_w8(self):
        a = self.a
        item_ok = a.may("Item")
        self.settings_rows = self._settings()
        matcher = _matcher()
        for w in self.work_orders:
            item = w.get("production_item")
            iv = _value("Item", item, [ITEM_PLANT_FIELD, "item_group"]) if item_ok else None
            code = ((iv or {}).get(ITEM_PLANT_FIELD) or "").strip()
            # W4 (TASKS-528 ruling): a problem only when the site-made plant field
            # AND the order's own Plant Code are both empty; the lot minter
            # (batch_amb.get_plant_code_for_batch) falls back to the latter
            digit = _mint_digit(w.get(WO_OWN_PLANT_FIELD))
            if w.get(WO_PLANT_FIELD):
                # ruling 77 (TASKS-534): the plant record's own id, read under the asker's read right, with
                # the minter's digit rule; the lot's own plant is not read (no lot exists at plan stage)
                plant = a.doc(PLANT_DOCTYPE, w.get(WO_PLANT_FIELD))
                # TASKS-537: "no existe" only for an asker who may read the DocType AND sees every one of its
                # records (no User Permission, if_owner or query condition hides one); anyone else gets "no
                # legible" before any existence lookup, so the answer never tells whether a record exists
                missing = (plant is None and a.may(PLANT_DOCTYPE) and self._sees_every(PLANT_DOCTYPE)
                           and not _exists(PLANT_DOCTYPE, w.get(WO_PLANT_FIELD)))
                if plant is None and not missing:
                    self.unreadable("W4", "D", w.name, PLANT_DOCTYPE)
                elif missing and iv is None:
                    self.unreadable("W4", "D", w.name, "Item")
                elif missing:
                    self.bad("W4", "D" if code else "S", w.name,
                             f"{PLANT_DOCTYPE} {w.get(WO_PLANT_FIELD)}: {NO_PLANT_RECORD}", first=True)
                elif _plant_digit(_g(plant, PLANT_ID_FIELD)):
                    self.good("W4")
                elif iv is None:
                    self.unreadable("W4", "D", w.name, "Item")
                else:
                    self.bad("W4", "D" if code else "S", w.name,
                             f"{PLANT_DOCTYPE} {w.get(WO_PLANT_FIELD)}: {NO_PLANT_ID}", first=True)
            elif digit:
                self.good("W4")
                self.info("W4", w.name, f"Production Plant AMB vacía: el número de lote tomará el dígito {digit} del "
                                        f"Plant Code de la orden ({WO_OWN_PLANT_FIELD})")
            elif iv is None:
                self.unreadable("W4", "D", w.name, "Item")
            else:
                self.bad("W4", "D" if code else "S", w.name,
                         "Production Plant AMB vacía: su número de lote tomaría el dígito de Mix"
                         + ("" if code else f" (el artículo {item} no tiene Plant Code)"), first=True)
            # W6
            self._w6(w, iv, code, matcher)
            # W8
            self._w8(w)

    def _sees_every(self, doctype):
        """The asker's permission-aware list of ``doctype`` (frappe.get_list
        as the asker: User Permissions, if_owner, permission query
        conditions, shares) holds as many records as the table: then a name
        that is not in the table is missing for them too. Once per run; any
        failure counts as no (the answer stays "no legible")."""
        seen = self.__dict__.setdefault("_sees", {})
        if doctype not in seen:
            try:
                names = frappe.get_list(doctype, pluck="name", limit_page_length=0, user=chat_guard._user())
                total = frappe.db.count(doctype)
                seen[doctype] = (isinstance(names, list) and isinstance(total, int) and not isinstance(total, bool)
                                 and len(set(names)) >= total)
            except Exception:
                seen[doctype] = False
        return seen[doctype]

    def _w6(self, w, iv, code, matcher):
        if self.settings_rows is None:
            if self.settings_why == "U":
                self.unreadable("W6", "D", w.name, "la tabla AMB Plan Work Order Defaults")
            else:
                self.bad("W6", "D", w.name, self.settings_why)
            return
        if iv is None:
            self.unreadable("W6", "D", w.name, "Item")
            return
        if matcher is None:
            self.bad("W6", "D", w.name, "la app de almacén (plan_defaults) no está instalada")
            return
        if not code:
            self.bad("W6", "S", w.name, f"el artículo {w.get('production_item')} no tiene Plant Code: ningún renglón aplica")
            return
        if iv.get("item_group") and not self.a.may("Item Group"):
            self.unreadable("W6", "D", w.name, "Item Group")
            return
        try:
            try:  # the reason in Spanish, at its source (TASKS-528); an older warehouse head has no `lang`
                row, why = matcher(self.settings_rows, code, w.get("production_item"), iv.get("item_group"), lang="es")
            except TypeError:
                row, why = matcher(self.settings_rows, code, w.get("production_item"), iv.get("item_group"))
        except Exception:
            row, why = None, "no se pudo elegir el renglón"
        if row is None:
            self.bad("W6", "D", w.name, str(why))
            return
        wrong = []
        skip_row = bool(int(_f(row.get("skip_material_transfer"))))
        for field in ("source_warehouse", "wip_warehouse", "fg_warehouse"):
            want = row.get(field)
            if field == "wip_warehouse" and (skip_row or int(_f(w.get("skip_transfer")))):
                continue
            if want and w.get(field) != want:
                wrong.append((field, f"{FIELD_LABELS[field]} {w.get(field) or '-'}, la tabla dice {want}"))
        if skip_row and not int(_f(w.get("skip_transfer"))):
            wrong.append(("skip_transfer", "Skip Material Transfer apagado, la tabla lo pide"))
        if int(_f(w.get("use_multi_level_bom"))):
            wrong.append(("use_multi_level_bom", "Use Multi-Level BOM encendido"))
        if not wrong:
            self.good("W6")
            return
        hand = self._hand_changes(w.name, [f for f, _t in wrong], w)
        texts = []
        grade = "D"
        for field, text in wrong:
            h = hand.get(field) if hand is not None else None
            if h:
                grade = "S"
                text += f" (cambio a mano: {FIELD_LABELS.get(field, field)}, {h[0]}, {h[1]})"
            texts.append(text)
        if hand is None:
            texts.append("historial no legible")
        self.bad("W6", grade, w.name, "; ".join(texts))

    def _hand_changes(self, wo, fields, doc=None):
        """{field: (time, role)} of the latest Version row changing each field;
        None when the history cannot be read (no read on the Work Order)."""
        if not self.a.may("Work Order", wo):
            return None
        rows = _all("Version", filters={"ref_doctype": "Work Order", "docname": wo},
                    fields=["data", "owner", "creation"], order_by="creation asc")
        datas = [_version_data(v) for v in rows]
        # TASKS-537: the editor by the Work Order workflow's editing role of the state the edit was saved in
        wf = _value("Workflow", {"document_type": "Work Order", "is_active": 1}, ["name", "workflow_state_field"])
        state_field = wf.get("workflow_state_field") or "workflow_state"
        states = _states_at(datas, state_field, _g(doc, state_field) if doc is not None else None)
        edit_roles = {}
        out = {}
        for v, data, at in reversed(list(zip(rows, datas, states))):  # the latest change of each field
            for change in data.get("changed") or []:
                if isinstance(change, (list, tuple)) and change and change[0] in fields and change[0] not in out:
                    if at not in edit_roles:
                        edit_roles[at] = _edit_roles(wf.get("name"), at)
                    out[change[0]] = (str(_g(v, "creation") or "")[:16], _editor_label(_g(v, "owner"), edit_roles[at]))
        return out

    def _w8(self, w):
        if not w.get("production_plan"):
            return
        if self.settings_rows is None:
            if self.settings_why == "U":
                self.unreadable("W8", "D", w.name, "la tabla AMB Plan Work Order Defaults")
            else:
                self.bad("W8", "D", w.name, self.settings_why)
            return
        if not self.settings_rows:
            self.good("W8")  # with no row the plan defaults write nothing, by design
            return
        prefixes = {PLAN_DEFAULTS_PREFIX}
        try:
            prefixes.add(frappe._("Work Order plant defaults ({0}) set for {1}: {2}").split("{0}")[0])
            prefixes.add(frappe._("Work Order plant defaults ({0}) set nothing for {1}").split("{0}")[0])
        except Exception:
            pass
        found = any(any(str(_g(c, "content") or "").startswith(p) for p in prefixes if p)
                    for c in _all("Comment", filters={"reference_doctype": "Work Order", "reference_name": w.name,
                                                      "comment_type": "Info"}, fields=["content"]))
        if found:
            self.good("W8")
        else:
            self.bad("W8", "D", w.name, "falta el comentario Info de los valores por defecto del plan")

    def _w9(self):
        """A submitted Material Request of the plan, its rows equal to the
        plan's material rows, type by type: an MR row counts only against
        the plan rows of its own Material Request type (Purchase, Manufacture,
        Material Transfer, ...); a plan row with no type is Purchase."""
        a, plan, pn = self.a, self.plan, self.plan_name
        if plan.get("docstatus") != 1:
            return
        if not a.may("Material Request"):
            self.unreadable("W9", "S", pn, "Material Request")
            return
        want = {}
        for r in _rows(plan, "mr_items"):
            key = (_g(r, "material_request_type") or "Purchase", _g(r, "item_code"))
            want[key] = want.get(key, 0.0) + _f(_g(r, "quantity"))
        rows = _all("Material Request Item", filters={"production_plan": pn},
                    fields=["parent", "item_code", "stock_qty", "qty"])
        parents = sorted({_g(r, "parent") for r in rows if _g(r, "parent")})
        submitted, drafts, hidden = {}, [], False
        for mr in parents:
            if not a.may("Material Request", mr):
                hidden = True  # left out, and never counted (TASKS-527 S4)
                continue
            v = _value("Material Request", mr, ["docstatus", "material_request_type"])
            if v.get("docstatus") == 1:
                submitted[mr] = v.get("material_request_type") or "Purchase"
            elif v.get("docstatus") == 0:
                drafts.append(mr)
        got = {}
        for r in rows:
            mr = _g(r, "parent")
            if mr in submitted:
                key = (submitted[mr], _g(r, "item_code"))
                got[key] = got.get(key, 0.0) + _f(_g(r, "stock_qty") or _g(r, "qty"))
        why = []
        if hidden:
            self.unreadable("W9", "S", pn, "Material Request")
        if want and not submitted:
            why.append("no hay solicitud de material validada"
                       + (f" ({', '.join(drafts)} en borrador)" if drafts else ""))
        else:
            for kind, code in sorted(set(want) | set(got), key=str):
                plan_qty, mr_qty = want.get((kind, code), 0.0), got.get((kind, code), 0.0)
                if abs(plan_qty - mr_qty) > 0.001:
                    why.append(f"{code} ({kind}): plan {_q(plan_qty)}, solicitud {_q(mr_qty)}")
        if why:
            self.bad("W9", "S", pn, "; ".join(why))
        else:
            self.good("W9")

    def _w7(self):
        """W7 (grade I, Hugh's ruling): a plan-made order A whose product is a
        component of another order B of the plan, when A's Target Warehouse
        carries the hold flag and is not where B takes that component from:
        B's required-items row for it (``source_warehouse``), else B's own
        Source Warehouse. Read: the author's Warehouse read on that warehouse
        and read access to the flag's permission level."""
        takes = {}
        for b in self.work_orders:
            for r in _rows(b, "required_items"):
                code = _g(r, "item_code")
                if code:
                    takes.setdefault(code, []).append((b, _g(r, "source_warehouse") or b.get("source_warehouse")))
        level_ok = None
        for a in self.work_orders:
            if not a.get("production_plan"):
                continue
            item = a.get("production_item")
            consumers = [(b, src) for b, src in takes.get(item, []) if b.name != a.name]
            target = a.get("fg_warehouse")
            if not consumers or not target:
                continue
            if level_ok is None:
                if not self._hold_field_installed():
                    self.bad("W7", "I", self.plan_name, NO_HOLD_FIELD)
                    return
                level_ok = self._hold_level_readable()
            if not (level_ok and self.a.may("Warehouse", target)):
                self.unreadable("W7", "I", a.name, "Warehouse")
                continue
            hold = int(_f(_value("Warehouse", target, [HOLD_FIELD]).get(HOLD_FIELD)))
            for b, src in consumers:
                if hold and target != src:
                    self.bad("W7", "I", a.name, f"su producto {item} lo consume {b.name}: el destino {target} es un "
                                                f"almacén en retención y no es el origen {src or '-'} de {b.name}")
                else:
                    self.good("W7")

    @staticmethod
    def _hold_field_installed():
        """The site has the hold flag on Warehouse (its meta has the field)."""
        try:
            return bool(frappe.get_meta("Warehouse").has_field(HOLD_FIELD))
        except Exception:
            return False

    @staticmethod
    def _hold_level_readable():
        """The author may read the flag's permission level on Warehouse
        (``Meta.get_permlevel_access``, the framework's own rule)."""
        try:
            levels = frappe.get_meta("Warehouse").get_permlevel_access("read", user=chat_guard._user())
        except Exception:
            return False
        return isinstance(levels, (list, tuple, set)) and HOLD_PERMLEVEL in levels

    def _w10(self):
        for w in self.work_orders:
            if w.get("workflow_state") == SCHEDULED:
                self.good("W10")
            else:
                self.bad("W10", "S", w.name, f"estado {w.get('workflow_state') or '-'}, no Scheduled")

    # ------------------------------------------------------------ around ----
    def check_around(self):
        try:
            installed = frappe.db.exists("DocType", LOT)
        except Exception:
            installed = None
        if not installed:
            return
        if not self.a.may(LOT):
            self.unreadable("X1", "I", LOT)
            self.unreadable("X2", "I", LOT)
            return
        wos = [w.name for w in self.work_orders]
        if wos:
            lots = set()
            for field in ("work_order_ref", "work_order", "custom_minted_from_work_order"):
                lots.update(_g(r, "name") for r in _all(LOT, filters={field: ["in", wos]}, fields=["name"]))
            if lots:
                self.bad("X1", "I", self.plan_name, f"{len(lots)} registros de lote nombran estas órdenes "
                                                    f"(en esta rama no se espera ninguno)")
            else:
                self.good("X1")
        try:
            n = frappe.db.count(LOT, {"title": ["is", "not set"], "custom_golden_number": ["is", "not set"],
                                      "work_order_ref": ["is", "not set"], "work_order": ["is", "not set"]})
        except Exception:
            n = None
        if n:
            self.bad("X2", "I", LOT, f"{n} registros de lote en el sitio sin título, número de lote ni orden de trabajo")
        elif n == 0:
            self.good("X2")

    # ------------------------------------------------------------ states ----
    def _stop(self):
        """(state reached, next step, role) — the highest state reached
        without a gap and the first check that stops the next."""
        o1 = self._first_bad("O1")
        if o1 in self.demand and self.demand[o1].get("docstatus") == 2:
            # a cancelled order cannot be submitted: amend it (Sales) or take it out of the plan
            o1_step, o1_role = f"enmendar el pedido {o1} o quitarlo del plan (O1)", "Ventas"
        elif o1 in self.demand:
            o1_step, o1_role = f"Submit del pedido {o1} (O1)", "Ventas"
        elif o1 in (getattr(self.a, "missing_orders", None) or []):
            o1_step, o1_role = f"quitar del plan el pedido {o1}, que no existe (O1)", "Planeación"
        else:
            o1_step, o1_role = "capturar los pedidos de venta y nombrarlos en el plan (O1)", "Ventas"
        c1_step, c1_role = self.c1_step or ("confirmar el plan en su flujo (C1)", "Planeación")
        steps = [
            ("R0.1", self.passed("O1"), o1_step, o1_role),
            ("R0.3", self.plan is not None, "crear el plan de producción desde los pedidos (R0.3; la entrega R0.2 "
                                            "es manual y no se revisa)", "Planeación"),
            ("R0.3", self.state.get("ASSEMBLY") is True, "obtener el artículo terminado en el plan (R0.3)",
             "Planeación"),
            ("R0.3", self.passed("P1"), "que el plan nombre todos los pedidos con su cantidad (P1)", "Planeación"),
            ("R0.3", self.passed("P2"), "poner en el renglón de ensamble la BOM por defecto, activa y validada (P2)",
             "Planeación"),
            ("R0.4", bool(_rows(self.plan, "sub_assembly_items")) or self.sub_expected == set()
             or (_Unread("P6") if self.state.get("P6") == "U" else False),
             "obtener los sub-ensambles: explotar la cadena (R0.4)", "Planeación"),
            ("R0.4", self.state.get("P5") is not False, "corregir los renglones de sub-ensamble (P5)", "Planeación"),
            ("R0.5", bool(_rows(self.plan, "mr_items")), "obtener las materias primas del plan (R0.5)", "Planeación"),
            ("R0.6", self.passed("C1"), c1_step, c1_role),
            ("R0.7", self.passed("W1"), "Submit del plan y crear las órdenes de trabajo (W1)", "Planeación"),
            ("R0.7", self.passed("W9"), "crear y validar la solicitud de material del plan (W9)", "Planeación"),
            ("R0.8", self.passed("W2"), "revisar las órdenes: una sola orden del artículo terminado por toda la "
                                        "cantidad (W2)", "Planeación"),
            ("R0.8", self.passed("W3"), "revisar las órdenes contra su renglón del plan (W3)", "Planeación"),
            ("R0.8", self.passed("W4"), "revisar las órdenes: Production Plant AMB (W4)", "Planeación"),
            ("R0.8", self.passed("W6"), "revisar las órdenes: almacenes y opciones de la tabla de planta (W6)",
             "Planeación"),
            ("R0.9", self.passed("W10"), "programar las órdenes (estado Scheduled) (W10)", "Planeación"),
        ]
        reached = "R0.0"
        for i, (state, ok, step, role) in enumerate(steps):
            if isinstance(ok, _Unread):
                dt = self.unread_dt.get(ok.cid) or "los datos de esta revisión"
                return (reached, f"{ok.cid} no legible para ti: pedir la auditoría a quien pueda leer {dt}",
                        UNREAD_ROLE.get(dt, role))
            if not ok:
                return reached, step, role
            # a state is reached when the last of its gates has passed
            if i + 1 == len(steps) or steps[i + 1][0] != state:
                reached = state
        return reached, "entregar a Producción (R0.10, manual)", "Planeación"

    def _first_bad(self, cid):
        for f in self.findings:
            if f.cid == cid:
                return f.doc
        return None

    # ------------------------------------------------------------ render ----
    def render(self):
        reached, step, role = self._stop()
        subject = f"del plan {self.plan_name}" if self.plan_name else f"del pedido {self.a.name}"
        lines = [f"Rama 0 {subject}: estado {reached} de R0.10. Siguiente paso: {step}, de {role}."]
        shown = 0
        left = 0
        for grade, label in GRADES + (("U", None),):
            group = [f for f in self.findings if f.grade == grade]
            group.sort(key=lambda f: (not f.first,))
            if not group:
                continue
            if shown >= LIMIT:
                left += len(group)
                continue
            lines.append(f"{grade} ({label}):" if label else f"{UNREADABLE_GROUP}:")
            for f in group:
                if shown >= LIMIT:
                    left += 1
                    continue
                lines.append(f.line())
                shown += 1
        if left:
            lines.append(f"(lista cortada en {LIMIT} líneas; {left} líneas más no se muestran)")
        lines.append(f"{self.ok} revisiones correctas")
        return "\n".join(lines)


def _matcher():
    """The warehouse app's own row rule (``plan_defaults.match_row``), or None
    when that app is not installed. Its rows come from the document read with
    the author's right, never from a copy in this app."""
    try:
        from rnd_warehouse_management.rnd_warehouse_management.plan_defaults import match_row
    except Exception:
        return None
    return match_row
