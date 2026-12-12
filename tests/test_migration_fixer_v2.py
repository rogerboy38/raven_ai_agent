"""migration-fixer v2 tests — census-first, dry-run default, `!` executes,
draft-only writes, DoD JSON, honesty layer, bilingual (house v2 standard)."""
import os
import re
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture()
def frappe_mock():
    import frappe
    if not hasattr(frappe, "logger"):
        frappe.logger = MagicMock(return_value=MagicMock())
    frappe.conf = MagicMock()
    frappe.get_all = MagicMock(return_value=[])
    frappe.utils = MagicMock()
    frappe.utils.today = MagicMock(return_value="2026-07-06")
    return frappe


@pytest.fixture()
def lot_migrator(frappe_mock, monkeypatch):
    """TASKS-453 item F.3: executing the batch stage needs the role "AMB Lot Migrator" (second read, finding 7:
    every stage that writes: SO, BOM, batch, COA)."""
    monkeypatch.setattr(frappe_mock, "get_roles", MagicMock(return_value=["AMB Lot Migrator"]),
                        raising=False)
    return frappe_mock


def _skill():
    from raven_ai_agent.skills.migration_fixer.skill import MigrationFixerSkill
    return MigrationFixerSkill()


PILOT_JSON = {
    "folio": 752,
    "invoice_header": {"folio": 752, "cliente": "ACME TRADING", "factura": "F2227",
                       "fecha": "2024-01-15", "moneda": "USD"},
    "invoice_lines": [{"lote_real": "0612185231", "item_code": "ITEM_0612185231",
                       "descripcion": "ALOE QX ALOE 70%+ GOMA BB 30%",
                       "cantidad": 150.0, "precio": 101.81}],
    "coa_data": {},
}


def _census(so_refs=None, batch_status="MISSING", wo_refs=None):
    """Minimal census dict shaped like census.census_folio output."""
    from raven_ai_agent.skills.migration_fixer.census import STAGES
    stages = {s: {"status": "MISSING", "refs": [], "note": ""} for s in STAGES}
    if so_refs:
        stages["sales_order"] = {"status": "OK", "refs": so_refs, "note": "matched"}
    if wo_refs:
        stages["work_order"] = {"status": "OK", "refs": wo_refs, "note": "matched"}
    lots = {"0612185231": {
        "variants": ["0612185231", "612185231"],
        "batch_amb": {"status": batch_status, "refs": [], "note": ""},
        "native_batch": {"status": "MISSING", "refs": [], "note": ""},
        "c_source": {"source": "regenerated", "pack_kg": 25.0, "count": 6},
    }}
    return {"folio": 752, "header": {"cliente": "ACME TRADING", "factura": "F2227",
                                     "fecha": "2024-01-15", "lineas": 1},
            "stages": stages, "lots": lots, "issues": []}


@pytest.fixture()
def executor_env(frappe_mock):
    """execute_stage with sources + census patched to the pilot fixture."""
    src = MagicMock()
    src.load_folio_json = MagicMock(return_value=dict(PILOT_JSON))
    with patch("raven_ai_agent.skills.migration_fixer.executor.get_sources",
               return_value=src), \
         patch("raven_ai_agent.skills.migration_fixer.executor.census_folio") as cf:
        yield cf


class TestRouting:
    def test_v2_commands_score_pattern_confidence(self, frappe_mock):
        s = _skill()
        for q in ["migrate scan folio 752", "migrate scan 2024",
                  "migrate folio 752", "!migrate folio 752 stage so",
                  "migrar folio 752", "censo migración 2024",
                  "migrate help"]:
            can, conf = s.can_handle(q)
            assert can and conf >= 0.9, f"{q!r} scored {conf}"

    def test_legacy_commands_still_match(self, frappe_mock):
        s = _skill()
        for q in ["scan migration 2024", "fix folio 00752 confirm",
                  "compare folio 00752", "migration report 2025"]:
            assert s.can_handle(q)[0], f"{q!r} lost"


class TestCensusReadOnly:
    """Fixture-level guard: the census/sources modules must contain no write
    primitives at all — scan is read-only by construction, not by discipline."""

    FORBIDDEN = re.compile(
        r"\b(new_doc|insert|set_value|\.submit|delete_doc|db\.commit|rename_doc)\b")

    @pytest.mark.parametrize("module", ["census.py", "sources.py", "census_runner.py"])
    def test_no_write_primitives_in_source(self, module):
        base = os.path.join(os.path.dirname(__file__), "..",
                            "raven_ai_agent", "skills", "migration_fixer")
        with open(os.path.join(base, module)) as f:
            src = f.read()
        hits = self.FORBIDDEN.findall(src)
        assert not hits, f"{module} contains write primitives: {hits}"

    def test_scan_folio_returns_census_table(self, frappe_mock):
        # TASKS-501 A4 (point 11): census commands are System Manager only
        with patch("raven_ai_agent.skills.migration_fixer.census.census_folio",
                   return_value=_census(so_refs=["SO-00752-ACME TRADING"])), \
                patch("raven_ai_agent.api.agent_role.is_system_manager", return_value=True):
            r = _skill().handle("migrate scan folio 752")
        body = r["response"]
        assert "SO-00752-ACME TRADING" in body
        assert "solo lectura" in body.lower() or "read-only" in body.lower()


class TestLotLevelClassification:
    """Gate-COA finding (2026-07-06): the golden query returns ALL hierarchy
    levels (children copy the golden), so refs must be level-sorted (L1 first —
    it is the COA link target) and the note must count ACTUAL levels, not
    re-label every golden hit as L1."""

    def test_refs_l1_first_and_counts_by_actual_level(self, frappe_mock):
        from raven_ai_agent.skills.migration_fixer.census import _census_lot
        golden_hits = [  # modified-desc order: L3 first, like live dev
            {"name": "LOTE-26-28-0003", "custom_batch_level": "3", "batch_level": None,
             "parent_batch_amb": "LOTE-26-28-0002", "custom_golden_number": "0612185231",
             "item_code": "0612", "batch_id": None},
            {"name": "LOTE-26-28-0002", "custom_batch_level": "2", "batch_level": None,
             "parent_batch_amb": "LOTE-26-28-0001", "custom_golden_number": "0612185231",
             "item_code": "0612", "batch_id": None},
            {"name": "LOTE-26-28-0001", "custom_batch_level": "1", "batch_level": None,
             "parent_batch_amb": None, "custom_golden_number": "0612185231",
             "item_code": "0612", "batch_id": "0612185231"},
        ]
        def get_all(dt, filters=None, fields=None, **kw):
            if dt == "Batch AMB" and "custom_golden_number" in str(filters):
                return golden_hits
            return []
        frappe_mock.get_all = MagicMock(side_effect=get_all)
        frappe_mock.db.count = MagicMock(return_value=6)
        src = MagicMock()
        src.resolve_containers = MagicMock(return_value={"source": "regenerated", "count": 6})
        info = _census_lot(frappe_mock, src, "0612185231",
                           {"factura": "F2227"}, {"cantidad": 150})
        st = info["batch_amb"]
        assert st["refs"][0] == "LOTE-26-28-0001", st["refs"]
        assert st["status"] == "OK"
        assert "L1=1" in st["note"] and "L2=1" in st["note"] and "L3=1" in st["note"]
        assert "serial-rows=6" in st["note"]


class TestDryRunGating:
    def test_stage_command_defaults_to_plan(self, frappe_mock, lot_migrator):
        # TASKS-511 F2: the folio census behind every stage plan needs the
        # role (or System Manager)
        with patch("raven_ai_agent.skills.migration_fixer.executor.execute_stage",
                   return_value="plan") as ex:
            _skill().handle("migrate folio 752 stage so")
        assert ex.call_args.kwargs["execute"] is False

    def test_bang_prefix_executes(self, frappe_mock, lot_migrator):
        # TASKS-511 F2: the folio census behind every stage plan needs the
        # role (or System Manager)
        with patch("raven_ai_agent.skills.migration_fixer.executor.execute_stage",
                   return_value="done") as ex:
            _skill().handle("!migrate folio 752 stage so date-policy=historical")
        assert ex.call_args.kwargs["execute"] is True
        assert ex.call_args.kwargs["date_policy"] == "historical"

    def test_plan_creates_nothing(self, frappe_mock, executor_env):
        from raven_ai_agent.skills.migration_fixer.executor import execute_stage
        executor_env.return_value = _census()
        frappe_mock.new_doc = MagicMock()
        frappe_mock.db.get_value = MagicMock(return_value="ACME TRADING")
        frappe_mock.db.exists = MagicMock(return_value=True)
        body = execute_stage(752, "so", execute=False)
        frappe_mock.new_doc.assert_not_called()
        assert "Plan only" in body or "Solo plan" in body


class TestDM1Gate:
    def test_execute_without_date_policy_refuses(self, frappe_mock, executor_env, lot_migrator):
        from raven_ai_agent.skills.migration_fixer.executor import execute_stage
        executor_env.return_value = _census()
        frappe_mock.new_doc = MagicMock()
        body = execute_stage(752, "so", execute=True, date_policy=None)
        frappe_mock.new_doc.assert_not_called()
        assert "REFUSED" in body and "D-M1" in body and "RECHAZADO" in body


class TestHonestyLayer:
    def _run_create(self, frappe_mock, executor_env, row_exists_after):
        from raven_ai_agent.skills.migration_fixer.executor import execute_stage
        executor_env.return_value = _census()
        frappe_mock.db.get_value = MagicMock(return_value="ACME TRADING")
        frappe_mock.db.exists = MagicMock(
            side_effect=lambda dt, name=None: dt == "Item" or
            (dt == "Sales Order" and row_exists_after))
        doc = MagicMock()
        doc.name = "SO-TEST-DRAFT"
        frappe_mock.new_doc = MagicMock(return_value=doc)
        return execute_stage(752, "so", execute=True, date_policy="historical"), doc

    def test_phantom_create_reported_not_created(self, frappe_mock, executor_env, lot_migrator):
        body, doc = self._run_create(frappe_mock, executor_env, row_exists_after=False)
        doc.insert.assert_called_once()
        assert "NOT CREATED" in body and "NO SE CREÓ" in body
        assert '"verified": false' in body

    def test_real_create_verified_with_dod(self, frappe_mock, executor_env, lot_migrator):
        body, doc = self._run_create(frappe_mock, executor_env, row_exists_after=True)
        doc.insert.assert_called_once()
        doc.submit.assert_not_called()  # draft-only, always
        assert "VERIFIED" in body and "SO-TEST-DRAFT" in body
        assert '"verified": true' in body and '"date_policy": "historical"' in body

    def test_existing_so_is_noop_not_duplicate(self, frappe_mock, executor_env, lot_migrator):
        from raven_ai_agent.skills.migration_fixer.executor import execute_stage
        executor_env.return_value = _census(so_refs=["SO-00752-ACME TRADING"])
        frappe_mock.new_doc = MagicMock()
        frappe_mock.db.exists = MagicMock(return_value=True)
        body = execute_stage(752, "so", execute=True, date_policy="historical")
        frappe_mock.new_doc.assert_not_called()
        assert "already exists" in body and "noop_so_exists" in body

    def test_missing_json_refuses(self, frappe_mock):
        from raven_ai_agent.skills.migration_fixer.executor import execute_stage
        src = MagicMock()
        src.load_folio_json = MagicMock(return_value=None)
        with patch("raven_ai_agent.skills.migration_fixer.executor.get_sources",
                   return_value=src):
            body = execute_stage(999999, "so", execute=True, date_policy="historical")
        assert "REFUSED" in body and "RECHAZADO" in body


class TestBatchStage:
    """Gate-3 live finding (2026-07-06): Batch AMB's only mandatory field is
    work_order_ref — the L1 create must anchor it from the census, and refuse
    honestly when the folio has no Work Order yet."""

    def test_l1_create_sets_work_order_ref_from_census(self, frappe_mock, executor_env, lot_migrator):
        from raven_ai_agent.skills.migration_fixer.executor import execute_stage
        executor_env.return_value = _census(
            so_refs=["SO-00752-ACME TRADING"], wo_refs=["MFG-WO-03726"])
        frappe_mock.db.exists = MagicMock(return_value=True)
        doc = MagicMock()
        doc.name = "LOTE-TEST-L1"
        frappe_mock.new_doc = MagicMock(return_value=doc)
        body = execute_stage(752, "batch", execute=True)
        doc.insert.assert_called_once()
        assert doc.work_order_ref == "MFG-WO-03726"
        assert doc.sales_order_related == "SO-00752-ACME TRADING"
        assert "VERIFIED" in body and '"verified": true' in body

    def test_execute_without_the_lot_migrator_role_is_refused(self, frappe_mock, executor_env,
                                                               monkeypatch):
        # TASKS-453 item F.3 (decision 601): no role, no savepoint, no insert; one plain sentence
        from raven_ai_agent.skills.migration_fixer.executor import execute_stage
        monkeypatch.setattr(frappe_mock, "get_roles", MagicMock(return_value=["System Manager"]),
                            raising=False)
        monkeypatch.setattr(frappe_mock.db, "savepoint", MagicMock())
        executor_env.return_value = _census(wo_refs=["WO-TEST-1"])
        frappe_mock.new_doc = MagicMock()
        body = execute_stage(752, "batch", execute=True)
        frappe_mock.new_doc.assert_not_called()
        frappe_mock.db.savepoint.assert_not_called()
        assert 'only a user who holds the role "AMB Lot Migrator" may execute' in body

    def test_l1_refuses_without_any_business_anchor(self, frappe_mock, executor_env, lot_migrator):
        # W1 O-1 hybrid (supersedes the old refuse-without-WO gate): work_order_ref
        # is no longer mandatory for migrated lots, but a migrated batch still
        # needs SOME anchor — refuse only when neither a Work Order nor a Sales
        # Order is censused.
        from raven_ai_agent.skills.migration_fixer.executor import execute_stage
        executor_env.return_value = _census()  # no SO, no WO
        frappe_mock.db.exists = MagicMock(return_value=True)
        frappe_mock.new_doc = MagicMock()
        body = execute_stage(752, "batch", execute=True)
        frappe_mock.new_doc.assert_not_called()
        # TASKS-448 item C.6: a refusal ends the folio as one unit, rolled back to its savepoint
        assert "NOT MIGRATED" in body and "business anchor" in body
        assert "rollback_folio_batch_amb" in body


class TestCoaStage:
    """Gate-COA finding (2026-07-06): product_item is mandatory on COA AMB2 —
    map it from the COA extract's product_code (Item-verified), falling back
    to the lot batch's item; refuse when neither resolves."""

    def _pilot_with_coa(self):
        d = dict(PILOT_JSON)
        d["coa_data"] = {"0612185231": {"revisions": [
            {"product_code": "0612", "readings": [{"analysis_name": "PH"}]}]}}
        return d

    def _env(self, frappe_mock, data):
        src = MagicMock()
        src.load_folio_json = MagicMock(return_value=data)
        return patch("raven_ai_agent.skills.migration_fixer.executor.get_sources",
                     return_value=src)

    def _census_with_batch(self):
        cen = _census(so_refs=["SO-00752-ACME TRADING"], wo_refs=["MFG-WO-03726"])
        cen["lots"]["0612185231"]["batch_amb"] = {
            "status": "OK", "refs": ["LOTE-26-28-0001", "LOTE-26-28-0002",
                                     "LOTE-26-28-0003"], "note": ""}
        return cen

    def test_coa_create_maps_product_item_from_extract(self, frappe_mock, lot_migrator):
        from raven_ai_agent.skills.migration_fixer.executor import execute_stage
        with self._env(frappe_mock, self._pilot_with_coa()), \
             patch("raven_ai_agent.skills.migration_fixer.executor.census_folio",
                   return_value=self._census_with_batch()):
            # exists: Items exist; no COA linked yet; verify-after sees the row
            frappe_mock.db.exists = MagicMock(
                side_effect=lambda dt, name=None: dt in ("Item", "COA AMB2")
                and not isinstance(name, dict))
            doc = MagicMock()
            doc.name = "COA2-TEST"
            frappe_mock.new_doc = MagicMock(return_value=doc)
            body = execute_stage(752, "coa", execute=True)
        doc.insert.assert_called_once()
        assert doc.product_item == "0612"
        assert doc.batch_reference == "LOTE-26-28-0001"  # L1, never L3
        assert "VERIFIED" in body and '"verified": true' in body

    def test_coa_refuses_without_resolvable_product(self, frappe_mock, lot_migrator):
        from raven_ai_agent.skills.migration_fixer.executor import execute_stage
        with self._env(frappe_mock, self._pilot_with_coa()), \
             patch("raven_ai_agent.skills.migration_fixer.executor.census_folio",
                   return_value=self._census_with_batch()):
            frappe_mock.db.exists = MagicMock(return_value=False)  # no Items at all
            frappe_mock.db.get_value = MagicMock(return_value=None)
            frappe_mock.new_doc = MagicMock()
            body = execute_stage(752, "coa", execute=True)
        frappe_mock.new_doc.assert_not_called()
        assert "REFUSED" in body and "refuse_no_coa_product_item" in body


class TestEveryStageThatWritesNeedsTheRole:
    """TASKS-453, second read, finding 7 (decision 601: the agent refuses execute without "AMB Lot Migrator"):
    the SO, BOM, batch and COA stages each refuse an execute by a user without the role, before the census and
    before any write (no new document, no savepoint, no call to bom-agent); a plan stays open to everyone."""

    STAGES = {"so": ("sales_order", "sales order"), "bom": ("bom", "BOM"), "batch": ("batch_amb", "batch"),
              "coa": ("coa", "COA")}

    def _writers(self, frappe_mock, monkeypatch):
        router = MagicMock()
        monkeypatch.setattr("raven_ai_agent.skills.get_router", MagicMock(return_value=router))
        monkeypatch.setattr(frappe_mock, "new_doc", MagicMock())
        monkeypatch.setattr(frappe_mock.db, "savepoint", MagicMock())
        return router

    @pytest.mark.parametrize("roles", [["System Manager"], [], ["AMB Lot Migrator Assistant"]])
    @pytest.mark.parametrize("stage", ["so", "bom", "batch", "coa"])
    def test_execute_without_the_role_is_refused(self, frappe_mock, executor_env, monkeypatch, stage, roles):
        from raven_ai_agent.skills.migration_fixer.executor import execute_stage
        monkeypatch.setattr(frappe_mock, "get_roles", MagicMock(return_value=roles), raising=False)
        router = self._writers(frappe_mock, monkeypatch)
        executor_env.return_value = _census(wo_refs=["WO-TEST-1"])
        body = execute_stage(752, stage, execute=True, date_policy="historical")
        key, word = self.STAGES[stage]
        assert body.startswith("🚫 **FOLIO 752 NOT MIGRATED / FOLIO NO MIGRADO** — ")
        assert f'only a user who holds the role "AMB Lot Migrator" may execute the {word} stage' in body
        assert '"op": "refuse_no_lot_migrator_role"' in body and f'"target": "folio-752:{key}"' in body
        executor_env.assert_not_called()  # before the census
        frappe_mock.new_doc.assert_not_called()
        frappe_mock.db.savepoint.assert_not_called()
        router.route.assert_not_called()

    @pytest.mark.parametrize("stage", ["so", "bom", "batch", "coa"])
    def test_roles_that_cannot_be_read_refuse(self, frappe_mock, executor_env, monkeypatch, stage):
        from raven_ai_agent.skills.migration_fixer.executor import execute_stage
        monkeypatch.setattr(frappe_mock, "get_roles", MagicMock(side_effect=RuntimeError("no site")),
                            raising=False)
        router = self._writers(frappe_mock, monkeypatch)
        executor_env.return_value = _census(wo_refs=["WO-TEST-1"])
        body = execute_stage(752, stage, execute=True, date_policy="historical")
        assert '"op": "refuse_no_lot_migrator_role"' in body
        frappe_mock.new_doc.assert_not_called()
        router.route.assert_not_called()

    @pytest.mark.parametrize("stage", ["so", "bom", "batch", "coa"])
    def test_a_plan_is_open_without_the_role(self, frappe_mock, executor_env, monkeypatch, stage):
        from raven_ai_agent.skills.migration_fixer.executor import execute_stage
        monkeypatch.setattr(frappe_mock, "get_roles", MagicMock(return_value=["System Manager"]), raising=False)
        router = self._writers(frappe_mock, monkeypatch)
        monkeypatch.setattr(frappe_mock.db, "exists", MagicMock(return_value=False))
        monkeypatch.setattr(frappe_mock.db, "get_value", MagicMock(return_value=None))
        executor_env.return_value = _census(wo_refs=["WO-TEST-1"])
        body = execute_stage(752, stage, execute=False)
        assert "refuse_no_lot_migrator_role" not in body and "AMB Lot Migrator" not in body
        executor_env.assert_called_once()
        frappe_mock.new_doc.assert_not_called()
        router.route.assert_not_called()

    def test_the_bom_stage_routes_to_bom_agent_only_for_the_role(self, frappe_mock, executor_env, monkeypatch,
                                                                lot_migrator):
        from raven_ai_agent.skills.migration_fixer.executor import execute_stage
        router = self._writers(frappe_mock, monkeypatch)
        router.route.return_value = {"response": "bom-agent answer"}
        executor_env.return_value = _census()
        body = execute_stage(752, "bom", execute=True)
        router.route.assert_called_once()
        assert "bom-agent answer" in body and "refuse_no_lot_migrator_role" not in body


class TestUnautomatedStagesRefuse:
    @pytest.mark.parametrize("stage", ["dn", "si", "payment", "se"])
    def test_honest_refusal(self, frappe_mock, executor_env, stage):
        from raven_ai_agent.skills.migration_fixer.executor import execute_stage
        executor_env.return_value = _census()
        body = execute_stage(752, stage, execute=True)
        assert "not automated" in body and "refuse_unautomated_stage" in body


class TestCSources:
    def _src(self, trazab=None, env2=None):
        from raven_ai_agent.skills.migration_fixer.sources import FolioSources
        s = FolioSources(json_dir="/x", xlsx_path="/x.xlsx", dbf_dir="/x",
                         census_dir="/x")
        s._trazab_index = trazab if trazab is not None else {}
        s._env2_rows = env2 if env2 is not None else []
        return s

    def test_priority_a_trazab(self):
        s = self._src(trazab={"0612185231": {"1": ["1", "2", "3"]}})
        r = s.resolve_containers("0612185231", qty_kg=150)
        assert r["source"] == "extracted-trazab" and r["count"] == 3

    def test_priority_b_env2_proven_lote(self):
        s = self._src(env2=[{"LOTE": "0612185231", "FACTURA": "",
                             "C_INICIAL": "  1", "C_FINAL": "  6"}])
        r = s.resolve_containers("0612185231", factura="F2227", qty_kg=150)
        assert r["source"] == "extracted-env2" and r["count"] == 6

    def test_priority_c_regenerated_pack_standard(self):
        s = self._src()
        r = s.resolve_containers("0612185231", factura="F2227", qty_kg=150)
        assert r["source"] == "regenerated" and r["count"] == 6  # 150 / 25 kg

    def test_factura_alone_is_not_proven_for_containers(self):
        """env2 rows matched only on FACTURA must not mint container ranges —
        the LOTE key is what proves the packing rows belong to this lot."""
        s = self._src(env2=[{"LOTE": "9999999999", "FACTURA": "F2227",
                             "C_INICIAL": "  1", "C_FINAL": " 99"}])
        r = s.resolve_containers("0612185231", factura="F2227", qty_kg=150)
        assert r["source"] == "regenerated"

    def test_lote_variants_leading_zeros(self):
        from raven_ai_agent.skills.migration_fixer.sources import lote_variants
        assert "612185231" in lote_variants("0612185231")
        assert "0612185231" in lote_variants("612185231")


class TestBilingualAndHelp:
    def test_help_card(self, frappe_mock):
        r = _skill().handle("migrate help")
        body = r["response"]
        assert "census" in body.lower() and "censo" in body.lower()
        assert "Never" in body and "det_trazab" in body

    def test_ayuda_migracion(self, frappe_mock):
        r = _skill().handle("ayuda migración")
        assert r is not None and "migration-fixer v2" in r["response"]

    def test_every_own_v2_match_is_handled(self, frappe_mock):
        """Any phrase this skill claims at >=0.9 must be handled, never None."""
        with patch("raven_ai_agent.skills.migration_fixer.census.census_folio",
                   return_value=_census()), \
             patch("raven_ai_agent.skills.migration_fixer.census.census_section",
                   return_value={"year": 2024, "folios_censused": 0,
                                 "stage_matrix": {s: {"OK": 0, "PARTIAL": 0,
                                                      "MISSING": 0, "UNKNOWN": 0}
                                                  for s in __import__(
                                     "raven_ai_agent.skills.migration_fixer.census",
                                     fromlist=["STAGES"]).STAGES},
                                 "c_sources_lots": {}, "top_gap_patterns": [],
                                 "undated_folios": [], "details": []}), \
             patch("raven_ai_agent.skills.migration_fixer.executor.execute_stage",
                   return_value="x"), \
             patch("raven_ai_agent.skills.migration_fixer.sources.get_sources") as gs:
            gs.return_value.folios_for_year = MagicMock(return_value=[])
            gs.return_value.census_dir = "/x"
            s = _skill()
            for q in ["migrate scan folio 752", "migrate folio 752",
                      "migrate folio 752 stage so", "!migrate folio 752 stage batch",
                      "migrar folio 752", "migrate help", "migrate scan 2024"]:
                can, conf = s.can_handle(q)
                if can and conf >= 0.9:
                    assert s.handle(q) is not None, f"claimed but unhandled: {q!r}"


class TestBatchOriginW1:
    """W1 (Task #36, R-ID-1): the batch stage marks migrated lots
    origin=Migrated and keeps the legacy golden verbatim; O-1 hybrid lets a
    WO-less migrated lot anchor on its Sales Order. Companion to amb_w_spc PR-1
    (which enforces the verbatim golden + relaxes work_order_ref)."""

    def _run_batch_create(self, frappe_mock, executor_env, wo_refs=None, so_refs=None):
        from raven_ai_agent.skills.migration_fixer.executor import execute_stage
        executor_env.return_value = _census(
            so_refs=so_refs, wo_refs=wo_refs, batch_status="MISSING")
        frappe_mock.db.exists = MagicMock(return_value=True)   # item + row-after
        frappe_mock.db.get_value = MagicMock(return_value="ACME TRADING")
        doc = MagicMock()
        doc.name = "LOTE-TEST-0001"
        frappe_mock.new_doc = MagicMock(return_value=doc)
        body = execute_stage(752, "batch", execute=True, date_policy="current")
        return body, doc

    def test_origin_migrated_and_verbatim_golden_with_wo(self, frappe_mock, executor_env, lot_migrator):
        body, doc = self._run_batch_create(
            frappe_mock, executor_env, wo_refs=["MFG-WO-03726"])
        doc.insert.assert_called_once()
        assert doc.custom_batch_origin == "Migrated"
        assert doc.custom_golden_number == "0612185231"   # lote_real, verbatim
        assert doc.work_order_ref == "MFG-WO-03726"

    def test_wo_less_migrated_anchors_on_sales_order(self, frappe_mock, executor_env, lot_migrator):
        # O-1 hybrid: no WO but a Sales Order → create anchored on the SO, no refuse
        body, doc = self._run_batch_create(
            frappe_mock, executor_env, so_refs=["SO-00752-ACME TRADING"])
        doc.insert.assert_called_once()
        assert doc.custom_batch_origin == "Migrated"
        assert doc.sales_order_related == "SO-00752-ACME TRADING"
        assert "REFUSED" not in body

    def test_refuses_when_no_business_anchor(self, frappe_mock, executor_env, lot_migrator):
        body, doc = self._run_batch_create(frappe_mock, executor_env)  # no WO, no SO
        doc.insert.assert_not_called()
        # TASKS-448 item C.6: the folio's refusal reply ("NOT MIGRATED"), no longer a per-Lot "REFUSED"
        assert "NOT MIGRATED" in body and "anchor" in body.lower()
