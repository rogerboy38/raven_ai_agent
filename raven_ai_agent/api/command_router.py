"""
Command Router - Autonomy + Workflow Command Dispatch
Split from agent.py - Phase 2 Optimization + Phase 3 Quality Management + Phase 4 Analytics

Contains: CommandRouterMixin with autonomy determination and workflow command execution.
"""
import frappe
from raven_ai_agent.api.app_log import app_logger  # TASKS-490 A1
from raven_ai_agent.api import chat_guard
import re
import urllib.parse
from typing import Optional, Dict


class CommandRouterMixin:
    """
    Mixin that adds command routing and autonomy level determination.
    Requires: self.user
    Expects WorkflowExecutor to be available via raven_ai_agent.api.workflows
    """

    def determine_autonomy(self, query: str) -> int:
        """Karpathy Protocol: Determine appropriate autonomy level"""
        query_lower = query.lower()

        # Level 3 keywords (dangerous operations)
        if any(word in query_lower for word in ["delete", "cancel", "submit", "create invoice", "payment"]):
            return 3

        # Level 2 keywords (modifications/workflow + quality management + analytics)
        if any(word in query_lower for word in ["update", "change", "modify", "set", "add", "convert", "create", "confirm",
                                                  "quality", "calidad", "nc", "capa", "sop", "audit", "training",
                                                  "dashboard", "tablero", "trend", "report", "reporte", "alert", "alerta"]):
            return 2

        # Default to Level 1 (read-only)
        return 1

    # TASKS-501 A1/A4: the workflow commands that write, as whole commands
    # (``chat_guard.fullmatch``: the command must be the whole message, words
    # separated by spaces, any case). Anything else does not write here.
    # TASKS-501 A6 (VM3 minor 1): a quotation name in its real shape (series,
    # year, number, an amendment), never words joined after the prefix
    _QTN = r"(?P<qtn>SAL-QTN-\d{4}-\d+(?:-\d+)?|QTN-\d+(?:-\d+)*)"
    _SO = r"(?P<so>(?:SAL-ORD-\d+-\d+|SO-\d{3,5})(?:-\S.*)?)"
    _BOM = r"(?P<bom>BOM-\S+)"
    WORKFLOW_GRAMMAR = (
        ("submit_quotation", r"submit quotation " + _QTN),
        ("so_from_quotation", r"(?:create )?sales order from (?:quotation )?" + _QTN),
        ("submit_sales_order", r"submit sales order " + _SO),
        ("work_orders_from_so", r"(?:create )?work orders? from (?:sales order )?" + _SO),
        ("delivery_from_so", r"(?:create )?delivery note from (?:sales order )?" + _SO),
        ("complete_workflow", r"complete workflow " + _QTN + r"(?P<dry> (?:--dry-run|dry run))?"),
        ("submit_bom", r"submit bom " + _BOM),
        ("bom_for_batch", r"create bom for (?:batch|lote) (?P<batch>\S+)"),
    )

    def _workflow_command(self, command: str):
        """(command id, match) of the first grammar line the whole command
        matches, or (None, None)."""
        for cmd_id, pattern in self.WORKFLOW_GRAMMAR:
            m = chat_guard.fullmatch(pattern, command)
            if m:
                return cmd_id, m
        return None, None

    @staticmethod
    def _resolve_so(token: str) -> str:
        """The Sales Order a typed SO token means (names carry the customer
        after the number). Only a name the author may read is returned; an
        unknown one is returned as typed, so its read check refuses it with
        the same sentence as a refused one."""
        token = (token or "").strip()
        m = re.match(r"(SAL-ORD-\d+-\d+|SO-\d{3,5})", token, re.IGNORECASE)
        if not m:
            return token
        if token.upper() != m.group(1).upper():
            return token  # a full name was typed
        try:
            full = frappe.db.get_value(
                "Sales Order", {"name": ["like", f"{m.group(1).upper()}%"], "docstatus": ["!=", 2]}, "name")
        except Exception:
            full = None
        return full or m.group(1).upper()

    def _run_gated(self, confirmed, cmd_id, args, canonical, plan, rights, run):
        """Rights first (every check in ``rights``), then the confirmation
        (``chat_guard.gate``), then ``run``. A refusal is the one sentence."""
        try:
            for doctype, ptype, doc in rights:
                chat_guard.require(doctype, ptype, doc)
            reply = chat_guard.gate(confirmed, cmd_id, args, canonical, plan)
            if reply is not None:
                return {"success": True, "plan": True, "exact": True, "message": reply}
            result = run()
            # TASKS-502 A7.3: a whole command of the grammar, on the document
            # it names: the one route that may be labelled HIGH
            if isinstance(result, dict):
                result = dict(result, exact=True)
            return result
        except chat_guard.ChatRefused as refused:
            return {"success": False, "error": str(refused)}

    def execute_workflow_command(self, query: str, channel_id: str = "", confirm: bool = False) -> Optional[Dict]:
        """Parse and execute workflow commands.

        TASKS-501 A1/A4: a command that writes runs only when the whole
        command matches its grammar, the author holds the rights it needs,
        and it was confirmed: the ``!`` prefix at the start, or a bare
        ``confirm`` / ``confirmar`` replayed by the chat entry. A confirm word
        inside other text confirms nothing. ``confirm`` is kept for old
        callers and ignored: only the prefix confirms."""
        confirmed, command = chat_guard.split_confirm(query)
        # TASKS-527: the read-only Branch 0 audit; nothing to confirm or store
        from raven_ai_agent.api.handlers import branch0_audit
        if branch0_audit.target(command) is not None:
            # TASKS-528: marked, so no wrapper puts the autonomy prefix before its first line
            return {"success": True, "message": branch0_audit.safe_answer(command), "branch0_audit": True}
        query = command
        query_lower = query.lower()
        app_logger().info(f"[Workflow] Checking query: {len(query or '')} chars, confirm: {bool(confirmed)}")  # TASKS-493 R5

        try:
            from raven_ai_agent.api.workflows import WorkflowExecutor
        except ImportError:
            app_logger().info("[Workflow] Workflows disabled")
            return None

        executor = WorkflowExecutor(self.user)

        # R6: Validate pipeline (read) - handle partial numeric names too
        if re.search(r"\bvalidate\b|\bcheck pipeline\b", query_lower):
            # Check for full quotation names OR partial numeric names (like 0753)
            validate_match = re.search(r'(SAL-QTN-[\w-]+|QTN-[\w-]+|\d{3,5})', query, re.IGNORECASE)
            if validate_match:
                target = validate_match.group(1)
                # If it's numeric-only, resolve it
                if target.isdigit():
                    from raven_ai_agent.utils.doc_resolver import resolve_document_name_safe
                    resolved = resolve_document_name_safe("Quotation", target)
                    if resolved:
                        target = resolved
                target = target.upper() if not target.isdigit() else target
                refused = chat_guard.refusal("Quotation", "read", target)  # TASKS-501 A1
                if refused:
                    return {"success": False, "error": refused}
                try:
                    from raven_ai_agent.api.truth_hierarchy import validate_pipeline, format_pipeline_validation
                    result = validate_pipeline(target)
                    return {"success": True, "message": format_pipeline_validation(result)}
                except ImportError:
                    return {"success": False, "error": "Pipeline validation requires truth_hierarchy module."}
                except Exception as e:
                    return {"success": False, "error": f"Validation error: {str(e)}"}
            # If no match but validate is in query, fall through to WorkflowOrchestrator help

        cmd_id, m = self._workflow_command(query)

        if cmd_id == "submit_quotation":
            qtn = m.group("qtn").upper()
            return self._run_gated(
                confirmed, cmd_id, {"qtn": qtn}, f"submit quotation {qtn}",
                f"Plan: submit Quotation {qtn}. / Plan: validar la cotización {qtn}.",
                [("Quotation", "read", qtn), ("Quotation", "submit", qtn)],
                lambda: executor.submit_quotation(qtn, confirm=True))

        if cmd_id == "so_from_quotation":
            qtn = m.group("qtn").upper()
            return self._run_gated(
                confirmed, cmd_id, {"qtn": qtn}, f"sales order from quotation {qtn}",
                f"Plan: create a draft Sales Order from Quotation {qtn}. / "
                f"Plan: crear una orden de venta (borrador) desde la cotización {qtn}.",
                [("Quotation", "read", qtn), ("Sales Order", "create", None)],
                lambda: executor.create_sales_order_from_quotation(qtn, confirm=True))

        if cmd_id == "submit_sales_order":
            try:  # TASKS-517 F1: a replay acts on the planned order itself
                so = chat_guard.planned("Sales Order", m.group("so"), self._resolve_so)
            except chat_guard.ChatRefused as refused:
                return {"success": False, "error": str(refused)}
            return self._run_gated(
                confirmed, cmd_id, {"so": so}, f"submit sales order {so}",
                f"Plan: submit Sales Order {so}. / Plan: validar la orden de venta {so}.",
                [("Sales Order", "read", so), ("Sales Order", "submit", so)],
                lambda: executor.submit_sales_order(so, confirm=True))

        if cmd_id == "work_orders_from_so":
            try:  # TASKS-517 F1: a replay acts on the planned order itself
                so = chat_guard.planned("Sales Order", m.group("so"), self._resolve_so)
            except chat_guard.ChatRefused as refused:
                return {"success": False, "error": str(refused)}
            return self._run_gated(
                confirmed, cmd_id, {"so": so}, f"work orders from sales order {so}",
                f"Plan: create draft Work Orders for the items of Sales Order {so}. / "
                f"Plan: crear órdenes de trabajo (borrador) para las partidas de la orden de venta {so}.",
                [("Sales Order", "read", so), ("Work Order", "create", None)],
                lambda: executor.create_work_orders_from_sales_order(so, confirm=True))

        if cmd_id == "delivery_from_so":
            try:  # TASKS-517 F1: a replay acts on the planned order itself
                so = chat_guard.planned("Sales Order", m.group("so"), self._resolve_so)
            except chat_guard.ChatRefused as refused:
                return {"success": False, "error": str(refused)}
            lots = ", ".join(chat_guard.plan_lot_items("Sales Order", so))  # TASKS-511 F9
            return self._run_gated(
                confirmed, cmd_id, {"so": so}, f"delivery note from sales order {so}",
                (f"Plan: from Sales Order {so}, create {chat_guard.DN_DRAFT_EN.format(items=lots)}. / "
                 f"Plan: desde la orden de venta {so}, crear {chat_guard.DN_DRAFT_ES.format(items=lots)}.")
                if lots else
                f"Plan: create a Delivery Note from Sales Order {so} and submit it "
                f"(stock leaves the warehouse). / Plan: crear una nota de entrega desde la "
                f"orden de venta {so} y validarla (sale inventario del almacén).",
                [("Sales Order", "read", so), ("Delivery Note", "create", None),
                 ("Delivery Note", "submit", None)],
                lambda: executor.create_delivery_note_from_sales_order(so, confirm=True))

        if cmd_id == "complete_workflow":
            qtn = m.group("qtn").upper()
            if m.group("dry"):
                from raven_ai_agent.api.workflows import complete_workflow_to_invoice
                try:
                    chat_guard.require("Quotation", "read", qtn)
                except chat_guard.ChatRefused as refused:
                    return {"success": False, "error": str(refused)}
                return complete_workflow_to_invoice(qtn, dry_run=True)
            from raven_ai_agent.api.workflows import complete_workflow_to_invoice
            lots = ", ".join(chat_guard.plan_lot_items("Quotation", qtn))  # TASKS-511 F9
            dn_en = (f"create {chat_guard.DN_DRAFT_EN.format(items=lots)}" if lots else
                     "create and submit a Delivery Note (stock leaves the warehouse)")
            dn_es = (f"crear {chat_guard.DN_DRAFT_ES.format(items=lots)}" if lots else
                     "crear y validar una nota de entrega (sale inventario)")
            return self._run_gated(
                confirmed, cmd_id, {"qtn": qtn}, f"complete workflow {qtn}",
                f"Plan: from Quotation {qtn}: submit it, create and submit a Sales Order, "
                f"create Work Orders, {dn_en}, create a draft Sales Invoice. / Plan: desde la "
                f"cotización {qtn}: validarla, crear y validar una orden de venta, crear órdenes "
                f"de trabajo, {dn_es}, crear una factura (borrador).",
                [("Quotation", "read", qtn), ("Quotation", "submit", qtn),
                 ("Sales Order", "create", None), ("Sales Order", "submit", None),
                 ("Work Order", "create", None), ("BOM", "read", None),
                 ("Delivery Note", "create", None), ("Delivery Note", "submit", None),
                 ("Sales Invoice", "create", None)],
                # TASKS-501 F9: every step's right (the Work Orders and the
                # BOMs they read included) before step 1
                lambda: complete_workflow_to_invoice(qtn, dry_run=False))

        # Workflow status (read)
        if re.search(r"\bworkflow status\b|\btrack order\b|\btrack workflow\b", query_lower):
            q_match = re.search(r'(SAL-QTN-\d+-\d+)', query, re.IGNORECASE)
            so_match2 = re.search(r'(SAL-ORD-\d+-\d+)', query, re.IGNORECASE)
            return executor.get_workflow_status(
                quotation_name=q_match.group(1).upper() if q_match else None,
                so_name=so_match2.group(1).upper() if so_match2 else None
            )

        if cmd_id == "submit_bom":
            bom_name = urllib.parse.unquote(m.group("bom"))
            return self._submit_bom(confirmed, bom_name)

        if cmd_id == "bom_for_batch":
            return self._bom_for_batch(confirmed, m.group("batch").upper())

        # === DISPATCH TO HANDLER MODULES ===
        # TASKS-501 A4: the handler modules write only on a confirmed command
        # (the ``!`` prefix, or ``confirm`` / ``confirmar`` replaying the
        # stored command once): the scope carries that answer to every
        # write site's ``guard``, which also asks the author's right there.
        # A handler's preview stores the command (this route, this author and
        # channel, once, 10 minutes); a refusal answers its sentence.
        return self._dispatch_handlers(query, query_lower, confirmed)

    _HANDLERS = (
        "_handle_manufacturing_commands", "_handle_bom_commands", "_handle_web_search_commands",
        "_handle_sales_commands", "_handle_quotation_commands", "_handle_quality_commands",
        "_handle_analytics_commands",
    )

    def _dispatch_handlers(self, query: str, query_lower: str, confirmed: bool):
        scope = chat_guard.current()
        if scope is not None and confirmed:
            scope.confirmed = True
        # TASKS-517 F1 / TASKS-519 F3: set by the sales and manufacturing handlers
        self._planned_so = self._planned_customer = self._planned_bom = None
        try:
            for name in self._HANDLERS:
                handler = getattr(self, name)
                if name == "_handle_web_search_commands":
                    result = handler(query, query_lower)
                else:
                    result = handler(query, query_lower, is_confirm=confirmed)
                if result is None:
                    continue
                if isinstance(result, dict) and result.get("requires_confirmation") and scope is not None:
                    canonical = re.sub(r"\s+", " ", query).strip()
                    args = {"handler": name}
                    if getattr(self, "_planned_so", None):
                        args["so"] = self._planned_so  # TASKS-517 F1: the order the plan named
                    if getattr(self, "_planned_customer", None):
                        args["customer"] = self._planned_customer  # TASKS-517 F1: the customer it named
                    if getattr(self, "_planned_bom", None):
                        args["bom"] = self._planned_bom  # TASKS-519 F3: the BOM it showed
                    stored = chat_guard.store("handler", args, canonical)
                    hint = chat_guard.after_store(stored)  # TASKS-501 H6: SUPERSEDED when not kept
                    result = dict(result)
                    result["preview"] = f"{result.get('preview', '')}\n\n{hint}"
                return result
        except chat_guard.ChatRefused as refused:
            return {"success": False, "error": str(refused)}
        return None

    # ---- TASKS-501 A2/A4: BOM writes reached by the workflow grammar ----

    def _submit_bom(self, confirmed: bool, bom_name: str) -> Dict:
        """``submit bom <name>``: a draft BOM, or else a BOM Creator of that
        name. Read and submit on that one document first (missing and
        refused alike), then the confirmation."""
        is_bom = chat_guard.may("BOM", "read", bom_name)
        doctype = "BOM" if is_bom else "BOM Creator"

        def run():
            if doctype == "BOM":
                bom_doc = frappe.get_doc("BOM", bom_name)
                if bom_doc.docstatus == 1:
                    return {"success": False, "error": f"BOM '{bom_name}' is already submitted."}
                if bom_doc.docstatus == 2:
                    return {"success": False, "error": f"BOM '{bom_name}' is cancelled (docstatus=2). Cannot submit."}
                chat_guard.guard("BOM", "submit", bom_doc)
                bom_doc.submit()
                return {
                    "success": True,
                    "message": f"✅ BOM '{bom_name}' submitted successfully!\n\n"
                               f"  Item: {bom_doc.item}\n"
                               f"  Qty: {bom_doc.quantity} {bom_doc.uom}\n"
                               f"  Items: {len(bom_doc.items)}\n"
                               f"  Status: Submitted"
                }
            from raven_ai_agent.agents.bom_creator_agent import submit_bom_creator_internal as submit_bom_creator
            chat_guard.guard("BOM Creator", "submit", bom_name)
            result = submit_bom_creator(bom_name)
            if result.get("success"):
                return {"success": True,
                        "message": result.get("message", f"✅ BOM Creator '{bom_name}' submitted successfully!")}
            return {"success": False, "error": result.get("error", "BOM Creator submit failed.")}

        return self._run_gated(
            confirmed, "submit_bom", {"bom": bom_name}, f"submit bom {bom_name}",
            f"Plan: submit {doctype} {bom_name}. / Plan: validar {doctype} {bom_name}.",
            [(doctype, "read", bom_name), (doctype, "submit", bom_name)],
            run)

    def _bom_for_batch(self, confirmed: bool, batch_name: str) -> Dict:
        """``create bom for batch <Batch AMB>``: a draft BOM Creator for that
        Batch AMB (the lot record; no stock Batch is made). The checked
        agent asks read on the Batch AMB and on every document its body
        finds, and create on BOM Creator."""
        def run():
            from raven_ai_agent.agents.bom_creator_agent import create_bom_for_batch_internal as create_bom_for_batch
            chat_guard.guard("BOM Creator", "create")
            try:
                result = create_bom_for_batch(batch_name)
            except frappe.PermissionError as refused:
                return {"success": False, "error": str(refused)}
            if result.get("success"):
                return {"success": True,
                        "message": result.get("message", f"✅ BOM created for batch '{batch_name}'")}
            return {"success": False, "error": result.get("error", "Failed to create BOM for batch")}

        return self._run_gated(
            confirmed, "bom_for_batch", {"batch": batch_name}, f"create bom for batch {batch_name}",
            f"Plan: create a draft BOM Creator for Batch AMB {batch_name}. / "
            f"Plan: crear un BOM Creator (borrador) para el Batch AMB {batch_name}.",
            [("Batch AMB", "read", batch_name), ("BOM Creator", "create", None)],
            run)
