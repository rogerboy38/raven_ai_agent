"""BOM Agent v2 tests — one class per design principle (docs/BOM_AGENT_V2_DESIGN.md)."""
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture()
def frappe_mock():
    import frappe
    if not hasattr(frappe, "logger"):
        frappe.logger = MagicMock(return_value=MagicMock())
    if not hasattr(frappe, "conf"):
        frappe.conf = MagicMock()
    frappe.get_all = MagicMock(return_value=[])
    frappe.get_list = MagicMock(return_value=[])  # TASKS-511 F6: the readers use get_list
    # order-independence: default = amb_w_tds absent; tests that exercise the
    # amb path override get_attr explicitly (mock module is shared across files)
    frappe.get_attr = MagicMock(side_effect=ImportError("amb_w_tds not installed"))
    # TASKS-501 A2: the skill asks the author's rights; this author holds them
    frappe.has_permission = MagicMock(return_value=True)
    frappe.local = MagicMock(message_log=[], site="site.invalid")
    # the repair tests below replace these; start each test from neutral ones
    frappe.get_doc = MagicMock(name="get_doc")
    frappe.db.get_value = MagicMock(return_value=None)
    frappe.db.exists = MagicMock(return_value=False)
    frappe.utils = MagicMock()
    return frappe


def _skill():
    from raven_ai_agent.skills.bom_agent.skill import BOMAgentSkill
    return BOMAgentSkill()


class TestP1Honesty:
    """TASKS-511 F5 (ruled): the pipeline's real run is not done by chat, so
    no created/not-created report can come from it; the `!` is refused before
    the pipeline is called, phantom or real."""

    @pytest.mark.parametrize("exists", [False, True])
    def test_a_real_run_is_refused_before_the_pipeline(self, frappe_mock, exists):
        from raven_ai_agent.skills.bom_agent.skill import PIPELINE_NOT_BY_CHAT
        api = MagicMock(return_value={"message": "✅ Created",
                                      "bom_creator_name": "BC-PHANTOM"})
        frappe_mock.get_attr = MagicMock(return_value=api)
        frappe_mock.db.exists = MagicMock(return_value=exists)
        r = _skill().handle("!create bom from tds 0307 spray dried")
        api.assert_not_called()
        assert r["response"] == "🚫 " + PIPELINE_NOT_BY_CHAT
        assert "VERIFIED" not in r["response"] and "BC-PHANTOM" not in r["response"]


class TestP2FamilyCoverage:
    def test_juice_resolves_to_0705_not_0227(self, frappe_mock):
        from raven_ai_agent.skills.bom_agent import family
        assert family.resolve("aloe juice concentrate").code == "0705"
        assert family.resolve("jugo concentrado").code == "0705"

    def test_no_template_family_refuses_before_pipeline(self, frappe_mock):
        api = MagicMock()
        frappe_mock.get_attr = MagicMock(return_value=api)
        r = _skill().handle("create bom from tds 0705 TDS pH 3.5-4.0")
        api.assert_not_called()
        assert "No BOM template for family 0705" in r["response"]
        assert "#78" in r["response"] and "no se creó" in r["response"].lower()


class TestP4DryRunGating:
    def test_bom_plan_is_always_dry_run(self, frappe_mock):
        api = MagicMock(return_value={"message": "plan"})
        frappe_mock.get_attr = MagicMock(return_value=api)
        # TASKS-511 F5: the dry run names the TDS (one naming none is not run)
        r = _skill().handle("bom plan create 0307 spray dried powder from tds TDS-0307")
        assert api.call_args.kwargs["dry_run"] is True
        assert "Dry run" in r["response"]


class TestP5WoRepair:
    """TASKS-501 A2: the Work Order is loaded after the write check and
    changed through ``save()`` (a Version row), never ``db.set_value``."""

    def _wo(self, frappe_mock, docstatus=0, status="Draft", bom_no="BOM-GONE",
            bom_readable=False, candidate=None):
        wo = MagicMock(docstatus=docstatus, status=status, bom_no=bom_no,
                       production_item="0227-PWD", qty=25)
        frappe_mock.get_doc = MagicMock(return_value=wo)

        def has_permission(doctype=None, ptype="read", doc=None, user=None, **kw):
            if doctype == "BOM" and doc == bom_no:
                return bom_readable
            return True

        frappe_mock.has_permission = MagicMock(side_effect=has_permission)
        if candidate is not None:
            frappe_mock.db.get_value = MagicMock(side_effect=[candidate])
        else:
            frappe_mock.db.get_value = MagicMock(side_effect=[None, None, None])
        return wo

    def test_submitted_wo_refused(self, frappe_mock):
        self._wo(frappe_mock, docstatus=1, status="In Process")
        r = _skill().handle("!bom repair wo MFG-WO-02625")
        assert "REFUSED" in r["response"] and "RECHAZADO" in r["response"]

    def test_plan_mode_reports_without_writing(self, frappe_mock):
        wo = self._wo(frappe_mock, candidate="BOM-0227-009")
        frappe_mock.db.set_value = MagicMock()
        r = _skill().handle("bom repair wo MFG-WO-02625")
        frappe_mock.db.set_value.assert_not_called()
        wo.save.assert_not_called()
        assert "Plan only" in r["response"] and "BOM-0227-009" in r["response"]

    def test_execute_repoints_draft_wo_with_dod(self, frappe_mock):
        wo = self._wo(frappe_mock, candidate="BOM-0227-009")
        frappe_mock.db.set_value = MagicMock()
        frappe_mock.db.commit = MagicMock()
        r = _skill().handle("!bom repair wo MFG-WO-02625")
        frappe_mock.db.set_value.assert_not_called()
        wo.save.assert_called_once_with()
        assert wo.bom_no == "BOM-0227-009"
        assert "EXECUTED" in r["response"] and '"verified": true' in r["response"]

    def test_missing_wo_answers_like_a_refused_one(self, frappe_mock):
        frappe_mock.has_permission = MagicMock(side_effect=frappe_mock.DoesNotExistError("x"))
        frappe_mock.get_doc = MagicMock()
        r = _skill().handle("bom repair wo MFG-WO-99999")
        assert "permission to change this Work Order" in r["response"]
        frappe_mock.get_doc.assert_not_called()


class TestP7GoldenFefo:
    def test_fefo_orders_by_year_folio_not_date(self, frappe_mock):
        from raven_ai_agent.skills.bom_agent import golden
        codes = ["0227003261", "0227001251", "0227002251", "NOGOLDEN"]
        ranked = sorted(codes, key=golden.fefo_key)
        assert ranked == ["0227001251", "0227002251", "0227003261", "NOGOLDEN"]

    def test_year_fuse_gates_parse_and_fefo(self, frappe_mock):
        # TR-1 regression lock: the year tooth must GATE parse(), not merely
        # exist — removing the fuse call must turn this red. Probes cover
        # below-floor, the measured FoxPro false-match class (yy 41), an
        # absurd year, and one past the clock-derived ceiling, so neither a
        # gate removal nor a widened window ships quietly.
        from datetime import datetime
        from raven_ai_agent.skills.bom_agent import golden
        past_ceiling = (datetime.now().year + 2) % 100
        bad = [
            "0227001191",                    # yy 19 — below GOLDEN_YY_FLOOR
            "227036241",                     # yy 41 — measured false-match, was FEFO-first
            "0227001991",                    # yy 99 — absurd
            f"0227001{past_ceiling:02d}1",   # one past the derived ceiling
        ]
        for code in bad:
            assert golden.parse(code) is None, code
            assert golden.fefo_key(code) == (99, 999), code
        ok = golden.parse("0227001251")      # in-window control (yy 25)
        assert ok is not None and ok["year"] == 25
        assert golden.fefo_key("0227001251") == (25, 1)

    def test_bom_lots_ranks_and_labels(self, frappe_mock):
        rows = [MagicMock(name_=None) for _ in range(2)]
        r1 = MagicMock(batch_qty=10, item="0227"); r1.name = "0227002251"
        r2 = MagicMock(batch_qty=5, item="0227"); r2.name = "0227001251"
        frappe_mock.get_list = MagicMock(return_value=[r1, r2])
        r = _skill().handle("bom lots 0227")
        body = r["response"]
        assert body.index("0227001251") < body.index("0227002251")
        assert "Golden-Number" in body and "manufacturing_date" in body


class TestP9BilingualAndHelp:
    def test_spanish_triggers_match(self, frappe_mock):
        s = _skill()
        assert s.can_handle("salud bom")[0]
        assert s.can_handle("reparar wo MFG-WO-1")[0]
        assert s.can_handle("crear bom desde tds 0307")[0]
        assert s.can_handle("lotes bom 0227")[0]

    def test_help_card_lists_families_and_gates(self, frappe_mock):
        r = _skill().handle("bom help")
        body = r["response"]
        assert "0705🚫#78" in body and "0227✅" in body
        assert "Never" in body and "#77" in body


class TestEsHandleCoverage:
    """Regression 09:10: 'salud bom' matched at 0.9 but handle() had no ES
    branch -> fell through to the LLM. Matching AND handling must agree."""

    def test_salud_bom_returns_health_report(self, frappe_mock):
        frappe_mock.db.count = MagicMock(side_effect=[10, 8, 6, 1, 0, 2])
        frappe_mock.db.sql = MagicMock(return_value=[])
        frappe_mock.db.exists = MagicMock(return_value=True)
        r = _skill().handle("salud bom")
        assert r is not None and "BOM Health" in r["response"]

    def test_every_own_match_is_handled(self, frappe_mock):
        """Structural guarantee: any phrase THIS skill claims (>=0.9) must be
        handled by THIS skill — never return None into the fallthrough."""
        frappe_mock.db.count = MagicMock(return_value=0)
        frappe_mock.db.sql = MagicMock(return_value=[])
        frappe_mock.db.exists = MagicMock(return_value=False)
        frappe_mock.db.get_value = MagicMock(return_value=None)
        s = _skill()
        phrases = ["bom health", "salud bom", "bom issues", "bom lots 0227",
                   "lotes bom 0227", "bom help", "ayuda bom", "serial health",
                   "bom repair wo MFG-WO-1", "reparar wo MFG-WO-1",
                   "validate bom BOM-1", "validar bom BOM-1",
                   "bom status 0602", "bom inspect BOM-1",
                   "simulate blend FMIX-1", "simular mezcla FMIX-1"]
        for q in phrases:
            can, conf = s.can_handle(q)
            if can and conf >= 0.9:
                assert s.handle(q) is not None, f"claimed but unhandled: {q!r}"


class TestRepairDraftQuickWin:
    def test_draft_bom_surfaces_b1_path(self, frappe_mock):
        """#70 B1: MFG-WO-02625 -> draft BOM-0433-001 should be offered."""
        wo = MagicMock(docstatus=0, status="Draft", bom_no="BOM-0433-002",
                       production_item="0433", qty=25)
        frappe_mock.get_doc = MagicMock(return_value=wo)  # TASKS-501 A2
        frappe_mock.has_permission = MagicMock(
            side_effect=lambda doctype=None, ptype="read", doc=None, **k: doc != "BOM-0433-002")
        # get_value calls: submitted candidates (2x None) -> draft
        frappe_mock.db.get_value = MagicMock(side_effect=[None, None, "BOM-0433-001"])
        r = _skill().handle("bom repair wo MFG-WO-02625")
        assert "BOM-0433-001" in r["response"] and "quick-win" in r["response"]


class TestFefoGoldenSource:
    """rvnv2r1 evidence-pack regression: goldens live in Batch AMB.custom_
    golden_number, not tabBatch.name — ranking must use them when present."""

    def test_ranks_by_batch_amb_golden_not_name(self, frappe_mock):
        b1 = MagicMock(batch_qty=10, item="0334"); b1.name = "LOTE-B"   # golden y26 f009
        b2 = MagicMock(batch_qty=5, item="0334");  b2.name = "LOTE-A"   # golden y26 f002
        def get_all(dt, filters=None, fields=None, limit=None):
            if dt == "Batch":
                return [b1, b2]
            if dt == "Batch AMB" and "name" in (filters or {}):
                return [{"name": "LOTE-B", "custom_golden_number": "0334009263"},
                        {"name": "LOTE-A", "custom_golden_number": "0334002263"}]
            return []
        frappe_mock.get_list = MagicMock(side_effect=get_all)
        frappe_mock.db.exists = MagicMock(return_value=True)
        r = _skill().handle("bom lots 0334")
        body = r["response"]
        # LOTE-A (folio 002) must rank before LOTE-B (folio 009)
        assert body.index("LOTE-A") < body.index("LOTE-B")
        assert "Batch AMB" in body and "0334002263" in body

    def test_falls_back_to_name_then_no_golden(self, frappe_mock):
        b1 = MagicMock(batch_qty=1, item="0227"); b1.name = "0227001251"  # parseable name
        b2 = MagicMock(batch_qty=1, item="0227"); b2.name = "LOTE-XYZ"    # nothing
        def get_all(dt, filters=None, fields=None, limit=None):
            return [b1, b2] if dt == "Batch" else []
        frappe_mock.get_list = MagicMock(side_effect=get_all)
        frappe_mock.db.exists = MagicMock(return_value=True)
        r = _skill().handle("bom lots 0227")
        body = r["response"]
        assert body.index("0227001251") < body.index("LOTE-XYZ")
        assert "from batch name" in body and "no-golden" in body

    def test_batch_amb_absent_fails_open(self, frappe_mock):
        b1 = MagicMock(batch_qty=1, item="0227"); b1.name = "LOTE-1"
        frappe_mock.get_list = MagicMock(return_value=[b1])
        frappe_mock.db.exists = MagicMock(return_value=False)
        r = _skill().handle("bom lots 0227")
        assert r["handled"] and "no-golden" in r["response"]


class TestFefoBatchAmbPrimary:
    """Second executor finding: tabBatch<->Batch AMB row link is EMPTY on prod
    (two-hop join = 0). Batch AMB via golden product-prefix is PRIMARY."""

    def test_batch_amb_rows_listed_directly(self, frappe_mock):
        def get_all(dt, filters=None, fields=None, limit=None):
            if dt == "Batch AMB" and "custom_golden_number" in (filters or {}):
                return [{"name": "LOTE-26-16-0001", "custom_golden_number": "0334009263",
                         "lote_amb_reference": "rc737cemaj"},
                        {"name": "LOTE-26-14-0001", "custom_golden_number": "0334002263",
                         "lote_amb_reference": ""}]
            return []
        frappe_mock.get_list = MagicMock(side_effect=get_all)
        frappe_mock.db.exists = MagicMock(return_value=True)
        r = _skill().handle("bom lots 0334")
        body = r["response"]
        assert "Batch AMB production lots" in body and "authoritative" in body
        # folio 002 before folio 009
        assert body.index("LOTE-26-14-0001") < body.index("LOTE-26-16-0001")
        assert "rc737cemaj" in body

    def test_no_amb_rows_falls_back_to_tabbatch(self, frappe_mock):
        b1 = MagicMock(batch_qty=1, item="0227"); b1.name = "0227001251"
        def get_all(dt, filters=None, fields=None, limit=None):
            if dt == "Batch AMB":
                return []
            if dt == "Batch":
                return [b1]
            return []
        frappe_mock.get_list = MagicMock(side_effect=get_all)
        frappe_mock.db.exists = MagicMock(return_value=True)
        r = _skill().handle("bom lots 0227")
        assert "0227001251" in r["response"] and "from batch name" in r["response"]


class TestServerScriptHazardDetector:
    """2026-07-05 incident: DB-resident 'Raven Channel Permission Patch' with
    illegal import broke every Batch insert once server_script_enabled=1."""

    def _health(self, frappe_mock, scripts, enabled=True):
        frappe_mock.db.count = MagicMock(return_value=0)
        frappe_mock.db.sql = MagicMock(return_value=[])
        frappe_mock.db.exists = MagicMock(return_value=True)
        def get_all(dt, filters=None, fields=None, **kw):
            if dt == "Server Script":
                return scripts
            return []
        frappe_mock.get_list = MagicMock(side_effect=get_all)
        frappe_mock.conf = MagicMock()
        frappe_mock.conf.get = MagicMock(return_value=enabled)
        return _skill().handle("bom health")["response"]

    def test_illegal_import_flagged_active(self, frappe_mock):
        body = self._health(frappe_mock, [
            {"name": "Raven Channel Permission Patch", "script_type": "DocType Event",
             "reference_doctype": "Batch",
             "script": "import frappe\nfrappe.msgprint('x')"}], enabled=True)
        assert "ILLEGAL imports" in body
        assert "Raven Channel Permission Patch" in body
        assert "breaking NOW" in body

    def test_latent_when_flag_off(self, frappe_mock):
        body = self._health(frappe_mock, [
            {"name": "Bad One", "script_type": "API", "reference_doctype": None,
             "script": "from x import y"}], enabled=False)
        assert "latent" in body

    def test_clean_scripts_pass(self, frappe_mock):
        body = self._health(frappe_mock, [
            {"name": "Good", "script_type": "DocType Event", "reference_doctype": "Batch",
             "script": "doc = frappe.get_doc(doctype, name)\n# importantly not an import"}])
        assert "✅ No illegal-import Server Scripts" in body
