"""TASKS-527: ``auditar rama 0 <pedido o plan>`` / ``audit rama 0 <order or plan>``.

A read-only chat command that audits Branch 0 (planning) on stored fields and
answers ONE Spanish plain-text message: the state R0.x reached without a gap,
the next step and its role, the lines that are not OK grouped D/P/S/I with
their check ids, "<n> revisiones correctas".

Fixtures (invented names in real shapes) for each demand of the letter:
a Draft order; submitted orders and a Draft plan with sub-assembly and
material rows; a submitted plan with Work Orders (one with an empty plant,
one with a wrong target, one not Scheduled); two orders consolidated into
one row. Each asserts the exact state and the exact check ids.

Rules 1-7 of the letter, each a test: no write (every faked DocType's rows,
documents and cache keys before/after; spies on every write call), no
provider reached (a spy on every provider/model entry point; the suite runs
under the egress guard), no read on Production Plan, no agent role, no
amount and no person in any answer, exact names only, the whitelist (112 /
4 guest; 110 / 2 after TASKS-553 item 3) and no stored plan.

DB-free (tests/conftest.py, tests/t501_fakes.py).
"""

import copy
import json
import re
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from t501_fakes import AUTHOR, FakeDoc, V1Chat, World, fake_module

SETTINGS = "AMB Plan Work Order Defaults"
WORKFLOW = "Production Plan Confirmation"
SO1 = "SAL-ORD-2026-00012-Cliente Ficticio SA de CV"
SO2 = "SAL-ORD-2026-00013-Cliente Ficticio SA de CV"
SO_DRAFT = "SAL-ORD-2026-00020-Comercializadora Inventada S de RL"
PLAN = "MFG-PP-2026-00031"
PLAN_C = "MFG-PP-2026-00032"
WO_PT, WO_MX, WO_GEL = "MFG-WO-2026-00101", "MFG-WO-2026-00102", "MFG-WO-2026-00103"
MR = "MAT-MR-2026-00044"
PT, MX, GEL, RM = "PT-ALOE-200X-25KG", "MX-ALOE-POLVO-200X", "GEL-ALOE-1X", "MP-MALTODEXTRINA"
CUSTOMER = "Cliente Ficticio SA de CV"
PLANNER = "planner.t527@example.invalid"
PRODUCER = "producer.t527@example.invalid"
QUALITY = "quality.t527@example.invalid"
SELLER = "seller.t527@example.invalid"
PEOPLE = (AUTHOR, PLANNER, PRODUCER, QUALITY, SELLER, "Pedro Inventado Pérez")
MONEY = ("98765.43", "1234.5", "4321.09", "$", "MXN", "USD")


# ------------------------------------------------------------------ world ----

def _match(row, filters):
    for field, cond in (filters or {}).items():
        value = row.get(field)
        if isinstance(cond, (list, tuple)):
            op, arg = cond[0], cond[1]
            if op == "in":
                if value not in arg:
                    return False
            elif op == "!=":
                if value == arg:
                    return False
            elif op == "like":  # supported so that a loose lookup is caught by its assertion, not by the fake
                if not re.fullmatch(re.escape(arg).replace("%", ".*"), str(value or ""), re.I):
                    return False
            elif op == "is":
                if (arg == "set") != bool(value):
                    return False
            else:
                raise AssertionError(f"filter operator not expected here: {op!r}")
        elif value != cond:
            return False
    return True


class AuditDoc(FakeDoc):
    def add_comment(self, *a, **kw):
        self._rec("add_comment", kw)

    def set(self, *a, **kw):
        self._rec("set", {"args": a})

    def run_method(self, *a, **kw):
        self._rec("run_method", {"args": a})


class AuditWorld(World):
    """``World`` with tables: ``get_all`` / ``count`` / ``get_value`` answer
    from stored rows (child rows carry ``parent``/``parenttype``), and roles
    per user."""

    def __init__(self, monkeypatch, **kw):
        super().__init__(monkeypatch, **kw)
        import frappe

        self.tables = {}
        self.user_roles = {AUTHOR: ["AI Agent User", "Planeacion"]}
        self.get_all_calls = []
        m = monkeypatch
        m.setattr(frappe, "get_all", MagicMock(side_effect=self._get_all), raising=False)
        m.setattr(frappe, "get_list", MagicMock(side_effect=self._get_all), raising=False)
        m.setattr(frappe, "get_roles", MagicMock(side_effect=lambda user=None, *a, **k: list(
            self.user_roles.get(user or AUTHOR, []))), raising=False)
        self.db.count = MagicMock(side_effect=lambda dt, filters=None, *a, **k: len(
            [r for r in self.tables.get(dt, []) if _match(r, filters)]))
        self.db.exists = MagicMock(side_effect=self._exists_ci)
        # every write door the code could reach
        self.enqueue = MagicMock(side_effect=lambda *a, **k: self.writes.append(("enqueue", None, None, k)))
        m.setattr(frappe, "enqueue", self.enqueue, raising=False)
        m.setattr(frappe, "publish_realtime", MagicMock(side_effect=lambda *a, **k: self.writes.append(
            ("publish_realtime", None, None, k))), raising=False)
        m.setattr(frappe, "sendmail", MagicMock(side_effect=lambda *a, **k: self.writes.append(
            ("sendmail", None, None, k))), raising=False)
        self.db.delete = MagicMock(side_effect=lambda *a, **k: self.writes.append(("db.delete", a, None, k)))
        self.db.insert = MagicMock(side_effect=lambda *a, **k: self.writes.append(("db.insert", a, None, k)))
        self.db.sql = MagicMock(side_effect=lambda *a, **k: self.writes.append(("db.sql", a, None, k)) or [])
        self.db.commit = MagicMock(side_effect=lambda *a, **k: self.writes.append(("commit", None, None, k)))
        m.setattr(frappe, "get_doc", MagicMock(side_effect=self._get_doc2), raising=False)
        # Meta.get_permlevel_access: the levels a user's roles may read on a DocType
        self.level_roles = {("Warehouse", 0): {"Planeacion", "Manufacturing User", "Manufacturing Manager",
                                               "Quality Manager", "Stock User"},
                            ("Warehouse", 1): {"Planeacion", "Manufacturing User", "Manufacturing Manager",
                                               "Quality Manager", "Stock User"}}
        self.meta_calls = []
        self.missing_fields = set()  # (doctype, fieldname) not installed on the site
        self.track_changes = {"Production Plan": 1}  # the warehouse app's enable turns it on (TASKS-528)
        m.setattr(frappe, "get_meta", MagicMock(side_effect=self._get_meta), raising=False)

    def _get_meta(self, doctype, *a, **k):
        def access(ptype="read", parenttype=None, *, user=None):
            self.meta_calls.append((doctype, ptype, user))
            roles = set(self.user_roles.get(user or AUTHOR, []))
            return [lv for (dt, lv), rs in sorted(self.level_roles.items()) if dt == doctype and roles & rs]
        return SimpleNamespace(get_permlevel_access=access,
                               has_field=lambda f: (doctype, f) not in self.missing_fields,
                               track_changes=self.track_changes.get(doctype, 0))

    def _has_permission(self, doctype=None, ptype="read", doc=None, user=None, **kw):
        """MariaDB loads a document whatever the case of the typed name."""
        if isinstance(doc, str):
            doc = self._exists_ci(doctype, doc) or doc
        return super()._has_permission(doctype, ptype, doc, user, **kw)

    def _exists_ci(self, doctype, name=None, *a, **k):
        """MariaDB compares names without case: the stored name comes back."""
        if isinstance(name, str):
            for dt, n in self.existing:
                if dt == doctype and n.lower() == name.lower():
                    return n
        return None

    def _get_doc2(self, *args, **kw):
        if args and isinstance(args[0], dict):
            d = dict(args[0])
            return AuditDoc(self, d.pop("doctype"), None, **d)
        doctype, name = args[0], args[1] if len(args) > 1 else None
        self.loaded.append((doctype, name))
        name = self._exists_ci(doctype, name) or name  # MariaDB: any case
        if (doctype, name) not in self.existing:
            raise self.frappe.DoesNotExistError(f"{doctype} {name} not found")
        return AuditDoc(self, doctype, name, **copy.deepcopy(self.docs.get((doctype, name), {})))

    def _get_value(self, doctype, name=None, fieldname=None, *a, **k):
        if isinstance(name, dict):  # filters: the first matching row of the table
            rows = [r for r in self.tables.get(doctype, []) if _match(r, name)]
            if not rows:
                return None
            if isinstance(fieldname, (list, tuple)):
                d = {f: rows[0].get(f) for f in fieldname}
                return d if k.get("as_dict") else tuple(d.values())
            return rows[0].get(fieldname)
        if isinstance(name, str) and (doctype, name) in self.docs:
            fields = self.docs[(doctype, name)]
            if isinstance(fieldname, (list, tuple)):
                d = {f: fields.get(f) for f in fieldname}
                return d if k.get("as_dict") else tuple(d.values())
            return fields.get(fieldname)
        return None

    def _get_all(self, doctype, filters=None, fields=None, order_by=None, pluck=None, **kw):
        self.get_all_calls.append((doctype, copy.deepcopy(filters)))
        rows = [r for r in self.tables.get(doctype, []) if _match(r, filters)]
        if order_by:  # "<field> asc|desc", as the database would
            field, _sp, way = order_by.partition(" ")
            rows = sorted(rows, key=lambda r: str(r.get(field) or ""), reverse=way.strip().lower() == "desc")
        if pluck:
            return [r.get(pluck) for r in rows]
        return [SimpleNamespace(**{f: r.get(f) for f in (fields or ["name"])}) for r in rows]

    # -- building --
    def put(self, doctype, name, children=(), **fields):
        """A document, readable by the author, with its row in ``tables``
        and its child rows (``children``: (field, child doctype)) too."""
        fields = dict(fields)
        fields.setdefault("docstatus", 0)
        for field, child in children:
            rows = []
            for i, row in enumerate(fields.get(field) or [], start=1):
                row = dict(row)
                row.setdefault("name", f"{name}-{field}-{i}")
                row.setdefault("idx", i)
                row.update(parent=name, parenttype=doctype, parentfield=field)
                row.setdefault("docstatus", fields["docstatus"])
                self.tables.setdefault(child, []).append(row)
                rows.append(SimpleNamespace(**row))
            fields[field] = rows
        self.add(doctype, name, **fields)
        self.allow(doctype, "read", name)
        flat = {k: v for k, v in fields.items() if not isinstance(v, list)}
        self.tables.setdefault(doctype, []).append(dict(flat, name=name))

    def row(self, doctype, **fields):
        self.tables.setdefault(doctype, []).append(fields)

    def snapshot(self):
        return (copy.deepcopy(self.tables), copy.deepcopy(self.docs), dict(self.cache.data))


SO_CHILDREN = (("items", "Sales Order Item"), ("custom_pack_plan", "AMB Pack Plan Item"))
PLAN_CHILDREN = (("sales_orders", "Production Plan Sales Order"), ("po_items", "Production Plan Item"),
                 ("sub_assembly_items", "Production Plan Sub Assembly Item"),
                 ("mr_items", "Material Request Plan Item"),
                 ("prod_plan_references", "Production Plan Item Reference"))


def _plan_defaults_stub(rows, plant_code, item_code, item_group):
    """Stand-in for the warehouse app's ``plan_defaults.match_row`` (that app
    is not on the suite's path): the item's row of the plant, else the
    plant's general row. The audit passes it the rows it read itself."""
    of_plant = [r for r in rows if (r.get("plant_code") or "").lower() == (plant_code or "").lower()]
    for level in ([r for r in of_plant if r.get("item_code") == item_code],
                  [r for r in of_plant if not r.get("item_code") and not r.get("item_group")]):
        if len(level) == 1:
            return level[0], ""
    return None, f"no row for plant {plant_code}"


@pytest.fixture()
def w(monkeypatch):
    world = AuditWorld(monkeypatch)
    for dt in ("Production Plan", "Sales Order", "Item", "BOM", "Work Order", "Material Request",
               "Item Group", "Batch AMB"):
        world.allow(dt, "read")
    world.user_roles.update({
        # ERPNext 16.17: Production Plan's only DocPerm is Manufacturing User, so a planner holds it
        PLANNER: ["Planeacion", "Manufacturing User"],
        PRODUCER: ["Manufacturing User"],
        QUALITY: ["Quality Manager"],
        SELLER: ["Sales User"],
    })
    world.matcher_calls = []

    def matcher(rows, plant_code, item_code, item_group):
        world.matcher_calls.append((copy.deepcopy(rows), plant_code, item_code, item_group))
        return _plan_defaults_stub(rows, plant_code, item_code, item_group)

    fake_module(monkeypatch, "rnd_warehouse_management.rnd_warehouse_management.plan_defaults", match_row=matcher)
    # C1: the active workflow on Production Plan, a row of the Workflow table
    world.tables["Workflow"] = [{"name": WORKFLOW, "document_type": "Production Plan", "is_active": 1,
                                 "workflow_state_field": "workflow_state", "creation": "2026-12-01 08:00:00"}]

    def get_workflow_name(doctype):  # Frappe's own lookup writes a framework cache key: it must not be used
        world.writes.append(("cache.hset", "workflow", doctype, {}))
        world.cache.data[f"workflow::{doctype}"] = WORKFLOW
        return WORKFLOW
    fake_module(monkeypatch, "frappe.model.workflow", get_workflow_name=get_workflow_name)
    _masters(world)
    return world


def _masters(w):
    # TASKS-534 ruling 77: the plant records the Work Orders' Production Plant AMB names, with their ids
    w.put("Production Plant AMB", "1 (Mix)", production_plant_name="Mix", production_plant_id="1")
    w.put("Production Plant AMB", "3 (Juice)", production_plant_name="Juice", production_plant_id="3")
    w.allow("Production Plant AMB", "read")  # TASKS-537: the DocType read, which W4 needs to tell a missing record
    w.put("Item", PT, variant_of="PT-ALOE", has_variants=0, default_bom="BOM-PT-ALOE-200X-001",
          custom_plant_code1="Mix", item_group="Producto Terminado", stock_uom="Kg", valuation_rate=4321.09)
    w.put("Item", "PT-ALOE", has_variants=1, item_group="Producto Terminado")
    w.put("Item", MX, variant_of="MX-ALOE", default_bom="BOM-MX-ALOE-001", custom_plant_code1="Mix",
          item_group="Polvo")
    w.put("Item", GEL, variant_of="GEL-ALOE", default_bom="BOM-GEL-ALOE-001", custom_plant_code1="Juice",
          item_group="Gel")
    w.put("Item", RM, item_group="Materia Prima", default_material_request_type="Purchase")
    w.put("BOM", "BOM-PT-ALOE-200X-001", item=PT, is_active=1, is_default=1, docstatus=1,
          items=[SimpleNamespace(item_code=MX, rate=1234.5), SimpleNamespace(item_code=RM)])
    w.put("BOM", "BOM-MX-ALOE-001", item=MX, is_active=1, is_default=1, docstatus=1,
          items=[SimpleNamespace(item_code=GEL), SimpleNamespace(item_code=RM)])
    w.put("BOM", "BOM-GEL-ALOE-001", item=GEL, is_active=1, is_default=1, docstatus=1,
          items=[SimpleNamespace(item_code=RM)])
    w.existing.add(("DocType", SETTINGS))
    w.put(SETTINGS, SETTINGS, plants=[
        SimpleNamespace(plant_code="Mix", production_plant="1 (Mix)", item_group=None, item_code=None,
                        source_warehouse="Mix Materia Prima - AMB", wip_warehouse="Mix Proceso - AMB",
                        fg_warehouse="Mix Terminado - AMB", skip_material_transfer=0),
        SimpleNamespace(plant_code="Juice", production_plant="3 (Juice)", item_group=None, item_code=None,
                        source_warehouse="Juice Materia Prima - AMB", wip_warehouse="Juice Proceso - AMB",
                        fg_warehouse="Juice Terminado - AMB", skip_material_transfer=1),
    ])


def _order(w, name, docstatus=1, qty=200, po_no="OC-CLIENTE-7781", pack=True, owner=SELLER):
    row = f"{name}-items-1"
    w.put("Sales Order", name, children=SO_CHILDREN, docstatus=docstatus, customer=CUSTOMER, owner=owner,
          po_no=po_no, delivery_date="2027-01-15", grand_total=98765.43, currency="MXN",
          items=[{"name": row, "item_code": PT, "qty": qty, "stock_qty": qty, "rate": 1234.5,
                  "amount": 98765.43, "delivery_date": "2027-01-15"}],
          custom_pack_plan=[{"so_item_row": row, "group_net_kg": qty, "unit_net_kg": 25}] if pack else [])


def _plan(w, name=PLAN, docstatus=0, orders=(SO1,), qty=200, sales_order=SO1, combine=False, wf="Draft"):
    w.put("Production Plan", name, children=PLAN_CHILDREN, docstatus=docstatus, for_warehouse="Mix Terminado - AMB",
          workflow_state=wf, creation="2026-12-10 08:00:00", modified="2026-12-15 08:00:00",  # after the workflow
          combine_items=1 if combine else 0, ignore_existing_ordered_qty=0, skip_available_sub_assembly_item=0,
          consider_minimum_order_qty=0, include_safety_stock=0, reserve_stock=0, owner=PLANNER,
          sales_orders=[{"sales_order": so, "customer": CUSTOMER, "grand_total": 98765.43} for so in orders],
          po_items=[{"name": f"{name}-po-1", "item_code": PT, "bom_no": "BOM-PT-ALOE-200X-001",
                     "planned_qty": qty, "warehouse": "Producto Terminado - AMB", "sales_order": sales_order}],
          sub_assembly_items=[
              {"name": f"{name}-sub-1", "production_item": MX, "bom_no": "BOM-MX-ALOE-001", "qty": qty,
               "required_qty": qty, "type_of_manufacturing": "In House", "fg_warehouse": "Mix Terminado - AMB"},
              {"name": f"{name}-sub-2", "production_item": GEL, "bom_no": "BOM-GEL-ALOE-001", "qty": qty,
               "required_qty": qty, "type_of_manufacturing": "In House", "fg_warehouse": "Juice Terminado - AMB"}],
          mr_items=[{"item_code": RM, "quantity": 40, "material_request_type": "Purchase"}],
          prod_plan_references=[{"sales_order": so} for so in orders] if combine else [])


def _comments(w, plan=PLAN):
    """The plan confirmed in its workflow (C1, Hugh's ruling: the workflow state),
    with the two forward transitions recorded (TASKS-528: Version rows of the state field)."""
    w.docs[("Production Plan", plan)]["workflow_state"] = "Confirmed"
    # the shapes of Frappe's save_version per apply_workflow step (rnd ba2ad5f, TASKS-528)
    for owner, when, changed in (
            (PRODUCER, "2026-12-14 09:00:00", [["workflow_state", "Awaiting Production", "Awaiting Quality"],
                                               ["amb_production_confirmed_by", "", PRODUCER]]),
            (QUALITY, "2026-12-14 10:00:00", [["workflow_state", "Awaiting Quality", "Confirmed"]])):
        w.row("Version", ref_doctype="Production Plan", docname=plan, owner=owner, creation=when,
              data=json.dumps({"changed": changed}))


def _wo(w, name, item, bom, qty, row, plant="1 (Mix)", src="Mix Materia Prima - AMB",
        wip="Mix Proceso - AMB", fg="Mix Terminado - AMB", skip=0, state="Scheduled", sub=True):
    w.put("Work Order", name, docstatus=1 if state == "Scheduled" else 0, production_item=item, bom_no=bom, qty=qty,
          production_plan=PLAN, production_plan_item=None if sub else row,
          production_plan_sub_assembly_item=row if sub else None, production_plant_amb=plant,
          source_warehouse=src, wip_warehouse=wip, fg_warehouse=fg, skip_transfer=skip, use_multi_level_bom=0,
          workflow_state=state, creation=name)
    w.row("Comment", reference_doctype="Work Order", reference_name=name, comment_type="Info",
          content=f"Work Order plant defaults (made by Production Plan {PLAN}) set for {PLANNER}: fg_warehouse: - -> x")


def _submitted_plan(w):
    _order(w, SO1)
    _plan(w, docstatus=1)
    _comments(w)
    _wo(w, WO_PT, PT, "BOM-PT-ALOE-200X-001", 200, f"{PLAN}-po-1", src="Mix Materia Prima - AMB",
        state="Draft", sub=False)  # not Scheduled
    _wo(w, WO_MX, MX, "BOM-MX-ALOE-001", 200, f"{PLAN}-sub-1", fg="Producto Terminado - AMB")  # wrong target
    _wo(w, WO_GEL, GEL, "BOM-GEL-ALOE-001", 200, f"{PLAN}-sub-2", plant=None, src="Juice Materia Prima - AMB",
        wip=None, fg="Juice Terminado - AMB", skip=1)  # empty plant
    w.put("Material Request", MR, docstatus=1, material_request_type="Purchase",
          children=(("items", "Material Request Item"),),
          items=[{"item_code": RM, "qty": 40, "stock_qty": 40, "production_plan": PLAN, "rate": 1234.5}])


# ---------------------------------------------------------------- helpers ----

def _cg():
    from raven_ai_agent.api import chat_guard

    return chat_guard


def _audit(text):
    """The answer as built: plain text, no escapes (round 4)."""
    return _audit_raw(text)


def _audit_raw(text):
    from raven_ai_agent.api.handlers import branch0_audit

    with _cg().chat_scope(AUTHOR, "CH-1", "v1:ai"):
        return branch0_audit.answer_if_command(text)


def _ids(text):
    """The check ids of the finding lines; the C1 note naming the confirmers
    (TASKS-528: every confirmed plan has one) is read with _lines, not here."""
    return {m.group(1) for m in re.finditer(r"^- (\w+) (?!\S+: confirmado en el flujo: )", text, re.M)}


def _state(text):
    return re.match(r"Rama 0 del (?:plan|pedido) .+?: estado (R0\.\d+) de R0\.10\. Siguiente paso: (.+?), de (\S+)\.$",
                    text.splitlines()[0]).groups()


def _lines(text, cid):
    return [ln for ln in text.splitlines() if ln.startswith(f"- {cid} ")]


def _group(text, head):
    """The lines of the group whose heading starts with ``head``."""
    out, inside = [], False
    for ln in text.splitlines():
        if not ln.startswith("- "):
            inside = ln.startswith(head)
        elif inside:
            out.append(ln)
    return out


# -------------------------------------------------------------- grammar ----

@pytest.mark.parametrize("text,name", [
    (f"auditar rama 0 {SO1}", SO1),
    (f"audit rama 0 {PLAN}", PLAN),
    (f"AUDITAR  RAMA 0   {PLAN}", PLAN),
    (f"@ai auditar rama 0 {PLAN}", PLAN),
    (f"!auditar rama 0 {PLAN}", PLAN),
])
def test_the_command_is_recognised(text, name):
    from raven_ai_agent.api.handlers import branch0_audit

    assert branch0_audit.target(text) == name


@pytest.mark.parametrize("text", [
    "auditar rama 1 MFG-PP-2026-00031", "auditar rama 0", "por favor auditar rama 0 MFG-PP-2026-00031",
    "quality audit schedule", "audit finding", "create audit Interna", "auditar MFG-PP-2026-00031",
])
def test_other_text_is_not_the_command(text):
    from raven_ai_agent.api.handlers import branch0_audit

    assert branch0_audit.target(text) is None


# ---------------------------------------------------------- the demands ----

def test_a_draft_order(w):
    _order(w, SO_DRAFT, docstatus=0, po_no="", pack=False)
    out = _audit(f"auditar rama 0 {SO_DRAFT}")
    assert _state(out) == ("R0.0", f"Submit del pedido {SO_DRAFT} (O1)", "Ventas")
    assert out.splitlines()[0].startswith(f"Rama 0 del pedido {SO_DRAFT}:")
    assert _ids(out) == {"O1", "O4", "O5", "O6"}
    assert "falta Submit" in _lines(out, "O1")[0]
    assert re.search(r"^\d+ revisiones correctas$", out.splitlines()[-1])


def test_submitted_orders_and_a_draft_plan_with_sub_assembly_and_material_rows(w):
    _order(w, SO1)
    _plan(w, docstatus=0)
    out = _audit(f"auditar rama 0 {SO1}")
    assert out.splitlines()[0].startswith(f"Rama 0 del plan {PLAN}:")
    state, step, role = _state(out)
    assert (state, role) == ("R0.5", "Planeación") and "(C1)" in step
    assert _ids(out) == {"C1", "W1"}
    assert "borrador" in _lines(out, "W1")[0]
    # asked by the plan's name, the same audit
    assert _audit(f"audit rama 0 {PLAN}") == out


def test_a_submitted_plan_with_orders_empty_plant_wrong_target_not_scheduled(w):
    _submitted_plan(w)
    w.row("Version", ref_doctype="Work Order", docname=WO_MX, owner=PLANNER, creation="2026-12-15 10:31:07",
          data=json.dumps({"changed": [["fg_warehouse", "Mix Terminado - AMB", "Producto Terminado - AMB"]]}))
    out = _audit(f"auditar rama 0 {PLAN}")
    state, step, role = _state(out)
    assert (state, role) == ("R0.7", "Planeación") and "(W4)" in step
    assert _ids(out) == {"W4", "W6", "W10"}
    w4 = _lines(out, "W4")
    assert w4 == [f"- W4 {WO_GEL}: Production Plant AMB vacía: su número de lote tomaría el dígito de Mix"]
    assert out.index("- W4 ") < out.index("- W6 ")  # the empty plant first
    w6 = _lines(out, "W6")
    assert len(w6) == 1 and WO_MX in w6[0] and "Target Warehouse Producto Terminado - AMB, la tabla dice Mix Terminado - AMB" in w6[0]
    assert "cambio a mano: Target Warehouse, 2026-12-15 10:31, Planeación" in w6[0]
    assert out.split("S (")[1].count(f"- W6 {WO_MX}") == 1  # a hand change is a person's slip
    assert _lines(out, "W10") == [f"- W10 {WO_PT}: estado Draft, no Scheduled"]
    # the settings rows came from the document read with the author's right
    assert (SETTINGS, SETTINGS) in w.loaded
    assert {c[2] for c in w.matcher_calls} == {PT, MX, GEL}
    assert ("Production Plan", "read", PLAN, AUTHOR) in w.checks


def test_without_a_version_the_wrong_target_is_an_app_defect(w):
    _submitted_plan(w)
    out = _audit(f"auditar rama 0 {PLAN}")
    d_block = out.split("D (")[1].split("\nS (")[0]
    assert f"- W6 {WO_MX}" in d_block


def test_two_orders_consolidated_into_one_row(w):
    _order(w, SO1, qty=200)
    _order(w, SO2, qty=150)
    _plan(w, name=PLAN_C, orders=(SO1, SO2), qty=350, sales_order="", combine=True)
    _comments(w, PLAN_C)
    out = _audit(f"auditar rama 0 {PLAN_C}")
    state, step, role = _state(out)
    assert state == "R0.6" and "(W1)" in step
    assert _ids(out) == {"O3", "P9", "W1"}
    assert _lines(out, "O3")[0].startswith(f"- O3 {PT}: 2 pedidos del mismo cliente")
    assert SO1 in _lines(out, "O3")[0] and SO2 in _lines(out, "O3")[0]


def test_the_demand_is_the_plans_own_orders_a_stray_is_an_o7_warning(w):
    """Hugh's ruling "the demand": P1 and the gates use the plan's own orders;
    another order with the same customer, item and delivery date is O7 (I)."""
    _order(w, SO1, qty=200)
    _order(w, SO2, qty=150)
    w.docs[("Sales Order", SO2)]["status"] = "To Deliver and Bill"
    _plan(w, orders=(SO1,), qty=200)
    for asked in (SO1, PLAN):
        out = _audit(f"auditar rama 0 {asked}")
        assert "P1" not in _ids(out) and "O6" not in _ids(out)
        assert _state(out)[0] == "R0.5" and "(C1)" in _state(out)[1]
        assert _lines(out, "O7") == [f"- O7 {SO2}: mismo cliente, artículo y fecha de entrega que {SO1}, y no está "
                                     f"en el plan (estado To Deliver and Bill)"]
        assert _lines(out, "O7")[0] in _group(out, "I (")


def test_plan_settings_and_template_lines(w):
    _order(w, SO1)
    w.docs[("Sales Order", SO1)]["items"][0].item_code = "PT-ALOE"
    _plan(w)
    w.docs[("Production Plan", PLAN)].update(reserve_stock=1, include_safety_stock=1, for_warehouse=None)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert {"O2", "P3", "P8"} <= _ids(out)
    assert "plantilla" in _lines(out, "O2")[0]
    assert "Reserve Stock = 1" in _lines(out, "P3")[0] and "Include Safety Stock = 1" in _lines(out, "P3")[0]


def test_a_long_list_is_cut_at_a_stated_limit(w, monkeypatch):
    from raven_ai_agent.api.handlers import branch0_audit

    monkeypatch.setattr(branch0_audit, "LIMIT", 2)
    _order(w, SO_DRAFT, docstatus=0, po_no="", pack=False)
    out = _audit(f"auditar rama 0 {SO_DRAFT}")
    assert len(re.findall(r"^- ", out, re.M)) == 2
    assert "(lista cortada en 2 líneas; 2 líneas más no se muestran)" in out


def test_an_unreadable_doctype_says_so_on_its_lines_and_the_rest_answers(w):
    _submitted_plan(w)
    w.doctype_rights.discard(("Work Order", "read"))
    out = _audit(f"auditar rama 0 {PLAN}")
    for cid in ("W1", "W3", "W4", "W6", "W10"):
        assert any("no legible para ti / not readable by you" in ln for ln in _lines(out, cid)), cid
    assert not any(dt == "Work Order" for dt, _f in w.get_all_calls)
    assert "C1" not in _ids(out) and re.search(r"^\d+ revisiones correctas$", out.splitlines()[-1])


def test_an_unreadable_settings_table_answers_not_readable_on_w6(w):
    _submitted_plan(w)
    w.rights.discard((SETTINGS, "read", SETTINGS))
    out = _audit(f"auditar rama 0 {PLAN}")
    assert all("AMB Plan Work Order Defaults: no legible para ti" in ln for ln in _lines(out, "W6"))
    assert len(_lines(out, "W6")) == 3 and (SETTINGS, SETTINGS) not in w.loaded and w.matcher_calls == []


# ------------------------------------------------------------ rule 1 ----

def test_rule1_read_only_nothing_written_counted_or_cached(w):
    _submitted_plan(w)
    before = w.snapshot()
    for text in (f"auditar rama 0 {PLAN}", f"auditar rama 0 {SO1}", "auditar rama 0 NO-EXISTE"):
        _audit(text)
    assert w.writes == []
    assert w.snapshot() == before
    w.db.set_value.assert_not_called()
    w.enqueue.assert_not_called()
    w.frappe.new_doc.assert_not_called()


def test_rule1_in_chat_one_answer_and_no_cache_write_beyond_the_scope(w, monkeypatch):
    _submitted_plan(w)
    chat = V1Chat(w, monkeypatch, v2=True)
    tables, docs, _cache = w.snapshot()
    reply = chat.say(f"@ai auditar rama 0 {PLAN}")
    assert len(chat.sent) == 1 and reply.startswith(f"Rama 0 del plan {PLAN}:")
    assert chat.dispatched == []  # the V2 job was not used
    assert (tables, docs) == w.snapshot()[:2] and w.writes == []
    # only the chat scope's own note of the author's latest message
    assert set(w.cache.data) == {f"raven_chat_last:{AUTHOR}:CH-1"}


# ------------------------------------------------------------ rule 2 ----

def _no_provider(monkeypatch):
    calls = []

    def boom(name):
        def f(*a, **k):
            calls.append(name)
            raise AssertionError(f"{name} reached")
        return f

    from raven_ai_agent.api import agent as agent_mod
    from raven_ai_agent.api import llm_call

    monkeypatch.setattr(llm_call, "call_llm", boom("call_llm"))
    monkeypatch.setattr(agent_mod, "get_provider", boom("get_provider"))
    monkeypatch.setattr(agent_mod, "RaymondLucyAgent", boom("RaymondLucyAgent"))
    try:
        from raven_ai_agent.skills import router as skill_router

        monkeypatch.setattr(skill_router.SkillRouter, "route", boom("SkillRouter.route"))
    except Exception:
        pass
    try:
        from raven_ai_agent import providers

        for attr in ("get_provider",):
            if hasattr(providers, attr):
                monkeypatch.setattr(providers, attr, boom(f"providers.{attr}"))
    except Exception:
        pass
    return calls


@pytest.mark.parametrize("v2", [False, True])
def test_rule2_no_provider_or_model_client_is_reached(w, monkeypatch, v2):
    _submitted_plan(w)
    calls = _no_provider(monkeypatch)
    chat = V1Chat(w, monkeypatch, v2=v2)
    reply = chat.say(f"@ai audit rama 0 {PLAN}")
    assert reply.startswith(f"Rama 0 del plan {PLAN}:") and calls == []


def test_rule2_the_router_and_the_v2_agent_answer_before_any_model(w, monkeypatch):
    _submitted_plan(w)
    calls = _no_provider(monkeypatch)
    from raven_ai_agent.api.agent_v2 import RaymondLucyAgentV2
    from raven_ai_agent.api.command_router import CommandRouterMixin

    class R(CommandRouterMixin):
        user = AUTHOR

        def _dispatch_handlers(self, *a, **k):
            raise AssertionError("handlers reached")

    with _cg().chat_scope(AUTHOR, "CH-1", "v1:ai"):
        out = R().execute_workflow_command(f"auditar rama 0 {PLAN}")
        fake_v2 = SimpleNamespace(skill_router=MagicMock(route=MagicMock(side_effect=AssertionError("skill"))),
                                  user=AUTHOR)
        v2 = RaymondLucyAgentV2.process_query(fake_v2, f"auditar rama 0 {PLAN}")
    assert out["success"] is True and out["message"].startswith(f"Rama 0 del plan {PLAN}:")
    assert v2["response"] == out["message"] and calls == []


def test_rule2_the_quality_audit_keyword_does_not_swallow_it(w, monkeypatch):
    """The quality handler answers "audit …" words; the audit command is
    answered before any handler runs."""
    _submitted_plan(w)
    from test_t501_a4_chat_writes import _router

    with _cg().chat_scope(AUTHOR, "CH-1", "v1:ai"):
        out = _router(w).execute_workflow_command(f"audit rama 0 {PLAN}")
    assert out["message"].startswith(f"Rama 0 del plan {PLAN}:")


def test_rule2_the_module_names_no_provider():
    import inspect

    from raven_ai_agent.api.handlers import branch0_audit

    import ast

    tree = ast.parse(inspect.getsource(branch0_audit))
    used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    used |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    used |= {a.name for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
    used |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    for word in ("llm_call", "get_provider", "providers", "openai", "minimax", "anthropic", "enqueue",
                 "requests", "urllib", "insert", "save", "submit", "cancel", "db_set", "set_value",
                 "add_comment", "store", "gate", "sql", "commit", "publish_realtime", "sendmail"):
        assert word not in used, word


# ------------------------------------------------------------ rule 3 ----

def test_rule3_without_read_on_production_plan_the_standing_refusal(w):
    _submitted_plan(w)
    w.doctype_rights.discard(("Production Plan", "read"))
    out = _audit(f"auditar rama 0 {PLAN}")
    assert out == _cg().sentence("Production Plan", "read")
    assert w.loaded == [] and w.get_all_calls == []


def test_rule3_every_read_asks_the_author(w):
    _submitted_plan(w)
    _audit(f"auditar rama 0 {PLAN}")
    assert w.checks and all(c[1] == "read" and c[3] == AUTHOR for c in w.checks)
    loaded = {(dt, n) for dt, n in w.loaded}
    asked = {(c[0], c[2]) for c in w.checks}
    assert loaded <= asked, loaded - asked  # no document loaded without its own read check


def test_rule3_an_unreadable_order_is_left_out_without_its_name(w):
    _order(w, SO1, qty=200)
    _order(w, SO2, qty=150)
    w.rights.discard(("Sales Order", "read", SO2))
    _plan(w, orders=(SO1,), qty=200)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert SO2 not in out and ("Sales Order", SO2) not in w.loaded
    assert not [c for c in w.db.get_value.call_args_list if c.args[:2] == ("Sales Order", SO2)]


def test_rule3_a_refused_item_read_answers_not_readable_and_reads_no_item(w):
    _order(w, SO1)
    _plan(w)
    w.doctype_rights.discard(("Item", "read"))
    out = _audit(f"auditar rama 0 {PLAN}")
    for cid in ("O2", "P2", "P6"):
        assert any("no legible para ti / not readable by you" in ln for ln in _lines(out, cid)), cid
    assert not [c for c in w.db.get_value.call_args_list if c.args[:1] == ("Item",)]
    assert "C1" in _ids(out)  # the other checks still answer


def test_rule3_an_unreadable_plan_or_order_name_answers_like_a_missing_one(w):
    _order(w, SO1)
    _plan(w)
    w.rights.discard(("Production Plan", "read", PLAN))
    from raven_ai_agent.api.handlers import branch0_audit

    assert _audit(f"auditar rama 0 {PLAN}") == branch0_audit.UNKNOWN.format(name=PLAN)
    assert _audit("auditar rama 0 MFG-PP-2026-99999") == branch0_audit.UNKNOWN.format(name="MFG-PP-2026-99999")


# ------------------------------------------------------------ rule 4 ----

def test_rule4_without_the_agent_role_the_standing_refusal(w):
    _submitted_plan(w)
    w.user_roles[AUTHOR] = ["Planeacion", "Manufacturing Manager"]
    out = _audit(f"auditar rama 0 {PLAN}")
    assert out == _cg().agent_role.CHAT_REFUSAL
    assert w.loaded == [] and w.get_all_calls == []


def test_rule4_system_manager_may_ask(w):
    _submitted_plan(w)
    w.user_roles[AUTHOR] = ["System Manager"]
    assert _audit(f"auditar rama 0 {PLAN}").startswith("Rama 0 del plan")


# ------------------------------------------------------------ rule 5 ----

@pytest.mark.parametrize("build,typed", [
    (lambda w: _order(w, SO_DRAFT, docstatus=0, po_no="", pack=False), SO_DRAFT),
    (lambda w: (_order(w, SO1), _plan(w)), SO1),
    (_submitted_plan, PLAN),
    (lambda w: (_order(w, SO1), _order(w, SO2, qty=150), _plan(w, name=PLAN_C, orders=(SO1, SO2), qty=350,
                                                                  sales_order="", combine=True)), PLAN_C),
])
def test_rule5_no_amount_and_no_person_in_any_answer(w, build, typed):
    build(w)
    w.row("Version", ref_doctype="Work Order", docname=WO_MX, owner=PLANNER, creation="2026-12-15 10:31:07",
          data=json.dumps({"changed": [["fg_warehouse", "a", "b"]]}))
    out = _audit(f"auditar rama 0 {typed}")
    for money in MONEY:
        assert money not in out, money
    for person in PEOPLE:
        assert person not in out, person
    assert "@" not in out


@pytest.mark.parametrize("roles,label", [
    (["Sales User"], "Ventas"), (["Planeacion"], "Planeación"), (["Manufacturing User"], "Producción"),
    (["Quality Manager"], "Calidad"), (["Stock User"], "Almacén"), (["System Manager"], "Sistemas"),
    (["Accounts User"], "otro usuario"), ([], "otro usuario"),
])
def test_rule5_people_are_role_labels(w, roles, label):
    from raven_ai_agent.api.handlers import branch0_audit

    w.user_roles["someone@example.invalid"] = roles
    assert branch0_audit.role_label("someone@example.invalid") == label


# ------------------------------------------------------------ rule 6 ----

@pytest.mark.parametrize("typed", [
    "SAL-ORD-2026-00012",  # the number without the customer part
    "SAL-ORD-2026-00012-Cliente Ficticio",  # a prefix
    SO1.lower(),  # MariaDB would find it; it is not the name as stored
    "MFG-PP-2026-0003",
    "mfg-pp-2026-00031",
    "00031",
])
def test_rule6_exact_names_only(w, typed):
    _order(w, SO1)
    _plan(w)
    from raven_ai_agent.api.handlers import branch0_audit

    assert _audit(f"auditar rama 0 {typed}") == branch0_audit.UNKNOWN.format(name=typed)
    assert w.loaded == []
    assert not any("like" in json.dumps(f).lower() for _dt, f in w.get_all_calls)


def test_rule6_a_name_with_spaces_is_taken_as_typed(w):
    _order(w, SO1)
    _plan(w)
    out = _audit(f"auditar rama 0 {SO1}")
    assert out.startswith(f"Rama 0 del plan {PLAN}:")
    assert ("Sales Order", SO1) in w.loaded


def test_rule6_no_resolver_is_used(monkeypatch, w):
    _order(w, SO1)
    from raven_ai_agent.api.command_router import CommandRouterMixin

    monkeypatch.setattr(CommandRouterMixin, "_resolve_so", staticmethod(lambda t: SO1))
    from raven_ai_agent.api.handlers import branch0_audit

    assert _audit("auditar rama 0 SAL-ORD-2026-00012") == branch0_audit.UNKNOWN.format(name="SAL-ORD-2026-00012")


# ------------------------------------------------------------ rule 7 ----

def test_rule7_no_plan_is_stored_and_nothing_to_confirm(w, monkeypatch):
    _submitted_plan(w)
    for fn in ("store", "gate", "run", "guard"):
        monkeypatch.setattr(_cg(), fn, MagicMock(side_effect=AssertionError(fn)))
    chat = V1Chat(w, monkeypatch)
    assert chat.say(f"@ai auditar rama 0 {PLAN}").startswith("Rama 0")
    assert not [k for k in w.cache.data if k.startswith("raven_chat_pending:")]
    from raven_ai_agent.api.handlers import branch0_audit

    assert branch0_audit.answer_if_command(f"!auditar rama 0 {PLAN}").startswith("Rama 0")


def test_rule7_no_new_whitelisted_function():
    import inspect

    from test_t475c_r3_whitelist_lock import _walk

    from raven_ai_agent.api.handlers import branch0_audit

    found = _walk()
    # TASKS-553 item 3: 112 / 4 minus the deleted guest handle and handle_webhook
    assert len(found) == 110
    assert sum(1 for _k, guest, *_ in found if guest) == 2
    assert "frappe.whitelist" not in inspect.getsource(branch0_audit)
    assert not any(k.startswith("raven_ai_agent.api.handlers.branch0_audit") for k, *_ in found)


# ------------------------------------------------------------- around ----

def test_lot_records_naming_the_orders_and_lots_without_identity(w):
    _submitted_plan(w)
    w.existing.add(("DocType", "Batch AMB"))
    w.row("Batch AMB", name="LOTE-T527-1", work_order_ref=WO_MX, title="0302626001")
    w.row("Batch AMB", name="LOTE-T527-2", title=None, custom_golden_number=None, work_order_ref=None,
          work_order=None)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "X1") == [f"- X1 {PLAN}: 1 registros de lote nombran estas órdenes (en esta rama no se espera ninguno)"]
    assert _lines(out, "X2") == ["- X2 Batch AMB: 1 registros de lote en el sitio sin título, número de lote ni orden de trabajo"]
    assert "LOTE-T527" not in out


def test_an_unexpected_error_answers_one_fixed_sentence(w, monkeypatch):
    from raven_ai_agent.api.handlers import branch0_audit

    monkeypatch.setattr(branch0_audit, "answer", MagicMock(side_effect=RuntimeError("secret detail")))
    out = branch0_audit.safe_answer(f"auditar rama 0 {PLAN}")
    assert out == branch0_audit.FAILED and "secret" not in out and w.writes == []


# ======================================================= fix round 1 ====
# B3: every gate of the states, one failing fixture each, and the clean path
# to R0.9. S1: W9 type by type. S2: the V1 API route. S3: a failing line for
# each check. S4: no count of documents the author may not read.

def _clean_plan(w):
    """A submitted plan with every check OK up to R0.9 (the reader's E8)."""
    _order(w, SO1)
    _plan(w, docstatus=1)
    _comments(w)
    _wo(w, WO_PT, PT, "BOM-PT-ALOE-200X-001", 200, f"{PLAN}-po-1", sub=False)
    _wo(w, WO_MX, MX, "BOM-MX-ALOE-001", 200, f"{PLAN}-sub-1")
    _wo(w, WO_GEL, GEL, "BOM-GEL-ALOE-001", 200, f"{PLAN}-sub-2", plant="3 (Juice)", src="Juice Materia Prima - AMB",
        wip=None, fg="Juice Terminado - AMB", skip=1)
    w.put("Material Request", MR, docstatus=1, material_request_type="Purchase",
          children=(("items", "Material Request Item"),),
          items=[{"item_code": RM, "qty": 40, "stock_qty": 40, "production_plan": PLAN}])


def _wo_set(w, name, **fields):
    w.docs[("Work Order", name)].update(fields)


def _sub(w, i):
    return w.docs[("Production Plan", PLAN)]["sub_assembly_items"][i]


def test_gate_clean_plan_reaches_r09_and_the_manual_handover(w):
    _clean_plan(w)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _state(out) == ("R0.9", "entregar a Producción (R0.10, manual)", "Planeación")
    assert _ids(out) == set()


def _stops(w, state, cid):
    out = _audit(f"auditar rama 0 {PLAN}")
    got_state, step, _role = _state(out)
    assert got_state == state, out
    assert f"({cid})" in step, out
    return out


def test_gate_assembly_row(w):
    _order(w, SO1)
    _plan(w)
    w.docs[("Production Plan", PLAN)]["po_items"] = []
    out = _stops(w, "R0.1", "R0.3")
    assert "artículo terminado" in _state(out)[1]


def test_gate_p2_bom_not_default_active_submitted(w):
    _order(w, SO1)
    _plan(w)
    w.docs[("BOM", "BOM-PT-ALOE-200X-001")]["docstatus"] = 0
    out = _stops(w, "R0.1", "P2")
    assert "BOM-PT-ALOE-200X-001 no está validada" in _lines(out, "P2")[0]


def test_gate_sub_assembly_rows_when_the_chain_needs_them(w):
    _order(w, SO1)
    _plan(w)
    _comments(w)
    w.docs[("Production Plan", PLAN)]["sub_assembly_items"] = []
    _stops(w, "R0.3", "R0.4")


def test_gate_p5_qty_to_order_not_required(w):
    _order(w, SO1)
    _plan(w)
    _comments(w)
    _sub(w, 0).qty = 150
    out = _stops(w, "R0.3", "P5")
    assert "a ordenar 150, requerido 200" in _lines(out, "P5")[0]


def test_gate_material_rows(w):
    _order(w, SO1)
    _plan(w)
    _comments(w)
    w.docs[("Production Plan", PLAN)]["mr_items"] = []
    _stops(w, "R0.4", "R0.5")


def test_gate_w9_no_material_request(w):
    _clean_plan(w)
    w.tables["Material Request Item"] = []
    out = _stops(w, "R0.6", "W9")
    assert "no hay solicitud de material validada" in _lines(out, "W9")[0]


def test_gate_w9_draft_material_request(w):
    _clean_plan(w)
    w.docs[("Material Request", MR)]["docstatus"] = 0
    out = _stops(w, "R0.6", "W9")
    assert f"({MR} en borrador)" in _lines(out, "W9")[0]


def test_gate_w2_finished_item_qty(w):
    _clean_plan(w)
    _wo_set(w, WO_PT, qty=150)
    out = _stops(w, "R0.7", "W2")
    assert _lines(out, "W2") == [f"- W2 {WO_PT}: cantidad 150, el plan pide 200"]


def test_gate_w3_bom_of_its_row(w):
    _clean_plan(w)
    _wo_set(w, WO_MX, bom_no="BOM-MX-ALOE-002")
    out = _stops(w, "R0.7", "W3")
    assert _lines(out, "W3") == [f"- W3 {WO_MX}: BOM BOM-MX-ALOE-002, el renglón dice BOM-MX-ALOE-001"]


def test_gate_w6_multi_level_bom(w):
    _clean_plan(w)
    _wo_set(w, WO_MX, use_multi_level_bom=1)
    out = _stops(w, "R0.7", "W6")
    assert "Use Multi-Level BOM encendido" in _lines(out, "W6")[0]


def test_gate_w10_not_scheduled(w):
    _clean_plan(w)
    _wo_set(w, WO_PT, workflow_state="Draft")
    out = _stops(w, "R0.8", "W10")
    assert _lines(out, "W10") == [f"- W10 {WO_PT}: estado Draft, no Scheduled"]


# ---------------------------------------------- S3: failing lines ----

def test_line_o1_cancelled_order(w):
    _order(w, SO1, docstatus=2)
    out = _audit(f"auditar rama 0 {SO1}")
    assert _lines(out, "O1") == [f"- O1 {SO1}: pedido cancelado"] and _state(out)[0] == "R0.0"


def test_line_o5_pack_plan_kilos(w):
    _order(w, SO1)
    w.docs[("Sales Order", SO1)]["custom_pack_plan"][0].group_net_kg = 150
    out = _audit(f"auditar rama 0 {SO1}")
    assert _lines(out, "O5") == [f"- O5 {SO1}: renglón 1 pide 200 kg, el plan de empaque suma 150 kg"]


def test_line_p6_missing_chain_row(w):
    _order(w, SO1)
    _plan(w)
    p = w.docs[("Production Plan", PLAN)]
    p["sub_assembly_items"] = p["sub_assembly_items"][:1]
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "P6") == [f"- P6 {PLAN}: cadena incompleta, sin renglón: {GEL}"]


def test_line_p7_same_item_on_two_sub_rows(w):
    _order(w, SO1)
    _plan(w)
    p = w.docs[("Production Plan", PLAN)]
    p["sub_assembly_items"].append(SimpleNamespace(**dict(vars(_sub(w, 0)), name="dup", idx=3)))
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "P7") == [f"- P7 {PLAN}: {MX} en 2 renglones de sub-ensamble: con «Consolidate Sub Assembly "
                                 f"Items» 1 orden(es), sin ella 2"]


def test_line_w4_grade_s_when_the_item_has_no_plant_code(w):
    _clean_plan(w)
    _wo_set(w, WO_GEL, production_plant_amb=None)
    w.docs[("Item", GEL)]["custom_plant_code1"] = None
    out = _audit(f"auditar rama 0 {PLAN}")
    s_block = out.split("S (")[1]
    assert f"- W4 {WO_GEL}: Production Plant AMB vacía" in s_block and "D (" not in out.split("S (")[0]


def test_line_w8_missing_plan_defaults_comment(w):
    _clean_plan(w)
    w.tables["Comment"] = [c for c in w.tables["Comment"] if c.get("reference_name") != WO_MX]
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "W8") == [f"- W8 {WO_MX}: falta el comentario Info de los valores por defecto del plan"]


def test_line_w6_hand_change_names_the_newest_version(w):
    _clean_plan(w)
    _wo_set(w, WO_MX, fg_warehouse="Producto Terminado - AMB")
    w.row("Version", ref_doctype="Work Order", docname=WO_MX, owner=SELLER, creation="2026-12-14 09:00:00",
          data=json.dumps({"changed": [["fg_warehouse", "a", "b"]]}))
    w.row("Version", ref_doctype="Work Order", docname=WO_MX, owner=PLANNER, creation="2026-12-15 10:31:07",
          data=json.dumps({"changed": [["fg_warehouse", "b", "Producto Terminado - AMB"]]}))
    out = _audit(f"auditar rama 0 {PLAN}")
    assert "cambio a mano: Target Warehouse, 2026-12-15 10:31, Planeación" in _lines(out, "W6")[0]


# ------------------------------------------------ S1: W9 type by type ----

def test_w9_compares_each_material_request_type_with_its_own_plan_rows(w):
    _clean_plan(w)
    w.docs[("Production Plan", PLAN)]["mr_items"].append(
        SimpleNamespace(item_code=GEL, quantity=10, material_request_type="Manufacture"))
    w.put("Material Request", "MAT-MR-2026-00045", docstatus=1, material_request_type="Manufacture",
          children=(("items", "Material Request Item"),),
          items=[{"item_code": GEL, "qty": 10, "stock_qty": 10, "production_plan": PLAN}])
    out = _audit(f"auditar rama 0 {PLAN}")
    assert "W9" not in _ids(out) and _state(out)[0] == "R0.9"


def test_w9_a_manufacture_request_is_not_counted_against_purchase_rows(w):
    _clean_plan(w)
    w.put("Material Request", "MAT-MR-2026-00045", docstatus=1, material_request_type="Manufacture",
          children=(("items", "Material Request Item"),),
          items=[{"item_code": RM, "qty": 40, "stock_qty": 40, "production_plan": PLAN}])
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "W9") == [f"- W9 {PLAN}: {RM} (Manufacture): plan 0, solicitud 40"]


# ------------------------------------- rights survivors (N04 N22 N31) ----

def test_rights_an_unreadable_plan_naming_the_order_is_left_out(w):
    _order(w, SO1)
    _plan(w)
    _plan(w, name=PLAN_C)
    w.rights.discard(("Production Plan", "read", PLAN_C))
    out = _audit(f"auditar rama 0 {SO1}")
    assert PLAN_C not in out and ("Production Plan", PLAN_C) not in w.loaded
    assert out.startswith(f"Rama 0 del plan {PLAN}:")


def test_rights_no_version_read_without_the_work_order_right(w):
    from raven_ai_agent.api.handlers import branch0_audit

    _clean_plan(w)
    w.rights.discard(("Work Order", "read", WO_MX))
    w.row("Version", ref_doctype="Work Order", docname=WO_MX, owner=PLANNER, creation="2026-12-15",
          data=json.dumps({"changed": [["fg_warehouse", "a", "b"]]}))
    with _cg().chat_scope(AUTHOR, "CH-1", "v1:ai"):
        run = branch0_audit._Run(branch0_audit.Audit("Production Plan", PLAN), PLAN, {})
        assert run._hand_changes(WO_MX, ["fg_warehouse"]) is None
    assert not any(dt == "Version" for dt, _f in w.get_all_calls)


def test_rights_rows_of_an_unreadable_request_are_not_counted_nor_numbered(w):
    _clean_plan(w)
    w.put("Material Request", "MAT-MR-2026-00046", docstatus=1, material_request_type="Purchase",
          children=(("items", "Material Request Item"),),
          items=[{"item_code": RM, "qty": 1, "stock_qty": 1, "production_plan": PLAN}])
    w.rights.discard(("Material Request", "read", "MAT-MR-2026-00046"))
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "W9") == [f"- W9 {PLAN}: Material Request: no legible para ti / not readable by you"]
    assert "MAT-MR-2026-00046" not in out
    assert _group(out, "No legible para ti") == _lines(out, "W9")


# ------------------------------------------------ S4: no hidden counts ----

def test_unreadable_work_orders_are_not_counted(w):
    _clean_plan(w)
    w.rights.discard(("Work Order", "read", WO_GEL))
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "W1") == [f"- W1 {PLAN}: Work Order: no legible para ti / not readable by you"]
    assert WO_GEL not in out and not re.search(r"\d+ órdenes de trabajo", out)


# ------------------------------------------------ S2: the V1 API route ----

def test_v1_api_route_answers_before_the_help_words_and_the_provider(w, monkeypatch):
    so = "SAL-ORD-2026-00014-Ayuda Humanitaria Inventada AC"
    _order(w, so)
    _plan(w, orders=(so,), sales_order=so)
    calls = _no_provider(monkeypatch)
    from raven_ai_agent.api import agent as agent_mod
    from raven_ai_agent.api import agent_role, ai_settings

    monkeypatch.setattr(agent_role, "require_agent_role", lambda: None)
    monkeypatch.setattr(ai_settings, "api_switched_off", lambda: None)
    out = agent_mod.process_message(f"auditar rama 0 {so}")
    assert out["response"].startswith(f"Rama 0 del plan {PLAN}:") and calls == []
    assert "CAPABILITIES" not in out["response"]


def test_v1_process_query_answers_before_the_help_words(w, monkeypatch):
    so = "SAL-ORD-2026-00014-Ayuda Humanitaria Inventada AC"
    _order(w, so)
    _plan(w, orders=(so,), sales_order=so)
    from raven_ai_agent.api.agent import CAPABILITIES_LIST, RaymondLucyAgent

    agent = SimpleNamespace(execute_workflow_command=MagicMock(side_effect=AssertionError("router")))
    with _cg().chat_scope(AUTHOR, "api", "api"):
        out = RaymondLucyAgent.process_query(agent, f"auditar rama 0 {so}")
    assert out["response"].startswith(f"Rama 0 del plan {PLAN}:") and out["response"] != CAPABILITIES_LIST


# ------------------------------------- fix round 2, A: C1 = workflow state ----
NO_WF = ("no verificable: este sitio no tiene el flujo de confirmación / "
         "not checkable: this site has no confirmation workflow")


def _wf_plan(w, state, docstatus=0):
    _order(w, SO1)
    _plan(w, docstatus=docstatus, wf=state)


def test_c1_draft_is_not_confirmed_and_stops_at_r06(w):
    _wf_plan(w, "Draft")
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [f"- C1 {PLAN}: el plan no está confirmado (estado Draft)"]
    state, step, role = _state(out)
    assert state == "R0.5" and "(C1)" in step and role == "Planeación"
    assert _lines(out, "C1")[0] in _group(out, "P (")


@pytest.mark.parametrize("wf,who", [("Awaiting Production", "Producción"), ("Awaiting Quality", "Calidad")])
def test_c1_awaiting_names_the_missing_confirmation_exactly(w, wf, who):
    _wf_plan(w, wf)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [f"- C1 {PLAN}: falta la confirmación de {who}"]
    state, step, role = _state(out)
    assert state == "R0.5" and "(C1" in step and role == who


@pytest.mark.parametrize("wf,docstatus", [("Confirmed", 0), ("Submitted", 1)])
def test_c1_confirmed_or_submitted_passes(w, wf, docstatus):
    _wf_plan(w, wf, docstatus=docstatus)
    _comments(w)  # TASKS-528: with its forward transitions recorded
    w.docs[("Production Plan", PLAN)]["workflow_state"] = wf
    out = _audit(f"auditar rama 0 {PLAN}")
    assert not [ln for ln in _lines(out, "C1") if ln not in _group(out, "I (")]
    assert _state(out)[0] == "R0.6"


def test_c1_cancelled_is_not_confirmed(w):
    _wf_plan(w, "Cancelled")
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [f"- C1 {PLAN}: el plan no está confirmado (estado Cancelled)"]


def test_c1_no_workflow_is_not_checkable_and_r06_is_not_reached(w):
    w.tables["Workflow"] = []
    _wf_plan(w, "Confirmed")  # a stale field value does not count without a workflow
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [f"- C1 {PLAN}: {NO_WF}"]
    assert _lines(out, "C1")[0] in _group(out, "P (")
    state, step, role = _state(out)
    assert state == "R0.5" and "flujo de confirmación" in step and role == "Sistemas"


def test_c1_a_user_with_both_roles_makes_no_difference(w):
    both = "both.t527@example.invalid"
    w.user_roles[both] = ["Manufacturing User", "Quality Manager"]
    _wf_plan(w, "Awaiting Quality")
    # the old evidence (comments by a user holding both roles) is not read any more
    w.row("Comment", reference_doctype="Production Plan", reference_name=PLAN, comment_type="Comment",
          owner=both, content="ok")
    w.row("Workflow Action", reference_doctype="Production Plan", reference_name=PLAN, status="Completed",
          workflow_state="Awaiting Production", completed_by=both, completed_by_role="Manufacturing User",
          modified="2026-12-15 09:00:00")
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [f"- C1 {PLAN}: falta la confirmación de Calidad"]
    assert not any(dt == "Comment" and (f or {}).get("comment_type") == "Comment"
                   for dt, f in w.get_all_calls)


def test_c1_completed_workflow_actions_are_not_read_tasks_528(w):
    """TASKS-528 B3: a send-back completes Workflow Action rows too, so they
    name no confirmer; Versions (or Workflow comments) do."""
    _wf_plan(w, "Awaiting Quality")
    w.row("Workflow Action", reference_doctype="Production Plan", reference_name=PLAN, status="Completed",
          workflow_state="Awaiting Production", completed_by=PRODUCER, completed_by_role="Manufacturing User",
          modified="2026-12-15 09:00:00")
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [f"- C1 {PLAN}: falta la confirmación de Calidad"]
    assert not any(dt == "Workflow Action" for dt, _f in w.get_all_calls)


def test_c1_confirmers_fall_back_to_versions_of_the_state_field(w):
    _wf_plan(w, "Confirmed")
    w.row("Version", ref_doctype="Production Plan", docname=PLAN, owner=PRODUCER, creation="2026-12-15 09:00:00",
          data=json.dumps({"changed": [["workflow_state", "Awaiting Production", "Awaiting Quality"]]}))
    w.row("Version", ref_doctype="Production Plan", docname=PLAN, owner=QUALITY, creation="2026-12-15 10:00:00",
          data=json.dumps({"changed": [["workflow_state", "Awaiting Quality", "Confirmed"]]}))
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [f"- C1 {PLAN}: confirmado en el flujo: Producción por Producción; "
                                 f"Calidad por Calidad"]


def test_c1_confirmers_last_fallback_is_the_workflow_comment(w):
    _wf_plan(w, "Confirmed")
    w.row("Comment", reference_doctype="Production Plan", reference_name=PLAN, comment_type="Workflow",
          owner=QUALITY, content="Confirmed", creation="2026-12-15 10:00:00")
    w.row("Comment", reference_doctype="Production Plan", reference_name=PLAN, comment_type="Comment",
          owner=PRODUCER, content="Awaiting Quality", creation="2026-12-15 09:00:00")  # not a workflow record
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [f"- C1 {PLAN}: confirmado en el flujo: Calidad por Calidad"]


def test_c1_no_comment_based_code_left():
    import inspect

    from raven_ai_agent.api.handlers import branch0_audit

    src = inspect.getsource(branch0_audit)
    assert '"comment_type": "Comment"' not in src and "PRODUCTION_ROLES" not in src


# ------------------------------------- fix round 2, B: W7 hold target ----
HOLD = "Mix Retencion Calidad - AMB"


def _w7_plan(w, hold=1, row_src="Mix Proceso - AMB", wo_src="Mix Materia Prima - AMB"):
    _clean_plan(w)
    _wo_set(w, WO_MX, fg_warehouse=HOLD)
    _wo_set(w, WO_PT, source_warehouse=wo_src,
            required_items=[SimpleNamespace(item_code=MX, source_warehouse=row_src),
                            SimpleNamespace(item_code=RM, source_warehouse="Mix Materia Prima - AMB")])
    w.put("Warehouse", HOLD, custom_qc_hold=hold)
    w.allow("Warehouse", "read")


def test_w7_hold_target_not_the_consumers_source_names_both_warehouses(w):
    _w7_plan(w)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "W7") == ["- W7 MFG-WO-2026-00102: su producto MX-ALOE-POLVO-200X lo consume MFG-WO-2026-00101: "
                                 "el destino Mix Retencion Calidad - AMB es un almacén en retención y no es el origen "
                                 "Mix Proceso - AMB de MFG-WO-2026-00101"]
    assert _lines(out, "W7")[0] in _group(out, "I (")
    assert ("Warehouse", "read", AUTHOR) in w.meta_calls


def test_w7_flag_set_but_target_is_the_consumers_source_no_line(w):
    _w7_plan(w, row_src=HOLD)
    assert "W7" not in _ids(_audit(f"auditar rama 0 {PLAN}"))


def test_w7_no_flag_no_line(w):
    _w7_plan(w, hold=0)
    assert "W7" not in _ids(_audit(f"auditar rama 0 {PLAN}"))


def test_w7_row_without_source_uses_the_consumers_own_source_warehouse(w):
    _w7_plan(w, row_src=None, wo_src=HOLD)
    assert "W7" not in _ids(_audit(f"auditar rama 0 {PLAN}"))
    _wo_set(w, WO_PT, source_warehouse="Mix Materia Prima - AMB")
    assert "el origen Mix Materia Prima - AMB" in _lines(_audit(f"auditar rama 0 {PLAN}"), "W7")[0]


def test_w7_without_level_one_read_is_not_readable(w):
    _w7_plan(w)
    w.level_roles[("Warehouse", 1)] = {"Quality Manager"}
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "W7") == [f"- W7 {WO_MX}: Warehouse: no legible para ti / not readable by you"]
    assert _group(out, "No legible para ti") == _lines(out, "W7")
    assert "retención" not in out  # the flag was not read


def test_w7_without_the_warehouse_read_is_not_readable(w):
    _w7_plan(w)
    w.rights.discard(("Warehouse", "read", HOLD))
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "W7") == [f"- W7 {WO_MX}: Warehouse: no legible para ti / not readable by you"]


def test_w7_an_order_not_made_by_the_plan_is_not_judged(w):
    _w7_plan(w)
    _wo_set(w, WO_MX, production_plan=None)
    assert "W7" not in _ids(_audit(f"auditar rama 0 {PLAN}"))


def test_w7_has_no_warehouse_names_in_the_code_and_w5_stays_unbuilt():
    import inspect

    from raven_ai_agent.api.handlers import branch0_audit

    src = inspect.getsource(branch0_audit)
    assert "W7 no construido" not in src and "W5 no construido" in branch0_audit.__doc__
    assert not re.search(r"Terminado|Retenci|Hold - |FG Hold", src)



# ------------------------------------- fix round 2, C: site defects ----

def test_rule3_planner_without_sales_order_read(w):
    """C1 of the scratch site: the real planner (Planeacion + Manufacturing
    User) has no Sales Order read."""
    _clean_plan(w)
    w.user_roles[AUTHOR] = ["AI Agent User", "Planeacion", "Manufacturing User"]
    w.doctype_rights.discard(("Sales Order", "read"))
    w.rights.discard(("Sales Order", "read", SO1))
    out = _audit(f"auditar rama 0 {PLAN}")
    first = out.splitlines()[0]
    assert "Submit del pedido" not in first and f"pedido {PLAN}" not in out
    # round 2b: an unreadable gate is a gap, the state stops at O1's level
    assert _state(out) == ("R0.0", "O1 no legible para ti: pedir la auditoría a quien pueda leer Sales Order",
                           "Ventas")
    assert "Sin comprobar" not in out
    blind = _group(out, "No legible para ti")
    for cid in ("O1", "O2", "O3", "O4", "O5", "O6", "P1"):
        assert f"- {cid} {PLAN}: pedidos de venta: no legible para ti / not readable by you" in blind
    assert "pedidos 0" not in out and SO1 not in out
    assert not [ln for ln in out.splitlines()[1:] if "no legible" in ln and ln not in blind]


def test_rule3_asked_by_order_name_without_sales_order_read(w):
    _clean_plan(w)
    w.doctype_rights.discard(("Sales Order", "read"))
    w.rights.discard(("Sales Order", "read", SO1))
    out = _audit(f"auditar rama 0 {SO1}")
    assert out.startswith("No encuentro") and "Rama 0" not in out


def test_unreadable_lines_are_their_own_last_group_never_a_defect(w):
    _submitted_plan(w)
    w.rights.discard(("Item", "read", GEL))
    w.doctype_rights.discard(("AMB Plan Work Order Defaults", "read"))
    w.rights.discard((SETTINGS, "read", SETTINGS))
    out = _audit(f"auditar rama 0 {PLAN}")
    lines = out.splitlines()
    heads = [ln for ln in lines if not ln.startswith("- ") and ln.endswith(":")]
    assert heads[-1] == "No legible para ti / not readable by you:"
    blind = _group(out, "No legible para ti")
    assert blind and all("no legible" in ln for ln in blind)
    assert not any("no legible" in ln for ln in _group(out, "D (") + _group(out, "S (") + _group(out, "P (")
                   + _group(out, "I ("))


def test_markdown_safe_no_underscore_pairs_reach_the_text(w):
    _submitted_plan(w)
    w.row("Version", ref_doctype="Work Order", docname=WO_MX, owner=PLANNER, creation="2026-12-15 10:31:07",
          data=json.dumps({"changed": [["fg_warehouse", "a", "Producto Terminado - AMB"],
                                       ["use_multi_level_bom", 0, 1]]}))
    _wo_set(w, WO_MX, use_multi_level_bom=1, skip_transfer=1)
    from raven_ai_agent.api.handlers import branch0_audit

    out = branch0_audit.for_raven(_audit_raw(f"auditar rama 0 {PLAN}"))
    plain = out.replace("\\_", "")
    assert not re.search(r"_\S+?_", plain) and "_" not in plain
    for field in ("fg_warehouse", "wip_warehouse", "source_warehouse", "skip_transfer", "use_multi_level_bom"):
        assert field not in out


def test_markdown_safe_a_name_with_underscores_is_escaped():
    from raven_ai_agent.api.handlers import branch0_audit

    assert branch0_audit._md("a_b_c *x* `y`") == r"a\_b\_c \*x\* \`y\`"
    assert branch0_audit._md("[x](http://e.invalid) # ~~y~~ > q") == (
        r"\[x\]\(http://e.invalid\) \# &#126;&#126;y&#126;&#126; \> q")
    assert branch0_audit._md("- a") == r"\- a" and branch0_audit._md("+ a") == r"\+ a"
    assert branch0_audit._md("12. a") == r"12\. a" and branch0_audit._md("a\\b") == "a\\\\b"


def test_w9_site_shape_manufacture_and_purchase_requests_pass(w):
    """C4: ERPNext's make_material_request makes one Manufacture request for
    the plan's Manufacture rows and one Purchase request for the rest (the
    scratch site: MR-00001 Manufacture, MR-00002 Purchase)."""
    _clean_plan(w)
    plan = w.docs[("Production Plan", PLAN)]
    plan["mr_items"] = [SimpleNamespace(item_code=GEL, quantity=2.0, material_request_type="Manufacture"),
                        SimpleNamespace(item_code=RM, quantity=40, material_request_type="Purchase")]
    w.tables["Material Request"] = [r for r in w.tables.get("Material Request", []) if r["name"] != MR]
    w.tables["Material Request Item"] = []
    w.put("Material Request", "MAT-MR-2026-00001", docstatus=1, material_request_type="Manufacture",
          children=(("items", "Material Request Item"),),
          items=[{"item_code": GEL, "qty": 2.0, "stock_qty": 2.0, "production_plan": PLAN}])
    w.put("Material Request", "MAT-MR-2026-00002", docstatus=1, material_request_type="Purchase",
          children=(("items", "Material Request Item"),),
          items=[{"item_code": RM, "qty": 40, "stock_qty": 40, "production_plan": PLAN}])
    out = _audit(f"auditar rama 0 {PLAN}")
    assert "W9" not in _ids(out) and _state(out)[0] == "R0.9"


def test_a_plan_naming_no_order_never_names_the_plan_as_an_order(w):
    _plan(w, orders=(), sales_order="")
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "O1") == [f"- O1 {PLAN}: el plan no nombra ningún pedido de venta"]
    state, step, role = _state(out)
    assert state == "R0.0" and "Submit del pedido" not in step and "(O1)" in step


def test_c1_version_fallback_reads_only_the_state_field(w):
    _wf_plan(w, "Confirmed")
    w.row("Version", ref_doctype="Production Plan", docname=PLAN, owner=SELLER, creation="2026-12-15 11:00:00",
          data=json.dumps({"changed": [["description", "Awaiting Quality", "otra cosa"]]}))
    w.row("Version", ref_doctype="Production Plan", docname=PLAN, owner=QUALITY, creation="2026-12-15 10:00:00",
          data=json.dumps({"changed": [["workflow_state", "Awaiting Quality", "Confirmed"]]}))
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [f"- C1 {PLAN}: confirmado en el flujo: Calidad por Calidad"]


# ------------------------------------- the demand ruling: O7 (I) ----

def _stray_world(w, docstatus=0):
    _order(w, SO1, qty=200)
    _order(w, SO_DRAFT, docstatus=docstatus, qty=80)
    _plan(w, orders=(SO1,), qty=200)


def test_o7_a_stray_draft_leaves_state_and_p1_untouched(w):
    _plan(w, orders=(SO1,), qty=200)
    _order(w, SO1, qty=200)
    before = _audit(f"auditar rama 0 {PLAN}")
    _order(w, SO_DRAFT, docstatus=0, qty=80)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "O7") == [f"- O7 {SO_DRAFT}: mismo cliente, artículo y fecha de entrega que {SO1}, y no "
                                 f"está en el plan (estado Draft)"]
    assert out.splitlines()[0] == before.splitlines()[0]
    assert _lines(out, "P1") == _lines(before, "P1") == [] and "O1" not in _ids(out)


def test_o7_a_cancelled_order_does_not_appear(w):
    _stray_world(w, docstatus=2)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert "O7" not in _ids(out) and SO_DRAFT not in out


def test_o7_an_unreadable_order_is_neither_named_nor_counted(w):
    _stray_world(w)
    w.rights.discard(("Sales Order", "read", SO_DRAFT))
    out = _audit(f"auditar rama 0 {PLAN}")
    assert "O7" not in _ids(out) and SO_DRAFT not in out and "no legible" not in out


def test_o7_with_no_plan_the_typed_order_is_the_demand(w):
    _stray_world(w)
    w.tables["Production Plan Sales Order"] = []
    w.tables["Production Plan Item"] = []
    out = _audit(f"auditar rama 0 {SO1}")
    assert out.startswith(f"Rama 0 del pedido {SO1}:")
    assert _lines(out, "O7") == [f"- O7 {SO_DRAFT}: mismo cliente, artículo y fecha de entrega que {SO1}, y no "
                                 f"está en la auditoría (estado Draft)"]
    assert _state(out)[0] == "R0.1"


def test_round2b_an_unreadable_w6_settings_single_stops_at_r07(w):
    _clean_plan(w)
    w.doctype_rights.discard((SETTINGS, "read"))
    w.rights.discard((SETTINGS, "read", SETTINGS))
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _state(out) == ("R0.7", "W6 no legible para ti: pedir la auditoría a quien pueda leer "
                                   "AMB Plan Work Order Defaults", "Sistemas")
    assert _lines(out, "W6") and all(ln in _group(out, "No legible para ti") for ln in _lines(out, "W6"))
    assert "Sin comprobar" not in out


def test_round2b_an_unreadable_non_gate_only_sits_in_its_group(w):
    _w7_plan(w, hold=1)
    _wo_set(w, WO_MX, fg_warehouse="Mix Terminado - AMB")
    w.level_roles[("Warehouse", 1)] = {"Quality Manager"}
    w.put("Warehouse", "Mix Terminado - AMB", custom_qc_hold=1)
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "W7") and _state(out)[0] == "R0.9"


# ------------------------------------- fix round 3 (second read rd2) ----

def test_r3_a_cancelled_own_order_stays_in_the_demand_and_gates(w):
    """The reader's X1: a Draft plan names SO1 (submitted) and SO2 (cancelled)."""
    _order(w, SO1, qty=200)
    _order(w, SO2, qty=150, docstatus=2)
    _plan(w, orders=(SO1, SO2), qty=200, wf="Confirmed")
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "O1") == [f"- O1 {SO2}: pedido cancelado"]
    assert _lines(out, "O1")[0] in _group(out, "S (")
    # round 4: a cancelled order cannot be submitted
    assert _state(out) == ("R0.0", f"enmendar el pedido {SO2} o quitarlo del plan (O1)", "Ventas")
    assert "Submit" not in _state(out)[1]


def test_r3_an_own_order_that_no_longer_exists_gates_and_is_not_unreadable(w):
    gone = "SAL-ORD-2026-00099-Cliente Ficticio SA de CV"
    _order(w, SO1, qty=200)
    _plan(w, orders=(SO1, gone), qty=200, wf="Confirmed")
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "O1") == [f"- O1 {gone}: el plan nombra un pedido que no existe"]
    assert "no legible" not in out and "pedir la auditoría" not in out
    state, step, role = _state(out)
    assert (state, step, role) == ("R0.0", f"quitar del plan el pedido {gone}, que no existe (O1)", "Planeación")


def test_r3_c1_reads_the_workflows_own_state_field(w):
    w.tables["Workflow"][0]["workflow_state_field"] = "estado_confirmacion"
    _wf_plan(w, "Draft")
    w.docs[("Production Plan", PLAN)]["estado_confirmacion"] = "Awaiting Quality"
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "C1") == [f"- C1 {PLAN}: falta la confirmación de Calidad"]
    w.docs[("Production Plan", PLAN)]["estado_confirmacion"] = "Confirmed"
    w.row("Version", ref_doctype="Production Plan", docname=PLAN, owner=QUALITY, creation="2026-12-15 10:00:00",
          data=json.dumps({"changed": [["estado_confirmacion", "Awaiting Quality", "Confirmed"]]}))
    assert _state(_audit(f"auditar rama 0 {PLAN}"))[0] == "R0.6"


def test_r3_c1_workflow_lookup_writes_no_framework_cache(w):
    _wf_plan(w, "Confirmed")
    _audit(f"auditar rama 0 {PLAN}")
    assert w.writes == [] and not any(k.startswith("workflow::") for k in w.cache.data)
    assert [c for c in w.db.get_value.call_args_list if c.args[:2] == (
        "Workflow", {"document_type": "Production Plan", "is_active": 1})]


def test_r3_w6_without_the_item_group_right_is_not_readable(w):
    _clean_plan(w)
    w.doctype_rights.discard(("Item Group", "read"))
    out = _audit(f"auditar rama 0 {PLAN}")
    w6 = _lines(out, "W6")
    assert w6 and all(ln.endswith("Item Group: no legible para ti / not readable by you") for ln in w6)
    assert _state(out) == ("R0.7", "W6 no legible para ti: pedir la auditoría a quien pueda leer Item Group",
                           "Planeación")


def test_r3_w7_an_order_never_consumes_its_own_product(w):
    _w7_plan(w)
    _wo_set(w, WO_PT, required_items=[SimpleNamespace(item_code=RM, source_warehouse="Mix Materia Prima - AMB")])
    _wo_set(w, WO_MX, required_items=[SimpleNamespace(item_code=MX, source_warehouse="Mix Proceso - AMB")])
    assert "W7" not in _ids(_audit(f"auditar rama 0 {PLAN}"))


def test_r3_w7_on_a_site_without_the_hold_flag_is_not_checkable(w):
    _w7_plan(w)
    w.missing_fields.add(("Warehouse", "custom_qc_hold"))
    out = _audit(f"auditar rama 0 {PLAN}")
    assert _lines(out, "W7") == [f"- W7 {PLAN}: no verificable: este sitio no tiene la marca de retención en Almacén / "
                                 f"not checkable: this site has no hold flag on Warehouse"]
    assert _lines(out, "W7")[0] in _group(out, "I (")
    assert not [c for c in w.db.get_value.call_args_list if c.args[:1] == ("Warehouse",)]


def test_r3_unreadable_p6_with_no_sub_rows_gives_the_unreadable_bom_step(w):
    """The reader's X3."""
    _order(w, SO1)
    _plan(w, wf="Confirmed")
    w.docs[("Production Plan", PLAN)]["sub_assembly_items"] = []
    w.rights.discard(("BOM", "read", "BOM-MX-ALOE-001"))
    out = _audit(f"auditar rama 0 {PLAN}")
    state, step, role = _state(out)
    assert state == "R0.3" and step == "P6 no legible para ti: pedir la auditoría a quien pueda leer BOM"
    assert "explotar la cadena" not in step


def test_r3_markdown_a_link_shaped_name_cannot_render_as_a_link(w):
    so = "SAL-ORD-2026-00015-[x](http://e.invalid) # Cliente > Ficticio ~~SA~~"
    _order(w, so, docstatus=0)
    _plan(w, orders=(so,), sales_order=so)
    from raven_ai_agent.api.handlers import branch0_audit

    raw = branch0_audit.for_raven(_audit_raw(f"auditar rama 0 {so}"))
    assert raw.count(r"\[x\]\(http://e.invalid\)") >= 2  # the first line and the O1 line
    assert "[x](" not in raw and "](http" not in raw and "~~" not in raw
    assert r"\[x\]\(http://e.invalid\)" in raw and r"\#" in raw and r"\>" in raw


# ------------------------------------- fix round 4: plain text, Raven form ----
import markdown2  # noqa: E402  (Frappe's md_to_html is markdown2 with these extras, frappe/utils/data.py:2434)

MD_EXTRAS = {"fenced-code-blocks": None, "tables": None, "header-ids": None, "toc": None, "highlightjs-lang": None,
             "html-classes": {"table": "table table-bordered", "img": "screenshot"}}
ODD_SO = "SAL-ORD-2026-00016-[x](http://e.invalid) # Cliente_Raro > SA ~~b~~ *c*"
HEADINGS = ("D (defecto de la app):", "P (falta de proceso):", "S (descuido de una persona):", "I (información):",
            "No legible para ti / not readable by you:")


def _odd_world(w):
    _submitted_plan(w)
    _order(w, ODD_SO, docstatus=0)
    w.docs[("Production Plan", PLAN)]["sales_orders"].append(SimpleNamespace(sales_order=ODD_SO))
    w.rights.discard(("Item", "read", GEL))


def test_r4_the_answer_is_plain_text_every_finding_line_starts_with_a_dash(w):
    _odd_world(w)
    raw = _audit_raw(f"auditar rama 0 {PLAN}")
    assert "\\" not in raw and "&#126;" not in raw and ODD_SO in raw
    body = raw.splitlines()[1:]
    assert all(ln.startswith("- ") or ln in HEADINGS or re.match(r"^(\d+ revisiones correctas|\(lista cortada)", ln)
               for ln in body), body
    assert {ln for ln in body if ln.endswith(":") and not ln.startswith("- ")} <= set(HEADINGS)


def test_r4_api_routes_return_plain_text(w, monkeypatch):
    _odd_world(w)
    from raven_ai_agent.api import agent as agent_mod
    from raven_ai_agent.api import agent_role, ai_settings
    from raven_ai_agent.api.agent import RaymondLucyAgent
    from raven_ai_agent.api.command_router import CommandRouterMixin

    _no_provider(monkeypatch)
    monkeypatch.setattr(agent_role, "require_agent_role", lambda: None)
    monkeypatch.setattr(ai_settings, "api_switched_off", lambda: None)
    texts = [agent_mod.process_message(f"auditar rama 0 {PLAN}")["response"]]
    agent = SimpleNamespace(execute_workflow_command=MagicMock(side_effect=AssertionError("router")))
    with _cg().chat_scope(AUTHOR, "api", "api"):
        texts.append(RaymondLucyAgent.process_query(agent, f"auditar rama 0 {PLAN}")["response"])
        router = SimpleNamespace(user=AUTHOR)
        res = CommandRouterMixin.execute_workflow_command(router, f"auditar rama 0 {PLAN}")
        texts.append(res["message"])
    for t in texts:
        assert t.startswith(f"Rama 0 del plan {PLAN}:") and "\\" not in t and "&#126;" not in t and ODD_SO in t


def test_r4_the_raven_post_is_escaped_and_renders_as_a_list(w, monkeypatch):
    _odd_world(w)
    chat = V1Chat(w, monkeypatch, v2=True)
    posted = chat.say(f"@ai auditar rama 0 {PLAN}")  # the raw string handed to bot.send_message
    lines = posted.split("\n")
    assert lines[0].startswith(f"Rama 0 del plan {PLAN}:") and lines[1] == ""
    assert r"\[x\]\(http://e.invalid\) \# Cliente\_Raro \> SA &#126;&#126;b&#126;&#126; \*c\*" in posted
    findings = [ln for ln in lines if ln.startswith("-") or ln.startswith("\\-")]
    assert findings and all(ln.startswith("- ") for ln in findings)
    for head in HEADINGS:
        if head in lines:
            i = lines.index(head)
            assert lines[i - 1] == "" and lines[i + 1] == ""
    html = markdown2.markdown(posted, extras=MD_EXTRAS)
    assert html.count("<li>") == len(findings) and "<ul>" in html
    assert "<a " not in html and "<em>" not in html and "<del>" not in html and "<strong>" not in html
    assert "<h1" not in html and "<blockquote>" not in html
    assert "\\" not in re.sub(r"<[^>]+>", "", html)
    assert "[x](http://e.invalid)" in html and "Cliente_Raro" in html


def test_r4_exists_is_asked_only_after_a_refused_read(w):
    gone = "SAL-ORD-2026-00099-Cliente Ficticio SA de CV"
    _order(w, SO1, qty=200)
    _plan(w, orders=(SO1, gone), qty=200, wf="Confirmed")
    log = []
    real_exists = w.db.exists.side_effect
    real_perm = w.frappe.has_permission.side_effect
    w.db.exists.side_effect = lambda dt, name=None, *a, **k: (log.append(("exists", dt, name)), real_exists(dt, name, *a, **k))[1]
    w.frappe.has_permission.side_effect = lambda doctype=None, ptype="read", doc=None, user=None, **k: (
        log.append(("read", doctype, getattr(doc, "name", doc))), real_perm(doctype, ptype, doc, user, **k))[1]
    _audit(f"auditar rama 0 {PLAN}")
    so_exists = [e for e in log if e[0] == "exists" and e[1] == "Sales Order" and e[2] in (SO1, gone)]
    assert so_exists == [("exists", "Sales Order", gone)]  # never for the readable SO1
    i = log.index(("exists", "Sales Order", gone))
    assert ("read", "Sales Order", gone) in log[:i]


# ------------------------------------- fix round 5 (rd4) ----

def test_r5_the_unknown_name_sentence_is_plain_text(w):
    name = "SAL-ORD-2026-00999-[x](http://e.invalid) Cliente_Raro ~~SA~~"
    out = _audit(f"auditar rama 0 {name}")
    assert out == (f"No encuentro un pedido de venta ni un plan de producción llamado «{name}» que puedas leer. / "
                   f"I find no Sales Order or Production Plan named «{name}» that you may read.")


def test_r5_the_count_line_is_its_own_paragraph_after_the_last_list_item(w):
    from raven_ai_agent.api.handlers import branch0_audit

    _submitted_plan(w)
    form = branch0_audit.for_raven(_audit(f"auditar rama 0 {PLAN}"))
    lines = form.split("\n")
    i = next(k for k, ln in enumerate(lines) if ln.endswith("revisiones correctas"))
    assert lines[i - 1] == "" and lines[i - 2].startswith("- ")
    html = markdown2.markdown(form, extras=MD_EXTRAS)
    assert re.search(r"</ul>\s*<p>\d+ revisiones correctas</p>", html)


def _fallback_world(w, monkeypatch):
    """No Raven Bot: _post_pre_reply inserts a Raven Message itself."""
    from raven_ai_agent.api import agent as agent_mod

    chat = V1Chat(w, monkeypatch, v2=True)
    monkeypatch.setattr(agent_mod, "_answering_bot", lambda *a, **k: None)
    monkeypatch.setattr(agent_mod, "publish_message_created_event", lambda *a, **k: None, raising=False)
    inserted = []
    real_get_doc = w.frappe.get_doc.side_effect

    def get_doc(*args, **kw):
        if args and isinstance(args[0], dict) and args[0].get("doctype") == "Raven Message":
            inserted.append(dict(args[0]))
            return MagicMock()
        return real_get_doc(*args, **kw)
    monkeypatch.setattr(w.frappe, "get_doc", MagicMock(side_effect=get_doc))
    monkeypatch.setattr(w.frappe, "utils", SimpleNamespace(md_to_html=lambda t: markdown2.markdown(t, extras=MD_EXTRAS)),
                        raising=False)
    return chat, inserted


def test_r5_hook_fallback_without_a_bot_stores_the_rendered_list_not_the_escapes(w, monkeypatch):
    _odd_world(w)
    chat, inserted = _fallback_world(w, monkeypatch)
    chat.say(f"@ai auditar rama 0 {PLAN}")
    assert len(inserted) == 1
    text = inserted[0]["text"]
    assert text.startswith(f"<p>Rama 0 del plan {PLAN}:") and "<ul>" in text and "<li>" in text
    assert "\\" not in text and "<a " not in text and "<em>" not in text and "[x](http://e.invalid)" in text


def test_r5_hook_bot_branch_posts_the_markdown_form(w, monkeypatch):
    _odd_world(w)
    chat = V1Chat(w, monkeypatch, v2=True)
    posted = chat.say(f"@ai auditar rama 0 {PLAN}")
    assert r"\[x\]\(http://e.invalid\)" in posted and posted.split("\n")[1] == ""


def test_r5_other_pre_replies_keep_the_shared_behaviour(w, monkeypatch):
    from raven_ai_agent.api import agent as agent_mod

    _chat, inserted = _fallback_world(w, monkeypatch)
    agent_mod._post_pre_reply("CH-1", "texto_simple [x](y)", None)
    assert inserted[-1]["text"] == "texto_simple [x](y)"


@pytest.mark.parametrize("handle", ["@sales_order_bot", "@manufacturing"])
def test_r5_a_bot_handle_answers_the_audit_in_the_hook_in_markdown_form(w, monkeypatch, handle):
    _odd_world(w)
    calls = _no_provider(monkeypatch)
    from raven_ai_agent.skills import router as skill_router

    monkeypatch.setattr(skill_router.SkillRouter, "route", MagicMock(side_effect=AssertionError("SkillRouter")),
                        raising=False)
    chat = V1Chat(w, monkeypatch, v2=False)
    posted = chat.say(f"{handle} auditar rama 0 {PLAN}")
    assert posted.startswith(f"Rama 0 del plan {PLAN}:") and posted.split("\n")[1] == ""
    assert r"\[x\]\(http://e.invalid\)" in posted and calls == []


# ------------------------------------- fix round 5b: the name as typed ----

@pytest.mark.parametrize("handle", ["@executive", "@sales_order_follow_up", "@rnd_bot", "@iot"])
def test_r5b_a_lowercasing_handle_audits_the_name_as_typed(w, monkeypatch, handle):
    so = "SO-00126-Cliente Ficticio Mixto SA"
    _order(w, so)
    _plan(w, orders=(so,), sales_order=so)
    calls = _no_provider(monkeypatch)
    chat = V1Chat(w, monkeypatch, v2=False)
    posted = chat.say(f"{handle} auditar rama 0 {so}")
    assert posted.startswith(f"Rama 0 del plan {PLAN}:") and calls == []
    low = chat.say(f"{handle} auditar rama 0 {so.lower()}")
    assert low.startswith("No encuentro un pedido de venta ni un plan de producción llamado")
    assert so.lower() in low and PLAN not in low


# ------------------------------------- fix round 6 (rd5) ----
NOT_FOUND = "No encuentro un pedido de venta ni un plan de producción llamado"


@pytest.mark.parametrize("handle", ["@ai", "@sales_order_bot", "@executive"])
@pytest.mark.parametrize("shape", ["inside", "trailing"])
def test_r6_a_mention_in_or_after_the_name_stays_part_of_it_on_every_route(w, monkeypatch, handle, shape):
    _order(w, SO1)
    _plan(w)
    _no_provider(monkeypatch)
    chat = V1Chat(w, monkeypatch, v2=False)
    name = SO1.replace("Cliente ", "Cliente @iot ") if shape == "inside" else f"{SO1} @iot"
    posted = chat.say(f"{handle} auditar rama 0 {name}")
    assert posted.startswith(NOT_FOUND) and f"«{name}»" in posted and PLAN not in posted
    # the same text with no stray mention finds it, on the same route
    assert chat.say(f"{handle} auditar rama 0 {SO1}").startswith(f"Rama 0 del plan {PLAN}:")


def test_r6_both_routes_read_the_same_name_from_the_same_text():
    from raven_ai_agent.api.agent import _typed_query

    for tail in ("SO-1 Cliente SA", "SO-1 Cliente @iot SA", "SO-1 Cliente SA @iot", "X@iot"):
        a = _typed_query(f"@ai auditar rama 0 {tail}")
        b = _typed_query(f"@sales_order_bot auditar rama 0 {tail}")
        c = _typed_query(f"@executive @iot auditar rama 0 {tail}")
        assert a == b == c == f"auditar rama 0 {tail}"


def test_r6_other_handle_route_asks_every_right_for_the_message_owner(w, monkeypatch):
    _clean_plan(w)
    _no_provider(monkeypatch)
    chat = V1Chat(w, monkeypatch, v2=False)
    monkeypatch.setattr(w.frappe.session, "user", "Administrator", raising=False)  # e.g. an API insert
    w.checks.clear()
    posted = chat.say(f"@sales_order_bot auditar rama 0 {PLAN}")
    assert posted.startswith(f"Rama 0 del plan {PLAN}:")
    assert w.checks and {c[3] for c in w.checks} == {AUTHOR}


@pytest.mark.parametrize("handle,bot", [("@sales_order_bot", "sales_order_bot"), ("@executive", "executive")])
def test_r6_the_reply_is_posted_by_the_addressed_bot(w, monkeypatch, handle, bot):
    from raven_ai_agent.api import agent as agent_mod

    _clean_plan(w)
    _no_provider(monkeypatch)
    chat = V1Chat(w, monkeypatch, v2=False)
    asked = []
    real = agent_mod._answering_bot
    monkeypatch.setattr(agent_mod, "_answering_bot", lambda name=None, *a, **k: (asked.append(name), real(name))[1])
    assert chat.say(f"{handle} auditar rama 0 {PLAN}").startswith(f"Rama 0 del plan {PLAN}:")
    assert asked == [bot]
