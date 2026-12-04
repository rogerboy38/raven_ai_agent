"""TASKS-448 item C.6 (decision 585): the batch stage migrates a folio whole or not at all.

`_stage_batch_amb` (skills/migration_fixer/executor.py) takes a savepoint before the first Lot,
marks every Lot with the lot app's MIGRATED_LOT_FLAG, rolls back to the savepoint on any refusal,
and, when the database has already undone the whole transaction (a 1213/1020, raw or turned by the
lot app into a refusal of its own), answers without a rollback. DB-free: a fake `frappe` whose
database keeps savepoints and rows, and a fake lot app module; no site, no database.
"""

import hashlib
import re
import sys
import types
from unittest.mock import MagicMock, patch

import pytest

LOT_MODULE = "amb_w_spc.sfc_manufacturing.doctype.batch_amb.batch_amb"
FLAG = "test_migrated_lot_mark"  # the fake lot app's MIGRATED_LOT_FLAG: read from it, never spelled here
# TASKS-450 item D.4: derived from the folio's text, never the folio pasted in
SAVEPOINT = "migrate_folio_" + hashlib.sha256(b"101").hexdigest()[:16]
#: an unquoted MariaDB identifier, as Frappe sends a savepoint name (`savepoint {name}`)
IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")


class ValidationError(Exception):
    pass


class QueryDeadlockError(Exception):
    pass


class OperationalError(Exception):
    pass


class FakeDB:
    """Rows and savepoints. A 1213/1020 (`undo_all`) drops both, as InnoDB does."""

    def __init__(self, rollback_fails=False):
        self.savepoints, self.sent, self.rows, self.since_savepoint = (
            set(),
            [],
            set(),
            set(),
        )
        self.rollback_fails = rollback_fails

    def savepoint(self, name):
        self.savepoints.add(name)
        self.sent.append(("savepoint", name))

    def release_savepoint(self, name):
        self.sent.append(("release", name))
        if name not in self.savepoints:
            raise OperationalError(1305, f"SAVEPOINT {name} does not exist")

    def rollback(self, save_point=None):
        self.sent.append(("rollback", save_point))
        if self.rollback_fails:
            raise OperationalError(2013, "Lost connection")
        if save_point not in self.savepoints:
            raise OperationalError(1305, f"SAVEPOINT {save_point} does not exist")
        self.rows -= self.since_savepoint
        self.since_savepoint = set()

    def undo_all(self):
        self.savepoints.clear()
        self.rows -= self.since_savepoint
        self.since_savepoint = set()

    def exists(self, doctype, name=None):
        return doctype == "Item" or name in self.rows

    def get_value(self, *args, **kwargs):
        return None


class World:
    """One command: `script` says how the n-th insert ends, `prov` how a Lot's provenance save ends."""

    def __init__(self, script=None, prov=None, rollback_fails=False):
        self.db = FakeDB(rollback_fails)
        self.script, self.prov = script or {}, prov or {}
        self.inserts, self.flags_seen = 0, []
        self.frappe = self._frappe()

    def _frappe(self):
        fr = types.ModuleType("frappe")
        fr.ValidationError, fr.QueryDeadlockError = ValidationError, QueryDeadlockError
        fr.db = self.db
        fr.local = types.SimpleNamespace(message_log=["said before the command"])
        fr.session = types.SimpleNamespace(user="tester")
        fr.new_doc = lambda doctype: FakeLot(self)
        fr.get_doc = lambda doctype, name: types.SimpleNamespace(
            name=name, save=lambda: self._prov_save(name)
        )
        return fr

    def _prov_save(self, name):
        if self.prov.get(name) == "1020":
            # snapshot isolation: the database undid it, raw
            self.db.undo_all()
            raise OperationalError(1020, "Record has changed since last read")
        if self.prov.get(name) == "deadlock-converted":
            self.db.undo_all()
            # as frappe.throw does: the message goes to the log, then the refusal is raised
            self.frappe.local.message_log.append("left by the converted refusal")
            raise ValidationError("converted by the lot app")

    def lot_app(self):
        mod = types.ModuleType(LOT_MODULE)
        mod.MIGRATED_LOT_FLAG = FLAG
        mod.add_migration_provenance_row = MagicMock()
        return mod


class FakeLot:
    def __init__(self, world):
        self.world, self.flags, self.name = world, {}, None

    def insert(self):
        w = self.world
        w.inserts += 1
        how = w.script.get(w.inserts)
        if how == "validation":
            w.frappe.local.message_log.append("left by the refused insert")
            raise ValidationError("refused by a rule")
        if how == "deadlock-converted":  # the lot app's golden fence after a 1213
            w.db.undo_all()
            sentence = (
                "Another lot record was being created at the same moment; press again."
            )
            w.frappe.local.message_log.append(sentence)  # as frappe.throw does
            raise ValidationError(sentence)
        if how == "1020":  # snapshot isolation: the database undid it, raw
            w.db.undo_all()
            raise OperationalError(1020, "Record has changed since last read")
        if how == "deadlock":
            w.db.undo_all()
            raise QueryDeadlockError(1213, "Deadlock found when trying to get lock")
        self.name = f"LOT-TEST-{w.inserts}"
        w.db.rows.add(self.name)
        w.db.since_savepoint.add(self.name)
        w.flags_seen.append(dict(self.flags))


def _lot(status="MISSING", refs=()):
    return {
        "variants": [],
        "batch_amb": {"status": status, "note": "", "refs": list(refs)},
        "native_batch": {"status": "MISSING", "refs": [], "note": ""},
        "c_source": {"source": "regenerated", "count": 1},
    }


TWO = [("TEST-LOT-A", _lot()), ("TEST-LOT-B", _lot())]


@pytest.fixture()
def run():
    """Runs `execute_stage(101, "batch")` against a fresh World; returns (reply, world). A `folio`
    that is not an int goes straight to `_stage_batch_amb` (`execute_stage` takes `int(folio)`)."""
    from raven_ai_agent.skills.migration_fixer import executor

    def _run(lots, execute=True, folio=101, **world_kwargs):
        world = World(**world_kwargs)
        census = {
            "lots": dict(lots),
            "stages": {
                "work_order": {"refs": ["WO-TEST-1"]},
                "sales_order": {"refs": []},
            },
        }
        data = {
            "invoice_header": {},
            "invoice_lines": [{"lote_real": "TEST-LOT-A", "cantidad": 1}],
        }
        src = MagicMock()
        src.load_folio_json = MagicMock(return_value=data)
        modules = {"frappe": world.frappe, LOT_MODULE: world.lot_app()}
        for parent in (
            "amb_w_spc",
            "amb_w_spc.sfc_manufacturing",
            "amb_w_spc.sfc_manufacturing.doctype",
        ):
            modules[parent] = types.ModuleType(parent)
            modules[parent].__path__ = []
        modules["amb_w_spc.sfc_manufacturing.doctype.batch_amb"] = pkg = (
            types.ModuleType("batch_amb_pkg")
        )
        pkg.__path__, pkg.batch_amb = [], modules[LOT_MODULE]
        with (
            patch.dict(sys.modules, modules),
            patch.object(executor, "get_sources", return_value=src),
            patch.object(executor, "census_folio", return_value=census),
        ):
            if isinstance(folio, int):
                reply = executor.execute_stage(folio, "batch", execute=execute)
            else:
                reply = executor._stage_batch_amb(
                    world.frappe, folio, data, census, execute
                )
        return reply, world

    return _run


def _sent(world):
    return [what for what, _name in world.db.sent]


class TestFolioWholeOrNotAtAll:
    def test_converted_deadlock_answers_without_a_raw_1305(self, run):
        # second read of TASKS-446, finding 2: the lot app turned a 1213 into a ValidationError; the
        # savepoint is gone with the transaction, so the rollback to it meets 1305
        reply, world = run(TWO, script={2: "deadlock-converted"})
        assert "NOT MIGRATED" in reply
        assert "nothing was kept" in reply
        assert "that message was undone too" in reply  # finding 3
        assert "`TEST-LOT-A`, `TEST-LOT-B`" in reply
        assert '"op": "database_refused_folio_batch_amb"' in reply
        assert world.db.rows == set()
        assert world.frappe.local.message_log == ["said before the command"]

    def test_happy_path_every_lot_flagged_and_savepoint_released(self, run):
        reply, world = run(TWO)
        assert reply.count("VERIFIED") == 2
        assert world.flags_seen == [{FLAG: True}, {FLAG: True}]
        assert world.db.sent == [("savepoint", SAVEPOINT), ("release", SAVEPOINT)]
        assert world.db.rows == {"LOT-TEST-1", "LOT-TEST-2"}

    def test_refusal_at_lot_2_rolls_back_lot_1(self, run):
        reply, world = run(TWO, script={2: "validation"})
        assert ("rollback", SAVEPOINT) in world.db.sent
        assert "release" not in _sent(world)
        assert world.db.rows == set()
        assert "refused by a rule" in reply
        assert "`TEST-LOT-A`, `TEST-LOT-B`" in reply
        assert '"rolled_back": [\n  "LOT-TEST-1"\n ]' in reply
        assert "that message was undone too" not in reply
        assert "VERIFIED" not in reply
        assert world.frappe.local.message_log == [
            "said before the command"
        ]  # the refusal's messages taken out

    def test_raw_deadlock_sends_no_rollback(self, run):
        reply, world = run(TWO, script={2: "deadlock"})
        assert "rollback" not in _sent(world)
        assert "release" not in _sent(world)
        assert "nothing was kept" in reply
        assert "that message was undone too" in reply
        assert world.db.rows == set()

    def test_not_migrated_leaves_out_lots_already_there(self, run):
        # finding 4: a later Lot whose hierarchy is complete (OK) or whose L1 exists (refs) is not listed
        lots = [
            ("TEST-LOT-A", _lot()),
            ("TEST-LOT-B", _lot()),
            ("TEST-LOT-C", _lot("OK", ["LOT-TEST-X"])),
            ("TEST-LOT-D", _lot("PARTIAL", ["LOT-TEST-Y"])),
            ("TEST-LOT-E", _lot()),
        ]
        reply, _world = run(lots, script={2: "validation"})
        assert "no migrados: `TEST-LOT-A`, `TEST-LOT-B`, `TEST-LOT-E`." in reply

    def test_any_other_rollback_failure_is_raised(self, run):
        with pytest.raises(OperationalError) as raised:
            run(TWO, script={2: "validation"}, rollback_fails=True)
        assert raised.value.args[0] == 2013

    def test_provenance_save_refused_after_the_undo_is_not_swallowed(self, run):
        reply, world = run(TWO, prov={"LOT-TEST-1": "deadlock-converted"})
        assert "nothing was kept" in reply
        assert "provenance row skipped" not in reply
        assert "release" not in _sent(world)
        assert world.inserts == 1  # the folio stops at the first Lot
        assert "`TEST-LOT-A`, `TEST-LOT-B`" in reply

    @pytest.mark.parametrize(
        "where",
        [
            {"script": {2: "deadlock-converted"}},
            {"prov": {"LOT-TEST-1": "deadlock-converted"}},
        ],
        ids=["at an insert", "at the provenance save"],
    )
    def test_a_refusal_the_database_undid_leaves_no_message_of_its_own(
        self, run, where
    ):
        # second read of TASKS-448, finding 6: `_folio_refused_by_the_database` puts
        # the message log back as it was before the command; the refusal's own message
        # (frappe.throw's) would otherwise go out beside the reply
        reply, world = run(TWO, **where)
        assert '"op": "database_refused_folio_batch_amb"' in reply
        assert world.frappe.local.message_log == ["said before the command"]

    @pytest.mark.parametrize(
        "where",
        [
            {"script": {2: "deadlock"}},
            {"script": {2: "deadlock-converted"}},
            {"script": {2: "1020"}},
            {"prov": {"LOT-TEST-1": "deadlock-converted"}},
            {"prov": {"LOT-TEST-1": "1020"}},
        ],
        ids=[
            "raw deadlock at an insert",
            "converted deadlock at an insert",
            "1020 at an insert (1305 at the rollback)",
            "converted deadlock at the provenance save",
            "1020 at the provenance save",
        ],
    )
    def test_the_database_refused_reply_names_no_error_class(self, run, where):
        # TASKS-450 item D.4 (site run of TASKS-448, fact 4): the reply named `OperationalError`;
        # it is one plain sentence that says nothing was kept and that a chat command was undone too
        reply, world = run(TWO, **where)
        assert '"op": "database_refused_folio_batch_amb"' in reply
        assert world.db.rows == set()
        assert re.search(r"[A-Za-z]*(Error|Exception)\b", reply) is None
        reason = reply.split("was refused: ", 1)[1].split(
            ". Everything this command created", 1
        )[0]
        assert reason == (
            "the database undid the whole command, so nothing was kept; if the command "
            "came as a chat message, that message was undone too, so send the command again"
        )

    def test_plan_only_sends_nothing_to_the_database(self, run):
        reply, world = run(TWO, execute=False)
        assert world.db.sent == []
        assert world.inserts == 0
        assert "Plan only" in reply


ODD_FOLIOS = [
    "101",
    "TEST 12",
    "TEST-12-A",
    'it\'s "quoted"; savepoint x',
    "`back`ticks",
    "9999" * 40,
    "fólio ñ",
    "",
]


class TestSavepointNameForAnyFolioText:
    """TASKS-450 item D.4: the savepoint name is derived from the folio's text, so any folio works."""

    @pytest.mark.parametrize("folio", ODD_FOLIOS)
    def test_the_whole_folio_goes_in_under_a_safe_savepoint(self, run, folio):
        reply, world = run(TWO, folio=folio)
        assert reply.count("VERIFIED") == 2
        (what, name), release = world.db.sent
        assert what == "savepoint" and release == ("release", name)
        assert IDENTIFIER.fullmatch(name), name
        assert (
            name
            == "migrate_folio_"
            + (hashlib.sha256(folio.encode("utf-8")).hexdigest()[:16])
        )

    @pytest.mark.parametrize("folio", ODD_FOLIOS)
    def test_a_refusal_rolls_back_to_the_derived_savepoint(self, run, folio):
        reply, world = run(TWO, folio=folio, script={2: "validation"})
        (what, name) = world.db.sent[0]
        assert what == "savepoint" and IDENTIFIER.fullmatch(name)
        assert ("rollback", name) in world.db.sent
        assert world.db.rows == set()
        assert "NOT MIGRATED" in reply

    def test_different_folios_get_different_names_and_101_its_own(self, run):
        names = set()
        for folio in ODD_FOLIOS:
            _reply, world = run(TWO, folio=folio)
            names.add(world.db.sent[0][1])
        assert len(names) == len(ODD_FOLIOS)
        _reply, world = run(TWO)  # an int folio, through execute_stage
        assert world.db.sent[0] == ("savepoint", SAVEPOINT)
