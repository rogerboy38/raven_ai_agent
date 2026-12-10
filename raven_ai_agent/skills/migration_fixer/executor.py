"""Lesson-One stage executor (v2) — plan by default, `!` executes.

migration-fixer owns SEQUENCING + MAPPING only. Creation is delegated:
  * BOM        -> bom-agent (bom plan / create bom from tds, via the router)
  * Batch AMB  -> amb_w_spc Batch AMB controller APIs (golden generator,
                  create_child_batch, generate_serial_numbers)
  * COA        -> amb_w_tds COA AMB2 (create_coa_from_tds)

Discipline (v2):
  * every write is DRAFT-only, guarded by frappe.db.exists
  * after any executed create, _verify_row re-checks the row exists —
    never report Created without a row (honesty layer)
  * stages that are not yet automated REFUSE honestly and point at the
    Desk path; a refusal is a correct result, not a failure
  * D-M1 (posting-date policy) is Hugh's gate-1 decision: execution of any
    dated document refuses until policy is passed explicitly.
"""

import hashlib
import json
import re
from datetime import datetime, timezone

from .census import census_folio, STAGES
from .sources import get_sources

EXEC_STAGES = ("quotation", "sales_order", "bom", "batch_amb", "coa")
DATE_POLICIES = ("historical", "current")

STAGE_ALIASES = {
    "so": "sales_order", "sales_order": "sales_order", "pedido": "sales_order",
    "quotation": "quotation", "cotizacion": "quotation",
    "bom": "bom",
    "batch": "batch_amb", "batch_amb": "batch_amb", "lote": "batch_amb",
    "coa": "coa",
    "se": "stock_entry_fg", "stock_entry": "stock_entry_fg",
    "dn": "delivery_note", "delivery": "delivery_note",
    "si": "sales_invoice", "invoice": "sales_invoice", "factura": "sales_invoice",
    "payment": "payment", "pago": "payment",
}


def _dod(op, target, verified, extra=None):
    import frappe
    dod = {"op": op, "target": target, "verified": bool(verified),
           "actor": getattr(getattr(frappe, "session", None), "user", "unknown"),
           "ts": datetime.now(timezone.utc).isoformat()}
    if extra:
        dod.update(extra)
    return "\n\n```json\n" + json.dumps(dod, indent=1, default=str) + "\n```"


def _verify_row(doctype, name):
    """Honesty layer: a create only counts if the row exists afterwards."""
    import frappe
    try:
        return bool(name and frappe.db.exists(doctype, name))
    except Exception:
        return False


def execute_stage(folio, stage, execute=False, date_policy=None):
    """Plan (default) or execute one stage for one folio. Returns md text."""
    import frappe

    folio = int(folio)
    stage = STAGE_ALIASES.get(str(stage).lower().strip(), str(stage).lower().strip())
    src = get_sources()
    data = src.load_folio_json(folio)
    if data is None:
        return (f"🚫 **REFUSED / RECHAZADO** — no COMPLETE JSON for folio {folio}; "
                "cannot plan or execute without the FoxPro source of truth.")
    # TASKS-453, second read, finding 7 (decision 601): EVERY stage that writes executes only for a holder of
    # the role, asked before the census and before any write; a plan (no `!`) stays open
    if execute and stage in EXECUTING_STAGES and not _holds_lot_migrator_role(frappe):
        return _lot_migrator_refusal(folio, stage)
    c = census_folio(folio, src)

    if stage == "sales_order":
        return _stage_sales_order(frappe, folio, data, c, execute, date_policy)
    if stage == "quotation":
        return _stage_readonly_note(
            "quotation", c, "Quotation upstream is censused only; create via Desk "
            "if the section needs it (most migrated folios have SAL-QTN twins already).")
    if stage == "bom":
        return _stage_bom(frappe, data, c, execute)
    if stage == "batch_amb":
        return _stage_batch_amb(frappe, folio, data, c, execute)
    if stage == "coa":
        return _stage_coa(frappe, folio, data, c, execute)
    if stage in STAGES:
        return (
            f"🚫 **Stage `{stage}` is not automated yet / Etapa aún no automatizada** — "
            "honest refusal (v2 doctrine). Route: Desk on dev, with the census row as "
            "evidence; automation lands after Lesson-One graduates the earlier stages.\n"
            + _dod("refuse_unautomated_stage", f"folio-{folio}:{stage}", verified=True))
    return (f"❓ Unknown stage `{stage}`. Stages: " + ", ".join(STAGES))


def _stage_readonly_note(stage, c, note):
    st = c["stages"][stage]
    return (f"ℹ️ **{stage}** census: {st['status']} {st['refs'] or ''} — {st['note']}\n\n{note}")


# --------------------------------------------------------------------------- #
# Sales Order
# --------------------------------------------------------------------------- #

def _stage_sales_order(frappe, folio, data, c, execute, date_policy):
    header = data["invoice_header"]
    lines = data["invoice_lines"]
    st = c["stages"]["sales_order"]

    if st["refs"]:
        name = st["refs"][0]
        body = (
            f"✅ **SO already exists / El pedido ya existe: {name}** — nothing to create.\n"
            f"- census: {st['note']}\n"
            "- Lesson-One action here is VERIFY, not create; differences (dates, totals) "
            "are findings for Hugh's gate, not silent patches.")
        if execute:
            body += _dod("noop_so_exists", name, verified=_verify_row("Sales Order", name))
        return body

    # Mapping plan (reference set: the migrated SO-00xxx twins)
    customer = frappe.db.get_value(
        "Customer", {"customer_name": ["like", f"%{header['cliente'][:25]}%"]}, "name")
    plan = [
        f"🧭 **SO stage plan — folio {folio}** ({header['cliente']}, factura {header['factura']})",
        "",
        "| Field | Source | Value |",
        "|-------|--------|-------|",
        f"| customer | Customer match on cliente | {customer or '❌ NO MATCH'} |",
        f"| transaction_date | D-M1 policy | {'PENDING DECISION' if not date_policy else date_policy} |",
        f"| po_no / po_date | factura ref | {header['factura']} / {header['fecha']} |",
        f"| currency | moneda | {header.get('moneda')} |",
        f"| naming | reference-set pattern | SO-{int(folio):05d}-{{customer}} |",
    ]
    for i, l in enumerate(lines, 1):
        item = _resolve_item(frappe, l)
        plan.append(f"| line {i} item | family else ITEM_<lote> | {item or '❌ NO ITEM'} |")
        plan.append(f"| line {i} qty@rate | cantidad@precio | {l.get('cantidad')} @ {l.get('precio')} |")

    if not execute:
        plan.append("\n🔍 _Plan only — nothing was created. / Solo plan; no se creó nada._ "
                    f"Execute with `@ai !migrate folio {folio} stage so date-policy=<historical|current>`")
        return "\n".join(plan)

    # ---- guarded execution (draft-only) ---------------------------------- #
    if date_policy not in DATE_POLICIES:
        return ("🚫 **REFUSED / RECHAZADO** — D-M1 posting-date policy is undecided. "
                "Pass `date-policy=historical` or `date-policy=current` (Hugh's gate-1 "
                "decision) before any dated document is created."
                + _dod("refuse_no_date_policy", f"folio-{folio}:so", verified=True))
    if not customer:
        return (f"🚫 **REFUSED** — no Customer matches '{header['cliente']}'; create/alias the "
                "customer first (Track A), then re-run."
                + _dod("refuse_no_customer", f"folio-{folio}:so", verified=True))
    items = []
    for l in lines:
        item = _resolve_item(frappe, l)
        if not item:
            return (f"🚫 **REFUSED** — no Item for lot {l.get('lote_real')} "
                    f"(tried family + ITEM_{l.get('lote_real')}). Route to Track A."
                    + _dod("refuse_no_item", f"folio-{folio}:so", verified=True))
        items.append((item, l))

    doc = frappe.new_doc("Sales Order")
    doc.customer = customer
    doc.order_type = "Sales"
    fecha = str(header.get("fecha"))[:10]
    doc.transaction_date = fecha if date_policy == "historical" else frappe.utils.today()
    doc.delivery_date = doc.transaction_date
    doc.po_no = header.get("factura")
    doc.currency = header.get("moneda") or "USD"
    for item, l in items:
        doc.append("items", {
            "item_code": item,
            "qty": float(l.get("cantidad") or 0),
            "rate": float(l.get("precio") or 0),
            "delivery_date": doc.transaction_date,
        })
    doc.insert()  # DRAFT only — never submit from the skill
    verified = _verify_row("Sales Order", doc.name)
    if not verified:
        return ("❌ **NOT CREATED / NO SE CREÓ** — insert() returned but no Sales Order "
                "row exists." + _dod("create_so_draft", doc.name or "-", verified=False))
    return (f"✅ **VERIFIED**: draft Sales Order **{doc.name}** created (docstatus=0). "
            "Review + submit is a human step."
            + _dod("create_so_draft", doc.name, verified=True,
                   extra={"folio": folio, "date_policy": date_policy}))


def _resolve_item(frappe, line):
    """Doctrine: family item AND ITEM_<lote> both count as matches; prefer the
    family item (what the reference set uses), fall back to ITEM_<lote>."""
    desc = (line.get("descripcion") or "").strip()
    lote = str(line.get("lote_real") or "").strip()
    fam = lote[:4] if len(lote) >= 4 else None
    if fam and frappe.db.exists("Item", fam):
        return fam
    if desc:
        by_desc = frappe.db.get_value("Item", {"item_name": ["like", f"%{desc[:30]}%"]}, "name")
        if by_desc:
            return by_desc
    if lote and frappe.db.exists("Item", f"ITEM_{lote}"):
        return f"ITEM_{lote}"
    return None


# --------------------------------------------------------------------------- #
# BOM — delegate to bom-agent (orchestrate, don't duplicate)
# --------------------------------------------------------------------------- #

def _stage_bom(frappe, data, c, execute):
    st = c["stages"]["bom"]
    if st["status"] == "OK":
        return (f"✅ **BOM already in place**: {', '.join(st['refs'])} — nothing to create."
                + (_dod("noop_bom_exists", st["refs"][0], verified=True) if execute else ""))
    line = (data.get("invoice_lines") or [{}])[0]
    lote = str(line.get("lote_real") or "")
    fam = lote[:4]
    cmd = f"bom plan create {fam} {line.get('descripcion', '')}".strip()
    body = [
        f"🧭 **BOM stage** — delegated to **bom-agent** (family {fam}).",
        f"- census: {st['status']} {st['note']}",
        f"- plan command: `@ai {cmd}`",
        "- execute (after Hugh gate): `@ai !create bom from tds <TDS for "
        f"{fam}>` — bom-agent enforces its own template/honesty gates; "
        "a template-missing refusal is the CORRECT result → record + route to Track A.",
    ]
    if execute:
        from raven_ai_agent.skills import get_router
        result = get_router().route(cmd) or {}
        body.append("\n**bom-agent replied:**\n\n" + (result.get("response") or "(no response)"))
    return "\n".join(body)


# --------------------------------------------------------------------------- #
# Batch AMB — delegate to amb_w_spc controller APIs
# --------------------------------------------------------------------------- #

BATCH_API = "amb_w_spc.sfc_manufacturing.doctype.batch_amb.batch_amb"

#: MariaDB's error "SAVEPOINT ... does not exist": the database has already undone the whole transaction
#: (a 1213 deadlock, or a 1020 that undid it), the savepoint with it.
SAVEPOINT_GONE = 1305


#: TASKS-446 item B.1 (lot app, decision 567): the lot app exempts a Lot that this migration marks from "one
#: Work Order, one Lot" (a legacy folio may carry several Lots of one Work Order, and that Work Order may
#: already have a Lot made by the button). The mark is a key of `doc.flags`, which no request can send; its
#: name is the lot app's constant, read from it so that the two apps cannot drift. None: a lot app without
#: the rule, nothing to mark.
def _migrated_lot_flag():
    try:
        from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb
    except ImportError:
        return None
    return getattr(batch_amb, "MIGRATED_LOT_FLAG", None)


def _folio_savepoint(folio):
    """The savepoint name of the batch stage of `folio` (TASKS-450 item D.4). Frappe sends it unquoted
    (`savepoint {name}`), so it is derived, never pasted: a fixed prefix and the first 16 hex digits of the
    SHA-256 of the folio's text. Only letters, digits and `_`, starts with a letter, 30 characters (a MariaDB
    identifier has at most 64), whatever the folio holds (letters, spaces, dashes, quotes, any length)."""
    return "migrate_folio_" + hashlib.sha256(str(folio).encode("utf-8")).hexdigest()[:16]


#: TASKS-453 item F.2 (decision 600, A2): the reason given when an exception nobody foresaw stopped the folio
#: (after the savepoint, outside the refusals the stage names). Fixed: no exception text in the reply.
FOLIO_STOPPED = "the command stopped on an unexpected failure, so it was undone"
#: TASKS-453 item F.4 (decision 602, A4): the reason given when the lot app refused a Lot's insert. Fixed, like
#: every refusal of the stage: the refusal's own text is not put in the reply (it can name another folio's
#: records, A5); it goes to the server's log (`_log_folio_failure`).
LOT_REFUSED = "the lot app refused to create it"


def _log_folio_failure(frappe, folio, error):
    """The exception behind a fixed reply, for whoever reads the server's log (not the channel, not the
    database: a log row would be rolled back with the folio). Never raises."""
    try:
        from raven_ai_agent.api.app_log import app_logger  # TASKS-490 A1

        app_logger(frappe).warning(
            f"folio {folio}, batch stage: {type(error).__name__}"
        )  # TASKS-493 A1: class only, no traceback
    except Exception:  # noqa: BLE001 — logging is best-effort
        pass


#: TASKS-453 item F.3 (decision 601, A3): only a holder of this role may EXECUTE the batch stage (insert Lots),
#: and (second read, finding 7) every other stage that writes (`EXECUTING_STAGES`); the plan (no `!`) stays
#: open. The role is a site step: this app creates it nowhere (no code, no fixture). Where the site has no such role, nobody holds it (Frappe gives Administrator every role that
#: EXISTS, `frappe.permissions.get_roles`), so every execute is refused.
LOT_MIGRATOR_ROLE = "AMB Lot Migrator"
#: TASKS-453, second read, finding 7 (decision 601: "the agent refuses execute without it"): the stages whose
#: execute writes (the Sales Order and COA drafts, the Lots) or has another agent write (the BOM stage routes to
#: bom-agent), each with the word the refusal names it by. `execute_stage` asks the role for all of them; the
#: batch stage asks it again itself, right before its savepoint.
EXECUTING_STAGES = {"sales_order": "sales order", "bom": "BOM", "batch_amb": "batch", "coa": "COA"}


def _lot_migrator_refusal_text(stage):
    return (
        f'only a user who holds the role "{LOT_MIGRATOR_ROLE}" may execute the {EXECUTING_STAGES[stage]} stage, '
        "so nothing was created"
    )


LOT_MIGRATOR_REFUSAL = _lot_migrator_refusal_text("batch_amb")


def _lot_migrator_refusal(folio, stage):
    """The reply to an execute of `stage` by a user without `LOT_MIGRATOR_ROLE`: one fixed sentence and the DoD
    block; nothing was read beyond the folio's JSON, nothing written."""
    return (
        f"🚫 **FOLIO {folio} NOT MIGRATED / FOLIO NO MIGRADO** — {_lot_migrator_refusal_text(stage)}."
        + _dod("refuse_no_lot_migrator_role", f"folio-{folio}:{stage}", verified=True)
    )


def _holds_lot_migrator_role(frappe):
    """True when the session user holds `LOT_MIGRATOR_ROLE` (`frappe.get_roles()`: the roles of
    `frappe.session.user`). Any failure to read the roles counts as not holding it."""
    try:
        return LOT_MIGRATOR_ROLE in (frappe.get_roles() or [])
    except Exception:  # noqa: BLE001 — no roles read, no execute
        return False


def _savepoint_gone(error):
    """True when `error` is the database's "SAVEPOINT ... does not exist" (`SAVEPOINT_GONE`)."""
    args = getattr(error, "args", None) or ()
    return bool(args) and args[0] == SAVEPOINT_GONE


def _l1_already_there(info):
    """A Lot of the folio this stage does not insert: its hierarchy is complete, or its L1 exists."""
    st = info["batch_amb"]
    return st["status"] == "OK" or bool(st["refs"])


def _folio_not_migrated(frappe, folio, savepoint, said_before, made, pending, lote, reason, out):
    """A refusal while executing the batch stage of `folio`: EVERYTHING this command inserted for the folio
    is rolled back to `savepoint` (taken before the first Lot), so the folio is migrated whole or not at all,
    and the reply says what was not migrated. A rollback TO A SAVEPOINT, because this stage may run inside a
    Raven Message's `after_insert` hook, where Frappe ignores `frappe.db.rollback()` / `commit()` without one
    (`_disable_transaction_control`). The messages the refused insert left in the message log are taken out
    (the reply says it). Not undone by a savepoint (Frappe's own note on `Database.savepoint`): callbacks
    queued for after the commit and jobs enqueued by the rolled-back inserts, and anything written outside
    the database.

    The rollback can find the savepoint gone (second read of TASKS-446, finding 2): the lot app turns a
    1213/1020 at some of its locking reads (the golden number's fence) into a refusal of its own, so this is
    reached after the database has already undone the whole transaction. Then the answer is the database's
    refusal, nothing kept (`_folio_refused_by_the_database`); any other failure of the rollback is raised.

    A 1213/1020 the stage sees as such (`frappe.QueryDeadlockError`, or raw) comes here too (TASKS-453 item
    F.2, decision 602, A6): the database has undone the savepoint with the transaction, so the rollback meets
    the 1305 and the answer is the database's refusal; one path for every refusal."""
    try:
        frappe.db.rollback(save_point=savepoint)
    except Exception as error:
        if not _savepoint_gone(error):
            raise
        return _folio_refused_by_the_database(frappe, folio, said_before, made, pending, lote, out)
    frappe.local.message_log = said_before
    return _folio_reply(folio, made, pending, lote, reason, out, op="rollback_folio_batch_amb")


def _folio_refused_by_the_database(frappe, folio, said_before, made, pending, lote, out):
    """The database refused a statement of the folio (1213 deadlock, or 1020 with snapshot isolation on): it
    has undone the WHOLE transaction already, the savepoint with it (a rollback to it would fail). Nothing of
    the folio is kept. On the chat path (`handle_raven_message`, Raven Message's `after_insert`) that
    transaction also held the user's own command message, so it is gone too (second read of TASKS-446,
    finding 3): the reply says so; the reply itself is written in a new transaction. Callbacks queued for
    after the commit by the undone inserts (realtime updates and the like) may still run when the request
    commits.

    The reply is one plain sentence and names no error class (TASKS-450 item D.4): the user is told what
    happened and what to do, not which exception the database driver raised."""
    frappe.local.message_log = said_before
    reason = (
        "the database undid the whole command, so nothing was kept; if the command came as a chat "
        "message, that message was undone too, so send the command again"
    )
    return _folio_reply(folio, made, pending, lote, reason, out, op="database_refused_folio_batch_amb")


def _folio_reply(folio, made, pending, lote, reason, out, op):
    """The reply of a folio not migrated. `pending`: the folio's Lots from the refused one on; those this
    stage does not insert (`_l1_already_there`) are not listed (second read of TASKS-446, finding 4)."""
    not_migrated = [lot for lot, _name in made]
    not_migrated += [lot for lot, info in pending if not _l1_already_there(info)]
    out = [line for line in out if "VERIFIED" not in line]  # those Lots are gone again
    refused = f"Lot `{lote}` was refused" if lote is not None else "the folio was refused"
    out.append(
        f"❌ **FOLIO {folio} NOT MIGRATED / FOLIO NO MIGRADO** — {refused}: {reason}. "
        "Everything this command created for the folio was rolled back. "
        f"Not migrated / no migrados: {', '.join(f'`{lot}`' for lot in not_migrated)}."
        + _dod(op, f"folio-{folio}:batch_amb", verified=True,
               # TASKS-453 item F.4 (decision 602, A5): a count, never the rolled-back records' names
               extra={"refused_lot": lote, "not_migrated": not_migrated,
                      "rolled_back_count": len(made)})
    )
    return "\n".join(out)


def _stage_batch_amb(frappe, folio, data, c, execute):
    header = data["invoice_header"]
    out = []
    lots = list(c["lots"].items())
    # TASKS-446 item B.1: one folio, one unit: every Lot of it goes in, or none
    savepoint = _folio_savepoint(folio)
    said_before = list(getattr(frappe.local, "message_log", None) or [])
    made = []  # (lote, Batch AMB name) inserted by this command, in order
    if not execute:
        return _batch_amb_lots(frappe, folio, data, c, lots, out, execute, None, None)
    if not _holds_lot_migrator_role(frappe):
        # TASKS-453 item F.3 (decision 601, A3): before the savepoint, nothing sent to the database
        return _lot_migrator_refusal(folio, "batch_amb")
    frappe.db.savepoint(savepoint)
    # TASKS-453 item F.2 (decision 600, A2): from the savepoint on, ANY exception rolls the folio back to it
    # and is answered with a fixed sentence; the stage never returns with Lots inserted and the savepoint
    # neither released nor rolled back to. `at`: the Lot being worked on, for the reply; `settled`: a refusal
    # already rolled back (an exception out of that rollback is raised, as `_folio_not_migrated` says).
    at = {"pending_from": 0, "lote": None, "settled": False}

    def not_migrated(pending_from, lote, reason):
        at["settled"] = True
        return _folio_not_migrated(
            frappe, folio, savepoint, said_before, made, lots[pending_from:], lote, reason, out
        )

    try:
        reply = _batch_amb_lots(frappe, folio, data, c, lots, out, execute, made, not_migrated, at)
        if not at["settled"]:
            at["lote"] = None  # every Lot went in: a failure now is the folio's, not one Lot's
            frappe.db.release_savepoint(savepoint)
        return reply
    except Exception as error:
        if at["settled"]:
            raise
        _log_folio_failure(frappe, folio, error)
        return not_migrated(at["pending_from"], at["lote"], FOLIO_STOPPED)


def _batch_amb_lots(frappe, folio, data, c, lots, out, execute, made, not_migrated, at=None):
    """The Lots of `folio`, one by one: the plan, and when executing, the L1 insert of each (inside the
    savepoint of `_stage_batch_amb`, which handles any exception). A refusal returns `not_migrated(...)`."""
    flag = _migrated_lot_flag() if execute else None
    for index, (lote, info) in enumerate(lots):
        if at is not None:
            at["pending_from"], at["lote"] = index, lote
        st = info["batch_amb"]
        cs = info["c_source"]
        out.append(f"### Lot {lote}")
        if st["status"] == "OK":
            # TASKS-453 item F.4 (A5): the counts only; the census's records are found by golden-number
            # variants, so they may be another folio's
            out.append(f"✅ hierarchy complete: {st['note']}")
            continue
        out += [
            f"- census: {st['status']} — {st['note'] or 'no Batch AMB'}",
            f"- container source: **{cs['source']}** → {cs.get('count')} container(s)"
            + (f" ({cs.get('note')})" if cs.get("note") else ""),
            "- sequence (each step Hugh-gated, drafts only):",
            f"  1. L1 golden batch `{lote}` via Batch AMB insert "
            "(controller mints/validates golden on save)",
            f"  2. `{BATCH_API}.create_child_batch(parent, '2')` → L2 sub-lot",
            f"  3. `{BATCH_API}.create_child_batch(l2, '3')` → L3 container batch",
            f"  4. `{BATCH_API}.generate_serial_numbers(l3, quantity={cs.get('count') or '?'})`"
            " → container/serial children",
            "  5. projection flag is ON on dev → native Batch should auto-emit; "
            "VERIFY with `bench batch-amb-reconcile` — any orphan/drift is a task-#9 "
            "finding to REPORT, never patch silently.",
        ]
        if execute:
            if st["refs"]:
                out.append("↳ L1 exists; per-step child/serial execution stays Hugh-gated "
                           "— run the numbered API calls one gate at a time.")
                continue
            item = _resolve_item(frappe, (data.get("invoice_lines") or [{}])[0])
            if not item:
                return not_migrated(index, lote, "no Item resolvable for the L1 batch")
            # W1 / R-ID-1 (O-1 hybrid): every folio migration is a MIGRATED lot —
            # its legacy golden (lote_real) is kept VERBATIM, never WO-derived.
            # Link the censused WO when one exists (Lesson-One pattern); a WO-less
            # migrated lot (e.g. a pre-ERPNext blend) anchors via the Sales Order
            # directly (work_order_ref is Native-only mandatory after amb_w_spc
            # W1). Refuse only when there is no business anchor at all.
            wo_refs = c["stages"]["work_order"]["refs"]
            so_refs = c["stages"]["sales_order"]["refs"]
            if not wo_refs and not so_refs:
                return not_migrated(index, lote, "a migrated Batch AMB needs a business anchor: neither a "
                                    "Work Order nor a Sales Order is censused for this folio; migrate the "
                                    "WO or SO stage first")
            doc = frappe.new_doc("Batch AMB")
            doc.custom_batch_origin = "Migrated"   # legacy golden kept verbatim (never re-minted)
            if flag:
                # TASKS-446 item B.1: exempt from "one Work Order, one Lot" (every other rule still runs)
                doc.flags[flag] = True
            if wo_refs:
                doc.work_order_ref = wo_refs[0]
            if so_refs:
                doc.sales_order_related = so_refs[0]
            doc.item_code = item
            doc.custom_golden_number = lote
            doc.batch_id = lote
            doc.custom_batch_level = "1"
            doc.planned_qty = float((data.get("invoice_lines") or [{}])[0].get("cantidad") or 0)
            try:
                doc.insert()
            except Exception as error:  # noqa: BLE001 — any refusal of the insert ends the folio, rolled back
                # a 1213/1020 too (A6): the rollback meets the 1305 and answers with the database's refusal
                _log_folio_failure(frappe, folio, error)
                return not_migrated(index, lote, LOT_REFUSED)
            verified = _verify_row("Batch AMB", doc.name)
            if verified:
                made.append((lote, doc.name))
                at["pending_from"] = index + 1  # this Lot is in `made` from here on
                # W1: record FoxPro provenance (invoice folio) on the migrated
                # batch — best-effort, never blocks the migration.
                try:
                    from amb_w_spc.sfc_manufacturing.doctype.batch_amb.batch_amb import (
                        add_migration_provenance_row,
                    )
                    prov = frappe.get_doc("Batch AMB", doc.name)
                    add_migration_provenance_row(prov, folios=[str(folio)])
                    prov.save()
                except Exception as e:
                    _log_folio_failure(frappe, folio, e)
                    if isinstance(e, frappe.QueryDeadlockError) or not _verify_row("Batch AMB", doc.name):
                        # a 1213/1020, raw, or turned by the lot app into a refusal of its own (second
                        # read of TASKS-446, finding 2): the database has undone the whole transaction,
                        # this Lot with it; the rollback meets the 1305 (A6)
                        return not_migrated(index + 1, lote, FOLIO_STOPPED)
                    # visible skip note (sandbox review PR-2 note 2): the batch is
                    # created OK; only the provenance row was skipped.
                    out.append("- ⚠️ provenance row skipped — "
                               "batch created OK; record the FoxPro folios manually.")
                out.append(f"✅ **VERIFIED**: L1 Batch AMB **{doc.name}** created (draft)."
                           + _dod("create_batch_amb_l1", doc.name, verified=True,
                                  extra={"lote": lote, "c_source": cs["source"]}))
            else:
                return not_migrated(index, lote, "insert() returned but no row")
    if not execute:
        out.append(f"\n🔍 _Plan only — nothing was created._ Execute L1 with "
                   f"`@ai !migrate folio {folio} stage batch`")
    return "\n".join(out) if out else "❔ folio has no lots to batch."


# --------------------------------------------------------------------------- #
# COA — readings -> COA AMB2 draft linked to Batch AMB
# --------------------------------------------------------------------------- #

def _stage_coa(frappe, folio, data, c, execute):
    coa_data = data.get("coa_data") or {}
    if not coa_data:
        return ("ℹ️ folio carries no coa_data — stage N/A."
                + (_dod("noop_no_coa_data", f"folio-{folio}", verified=True) if execute else ""))
    out = []
    for lote, cd in coa_data.items():
        revs = cd.get("revisions") or []
        n_read = sum(len(r.get("readings") or []) for r in revs)
        batch_refs = (c["lots"].get(lote) or {}).get("batch_amb", {}).get("refs") or []
        out += [
            f"### COA for lot {lote}",
            f"- {len(revs)} revision(s), {n_read} reading(s) in FoxPro extract",
            f"- Batch AMB link target: {batch_refs[0] if batch_refs else '❌ none — create batch stage first'}",
            "- path: COA AMB2 draft (amb_w_tds) with batch_reference set; readings map "
            "into the COA test child rows; validation stays with the COA AMB2/QI workflow.",
        ]
        if execute:
            if not batch_refs:
                out.append("🚫 **REFUSED** — no Batch AMB to link; run the batch stage first."
                           + _dod("refuse_no_batch_for_coa", f"folio-{folio}:{lote}", verified=True))
                continue
            if frappe.db.exists("COA AMB2", {"batch_reference": batch_refs[0]}):
                existing = frappe.db.get_value("COA AMB2", {"batch_reference": batch_refs[0]}, "name")
                out.append(f"✅ COA AMB2 **{existing}** already linked — nothing to create."
                           + _dod("noop_coa_exists", existing, verified=True))
                continue
            # product_item is mandatory on COA AMB2 (gate-COA finding
            # 2026-07-06): the COA extract's own product_code is the truth,
            # fall back to the lot batch's item, refuse if neither is an Item.
            product = next((r.get("product_code") for r in revs
                            if r.get("product_code")
                            and frappe.db.exists("Item", r.get("product_code"))), None)
            if not product:
                batch_item = frappe.db.get_value("Batch AMB", batch_refs[0], "item_code")
                if batch_item and frappe.db.exists("Item", batch_item):
                    product = batch_item
            if not product:
                out.append("🚫 **REFUSED / RECHAZADO** — no Item for COA product "
                           "(tried extract product_code + batch item); route to Track A."
                           + _dod("refuse_no_coa_product_item", f"folio-{folio}:{lote}",
                                  verified=True))
                continue
            doc = frappe.new_doc("COA AMB2")
            doc.batch_reference = batch_refs[0]
            doc.product_item = product
            doc.insert()
            verified = _verify_row("COA AMB2", doc.name)
            if verified:
                out.append(f"✅ **VERIFIED**: COA AMB2 draft **{doc.name}** created; readings "
                           "load is the next gated step."
                           + _dod("create_coa_draft", doc.name, verified=True))
            else:
                out.append("❌ **NOT CREATED / NO SE CREÓ** — insert() returned but no row."
                           + _dod("create_coa_draft", doc.name or "-", verified=False))
    if not execute:
        out.append(f"\n🔍 _Plan only._ Execute with `@ai !migrate folio {folio} stage coa`")
    return "\n".join(out)


def parse_stage_command(query):
    """'[!]migrate folio 752 [stage so] [date-policy=historical]' -> parts."""
    q = query.strip()
    execute = q.lstrip().startswith("!")
    q = q.lstrip("!").strip()
    m = re.search(r"\bfolio\s+(\d+)", q, re.IGNORECASE)
    if not m:
        return None
    folio = int(m.group(1))
    sm = re.search(r"\bstage\s+([a-z_]+)", q, re.IGNORECASE)
    stage = sm.group(1).lower() if sm else None
    pm = re.search(r"date-?policy\s*=\s*(\w+)", q, re.IGNORECASE)
    policy = pm.group(1).lower() if pm else None
    return {"folio": folio, "stage": stage, "execute": execute, "date_policy": policy}
