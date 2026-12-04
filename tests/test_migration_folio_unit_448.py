"""TASKS-448 item C.6 (decision 585): the batch stage migrates a folio whole or not at all.

`_stage_batch_amb` (skills/migration_fixer/executor.py) takes a savepoint before the first Lot,
marks every Lot with the lot app's MIGRATED_LOT_FLAG, rolls back to the savepoint on any refusal,
and, when the database has already undone the whole transaction (a 1213/1020, raw or turned by the
lot app into a refusal of its own), answers without a rollback. DB-free: a fake `frappe` whose
database keeps savepoints and rows, and a fake lot app module; no site, no database.
"""

import contextlib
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


#: TASKS-453 item F.3 (decision 601): the role the batch stage asks of whoever executes it
LOT_MIGRATOR = "AMB Lot Migrator"


#: TASKS-453 item F.4: a lot record of ANOTHER folio; no reply may show it
OTHER = "LOT-OTHER-7"


class ProvenanceRowError(Exception):
    pass


class ValidationError(Exception):
    pass


class QueryDeadlockError(Exception):
    pass


class OperationalError(Exception):
    pass


class FakeDB:
    """Rows and savepoints. A 1213/1020 (`undo_all`) drops both, as InnoDB does."""

    def __init__(self, rollback_fails=False, lookup_fails=None, release_fails=None):
        self.savepoints, self.sent, self.rows, self.since_savepoint = (
            set(),
            [],
            set(),
            set(),
        )
        self.rollback_fails = rollback_fails
        # TASKS-453 item F.2: {n: how} — the n-th Item lookup (one per Lot inserted) raises
        self.lookup_fails, self.lookups = lookup_fails or {}, 0
        self.release_fails = release_fails

    def savepoint(self, name):
        self.savepoints.add(name)
        self.sent.append(("savepoint", name))

    def release_savepoint(self, name):
        self.sent.append(("release", name))
        if self.release_fails:
            raise RuntimeError("the release went wrong")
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
        if doctype == "Item":
            self.lookups += 1
            how = self.lookup_fails.get(self.lookups)
            if how == "deadlock":
                self.undo_all()
                raise QueryDeadlockError(1213, "Deadlock found when trying to get lock")
            if how:
                raise RuntimeError("the lookup went wrong")
            return True
        return name in self.rows

    def get_value(self, *args, **kwargs):
        return None


class World:
    """One command: `script` says how the n-th insert ends, `prov` how a Lot's provenance save ends."""

    def __init__(
        self, script=None, prov=None, rollback_fails=False, roles=None, **db_kwargs
    ):
        self.db = FakeDB(rollback_fails, **db_kwargs)
        # TASKS-453 item F.3: the session user's roles, as `frappe.get_roles()` gives them
        self.roles = [LOT_MIGRATOR, "System Manager"] if roles is None else roles
        self.script, self.prov = script or {}, prov or {}
        self.inserts, self.flags_seen = 0, []
        self.frappe = self._frappe()

    def _frappe(self):
        fr = types.ModuleType("frappe")
        fr.ValidationError, fr.QueryDeadlockError = ValidationError, QueryDeadlockError
        fr.db = self.db
        fr.local = types.SimpleNamespace(message_log=["said before the command"])
        fr.session = types.SimpleNamespace(user="tester")
        fr.get_roles = self._get_roles
        fr.new_doc = lambda doctype: FakeLot(self)
        fr.get_doc = lambda doctype, name: types.SimpleNamespace(
            name=name, save=lambda: self._prov_save(name)
        )
        return fr

    def _get_roles(self, user=None):
        if isinstance(self.roles, Exception):
            raise self.roles
        return list(self.roles)

    def _prov_save(self, name):
        if self.prov.get(name) == "skipped":
            # TASKS-453 item F.4: the provenance row fails, the Lot stays
            raise ProvenanceRowError(f"ProvenanceRowError for {OTHER}")
        if self.prov.get(name) == "1020":
            # snapshot isolation: the database undid it, raw
            self.db.undo_all()
            raise OperationalError(1020, "Record has changed since last read")
        if self.prov.get(name) == "swallowed-undo":
            # TASKS-453 item F.2: the database undid it and someone swallowed the error; the stage goes on
            self.db.undo_all()
            return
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
        if how == "validation-naming":
            # TASKS-453 item F.4: a refusal whose text names another folio's record and its own class
            w.frappe.local.message_log.append("left by the refused insert")
            raise ValidationError(
                f"ValidationError: Work Order WO-TEST-1 already has Lot {OTHER}"
            )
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

    def _run(lots, execute=True, folio=101, anchors=True, **world_kwargs):
        world = World(**world_kwargs)
        census = {
            "lots": dict(lots),
            "stages": {
                "work_order": {"refs": ["WO-TEST-1"] if anchors else []},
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
        # TASKS-453 item F.4: the fixed reason and a count, never the refusal's text nor the rolled-back name
        assert (
            "Lot `TEST-LOT-B` was refused: the lot app refused to create it." in reply
        )
        assert "refused by a rule" not in reply
        assert "`TEST-LOT-A`, `TEST-LOT-B`" in reply
        assert '"rolled_back_count": 1' in reply
        assert "LOT-TEST-1" not in reply
        assert "that message was undone too" not in reply
        assert "VERIFIED" not in reply
        assert world.frappe.local.message_log == [
            "said before the command"
        ]  # the refusal's messages taken out

    def test_raw_deadlock_goes_through_the_rollback_and_meets_the_1305(self, run):
        # TASKS-453 item F.2 (decision 602, A6): a 1213/1020 takes the one path of every refusal; the
        # database has undone the savepoint, so the rollback to it meets the 1305
        reply, world = run(TWO, script={2: "deadlock"})
        assert _sent(world) == ["savepoint", "rollback"]
        assert '"op": "database_refused_folio_batch_amb"' in reply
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


#: TASKS-453 item F.2: the fixed reason when an exception nobody foresaw stopped the folio
FOLIO_STOPPED = "the command stopped on an unexpected failure, so it was undone"
THREE = [("TEST-LOT-A", _lot()), ("TEST-LOT-B", _lot()), ("TEST-LOT-C", _lot())]


def _kept_nothing(reply, world):
    """No Lot kept, the savepoint not left open, and the folio's three Lots listed as not migrated."""
    assert world.db.rows == set()
    assert "release" not in _sent(world) or ("rollback", SAVEPOINT) in world.db.sent
    assert "NOT MIGRATED" in reply
    assert "VERIFIED" not in reply
    assert "no migrados: `TEST-LOT-A`, `TEST-LOT-B`, `TEST-LOT-C`." in reply
    assert world.frappe.local.message_log == ["said before the command"]


class TestFolioRollsBackOnAnyException:
    """TASKS-453 item F.2 (decision 600, A2): from the savepoint on, ANY exception rolls the folio back
    to it (a 1305 there: the database undid it already) and is answered with a fixed sentence; the stage
    never returns, nor raises, with Lots inserted and the savepoint left open."""

    def test_the_lookup_for_lot_3_raises_and_no_lot_is_kept(self, run):
        # VM3's case: Lots 1 and 2 are in, the Item lookup for Lot 3 raises
        reply, world = run(THREE, lookup_fails={3: "raise"})
        assert world.inserts == 2
        assert ("rollback", SAVEPOINT) in world.db.sent
        assert "release" not in _sent(world)
        _kept_nothing(reply, world)
        assert "Lot `TEST-LOT-C` was refused: " + FOLIO_STOPPED + "." in reply
        assert '"op": "rollback_folio_batch_amb"' in reply

    def test_an_exception_at_verify_row_keeps_no_lot(self, run):
        from raven_ai_agent.skills.migration_fixer import executor

        calls = {"n": 0}

        def verify_row(doctype, name):
            calls["n"] += 1
            if calls["n"] == 2:  # the check of Lot 2's row
                raise RuntimeError("the check went wrong")
            return True

        with patch.object(executor, "_verify_row", side_effect=verify_row):
            reply, world = run(THREE)
        assert world.inserts == 2
        assert ("rollback", SAVEPOINT) in world.db.sent
        _kept_nothing(reply, world)
        assert "Lot `TEST-LOT-B` was refused: " + FOLIO_STOPPED + "." in reply

    def test_an_exception_at_release_savepoint_keeps_no_lot(self, run):
        reply, world = run(THREE, release_fails=True)
        assert world.inserts == 3
        assert world.db.sent == [
            ("savepoint", SAVEPOINT),
            ("release", SAVEPOINT),
            ("rollback", SAVEPOINT),
        ]
        _kept_nothing(reply, world)
        assert "the folio was refused: " + FOLIO_STOPPED + "." in reply

    def test_a_deadlock_nobody_foresaw_keeps_no_lot(self, run):
        # a 1213 at the lookup for Lot 3: the database undid the transaction, the savepoint with it
        reply, world = run(THREE, lookup_fails={3: "deadlock"})
        assert world.inserts == 2
        assert _sent(world) == ["savepoint", "rollback"]  # the rollback met the 1305
        _kept_nothing(reply, world)
        assert '"op": "database_refused_folio_batch_amb"' in reply
        assert "nothing was kept" in reply

    def test_a_1305_at_release_savepoint_is_answered_not_raised(self, run):
        # second read of TASKS-448, point 4: a deadlock swallowed somewhere left the savepoint gone; the
        # release meets a 1305, the rollback too: the database's refusal, nothing kept
        reply, world = run(THREE, prov={"LOT-TEST-3": "swallowed-undo"})
        assert _sent(world) == ["savepoint", "release", "rollback"]
        _kept_nothing(reply, world)
        assert '"op": "database_refused_folio_batch_amb"' in reply


#: the one sentence of the refusal, after the folio's header
ROLE_REFUSAL = (
    'only a user who holds the role "AMB Lot Migrator" may execute the batch stage, '
    "so nothing was created."
)


class TestOnlyALotMigratorExecutes:
    """TASKS-453 item F.3 (decision 601, A3): executing asks the session user for the role "AMB Lot
    Migrator" before the savepoint; the plan stays open. The app creates no such role."""

    @pytest.mark.parametrize(
        "roles",
        [
            ["System Manager", "Stock Manager", "All", "Guest"],
            [],
            ["AMB Lot Migrator (old)", "amb lot migrator"],
        ],
        ids=["other roles", "no role", "names alike"],
    )
    def test_without_the_role_execute_is_refused_and_nothing_is_sent(self, run, roles):
        reply, world = run(THREE, roles=roles)
        assert world.db.sent == []
        assert world.inserts == 0
        assert world.db.rows == set()
        assert reply.startswith(
            "🚫 **FOLIO 101 NOT MIGRATED / FOLIO NO MIGRADO** — " + ROLE_REFUSAL
        )
        assert '"op": "refuse_no_lot_migrator_role"' in reply
        assert "### Lot" not in reply  # no plan, no Lot touched

    def test_a_site_without_the_role_refuses_even_administrator(self, run):
        # Frappe gives Administrator every role that EXISTS on the site
        # (frappe.permissions.get_roles: `frappe.get_all("Role", pluck="name")`); the
        # app creates no "AMB Lot Migrator", so on a site without it nobody holds it
        roles_on_the_site = ["Administrator", "System Manager", "All", "Guest"]
        reply, world = run(THREE, roles=roles_on_the_site)
        assert world.db.sent == [] and world.inserts == 0
        assert ROLE_REFUSAL in reply

    def test_roles_that_cannot_be_read_refuse(self, run):
        reply, world = run(THREE, roles=RuntimeError("no session"))
        assert world.db.sent == [] and world.inserts == 0
        assert ROLE_REFUSAL in reply

    def test_with_the_role_the_folio_goes_in(self, run):
        reply, world = run(THREE, roles=["AMB Lot Migrator"])
        assert reply.count("VERIFIED") == 3
        assert world.db.sent == [("savepoint", SAVEPOINT), ("release", SAVEPOINT)]
        assert ROLE_REFUSAL not in reply

    @pytest.mark.parametrize(
        "roles", [[], ["AMB Lot Migrator"]], ids=["without", "with"]
    )
    def test_the_plan_stays_open_with_or_without_the_role(self, run, roles):
        reply, world = run(THREE, execute=False, roles=roles)
        assert world.db.sent == [] and world.inserts == 0
        assert "Plan only" in reply
        assert ROLE_REFUSAL not in reply


#: an error class or exception word, as A4 forbids in a reply
ERROR_WORD = re.compile(r"(Error|Exception)", re.IGNORECASE)
#: every record name the fakes can make or show: this command's Lots, another folio's, the Work Order
RECORD = re.compile(r"LOT-TEST-\d+|LOT-OTHER-\d+|WO-TEST-\d+")

#: the reply paths of the batch stage: (case id, run kwargs, Lots kept)
REPLY_PATHS = [
    ("plan only", {"execute": False}, 0),
    ("all Lots in", {}, 3),
    ("a Lot already complete", {"lots": "with-complete"}, 2),
    ("no role", {"roles": []}, 0),
    ("insert refused, naming another folio", {"script": {2: "validation-naming"}}, 0),
    ("insert refused", {"script": {2: "validation"}}, 0),
    ("raw deadlock at an insert", {"script": {2: "deadlock"}}, 0),
    ("converted deadlock at an insert", {"script": {2: "deadlock-converted"}}, 0),
    ("1020 at an insert", {"script": {2: "1020"}}, 0),
    (
        "converted deadlock at a provenance save",
        {"prov": {"LOT-TEST-1": "deadlock-converted"}},
        0,
    ),
    ("1020 at a provenance save", {"prov": {"LOT-TEST-1": "1020"}}, 0),
    ("provenance row skipped", {"prov": {"LOT-TEST-2": "skipped"}}, 3),
    ("lookup for Lot 3 raises", {"lookup_fails": {3: "raise"}}, 0),
    ("deadlock at a lookup", {"lookup_fails": {3: "deadlock"}}, 0),
    ("release raises", {"release_fails": True}, 0),
    ("1305 at the release", {"prov": {"LOT-TEST-3": "swallowed-undo"}}, 0),
    ("no Item", {"patch": ("_resolve_item", None)}, 0),
    ("no row after the insert", {"patch": ("_verify_row", False)}, 0),
    ("no business anchor", {"anchors": False}, 0),
]


class TestRepliesNameNoErrorAndNoRecord:
    """TASKS-453 item F.4 (decision 602, A4, A5): every reply of the batch stage is fixed text: no error
    class or exception word, no lot record of another folio, no rolled-back Batch AMB. It shows counts and
    the folio's own identifiers (the folio, its legacy lot numbers); a Lot this command created and KEPT is
    named in its VERIFIED line."""

    @pytest.mark.parametrize(
        "kwargs, kept", [p[1:] for p in REPLY_PATHS], ids=[p[0] for p in REPLY_PATHS]
    )
    def test_the_reply_names_no_error_and_no_record(self, run, kwargs, kept):
        from raven_ai_agent.skills.migration_fixer import executor

        kwargs = dict(kwargs)
        lots = THREE
        if kwargs.pop("lots", None) == "with-complete":
            lots = [("TEST-LOT-A", _lot("OK", [OTHER]))] + THREE[1:]
        anchors = kwargs.pop("anchors", True)
        target, value = kwargs.pop("patch", (None, None))
        patches = [patch.object(executor, target, return_value=value)] if target else []
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            reply, world = run(lots, anchors=anchors, **kwargs)
        assert len(world.db.rows) == kept
        assert ERROR_WORD.search(reply) is None, ERROR_WORD.search(reply)
        named = set(RECORD.findall(reply))
        assert named == world.db.rows, named  # only a Lot this command created and kept
        assert "TEST-LOT-" in reply or "NOT MIGRATED" in reply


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
