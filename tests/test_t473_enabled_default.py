"""TASKS-473 F.1: AI Agent Settings.enabled defaults to 0; a stored value is kept.

A fresh install reads 0. A migrate over a stored 1 keeps 1, and over a stored
0 keeps 0: nothing in this app (no patch, no fixture, no hook) writes the
field, and Frappe itself never rewrites a stored Singles value on migrate.

DB-free. ``FrappeSite`` below plays the three steps of Frappe 16.17.5 that
touch a Single's values, with the source lines it mirrors:

- install-app: ``installer.install_app`` -> ``sync_for`` (import the DocType
  JSON) -> ``add_to_installed_apps`` -> ``post_install`` -> ``init_singles``
  (installer.py:548-561): a Single that has NO row in tabSingles gets a new
  document with the JSON defaults, saved (``Document.update_single``); a
  Single that has any row is skipped.
- migrate: ``SiteMigration.run_schema_updates`` (migrate.py:137-145): the
  app's patches, then ``sync_all`` -> ``import_file_by_path`` ->
  ``import_doc`` -> ``delete_old_doc`` -> ``delete_doc("DocType", ...,
  for_reload=True)`` -> ``delete_from_table``, whose Singles branch is only
  for a doctype that is not "DocType" (delete_doc.py:247-250): re-importing
  the DocType deletes and re-inserts the DocType row, never its values.
  ``post_schema_updates`` (migrate.py:147-175) syncs jobs, fixtures and
  customizations; ``init_singles`` is not called on migrate.
- read: ``Database.get_single_value`` (database.py:878-923): the stored
  string, or None when there is no row, cast by ``cast_fieldtype`` (a Check
  is ``cint``).

``TestFrappeSourceStillSaysSo`` pins those lines in the Frappe tree the bench
uses (skipped when it cannot be found), so the model cannot drift silently.
"""

import ast
import importlib.machinery
import json
import os
import re
from unittest.mock import MagicMock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "raven_ai_agent")
SETTINGS_JSON = os.path.join(
    PKG, "raven_ai_agent", "doctype", "ai_agent_settings", "ai_agent_settings.json"
)
DOCTYPE = "AI Agent Settings"


def _meta():
    with open(SETTINGS_JSON) as f:
        return json.load(f)


def _cint(value):
    try:
        return int(float(value or 0))
    except (TypeError, ValueError):
        return 0


class FrappeSite:
    """tabSingles and tabDocType of one site, and the steps that touch them."""

    def __init__(self):
        self.singles = {}  # (doctype, field) -> stored string, as in tabSingles
        self.doctypes = {}  # name -> DocType JSON

    # sync_for / sync_all -> import_file_by_path -> import_doc
    def import_doctype(self, meta):
        # delete_old_doc -> delete_doc("DocType", name, for_reload=True) ->
        # delete_from_table("DocType", name): the DocType row only.
        self.doctypes.pop(meta["name"], None)
        self.doctypes[meta["name"]] = meta

    def rows_of(self, doctype):
        return {f: v for (dt, f), v in self.singles.items() if dt == doctype}

    # post_install -> init_singles
    def init_singles(self):
        for name, meta in self.doctypes.items():
            if not meta.get("issingle"):
                continue
            if self.rows_of(name):
                continue  # `if frappe.db.get_singles_dict(single): continue`
            doc = {
                df["fieldname"]: df["default"]
                for df in meta["fields"]
                if df.get("default") not in (None, "")
            }
            self.save_single(name, doc)

    # Document.update_single
    def save_single(self, doctype, values):
        for key in [k for k in self.singles if k[0] == doctype]:
            del self.singles[key]
        for field, value in values.items():
            self.singles[(doctype, field)] = str(value)

    def install_app(self, metas):
        for meta in metas:
            self.import_doctype(meta)
        self.init_singles()

    def migrate(self, metas, fixtures=()):
        # patches: see TestNothingInThisAppWritesTheField
        for meta in metas:
            self.import_doctype(meta)
        # post_schema_updates: a fixture of AI Agent Settings would be the one
        # way a migrate rewrites its values (sync_fixtures imports the record).
        for doctype, values in fixtures:
            self.save_single(doctype, values)

    def get_single_value(self, doctype, fieldname):
        value = self.singles.get((doctype, fieldname))
        fieldtype = next(
            df["fieldtype"]
            for df in self.doctypes[doctype]["fields"]
            if df["fieldname"] == fieldname
        )
        return _cint(value) if fieldtype in ("Check", "Int") else value


def _is_enabled_on(site):
    """ai_settings.is_enabled() reading this site's tabSingles."""
    import frappe

    from raven_ai_agent.api import ai_settings

    frappe.db.get_single_value = MagicMock(side_effect=site.get_single_value)
    return ai_settings.is_enabled()


def _app_fixtures():
    """The `fixtures` hook of raven_ai_agent/hooks.py, read without importing it."""
    with open(os.path.join(PKG, "hooks.py")) as f:
        tree = ast.parse(f.read())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "fixtures" for t in node.targets
        ):
            return ast.literal_eval(node.value)
    return []


class TestTheJsonDefault:
    def test_enabled_default_is_the_string_zero(self):
        enabled = [df for df in _meta()["fields"] if df["fieldname"] == "enabled"]
        assert len(enabled) == 1
        assert enabled[0]["fieldtype"] == "Check"
        assert enabled[0].get("default") == "0"


class TestFreshInstall:
    def test_a_fresh_install_reads_0(self):
        site = FrappeSite()
        site.install_app([_meta()])
        assert site.singles[(DOCTYPE, "enabled")] == "0"
        assert site.get_single_value(DOCTYPE, "enabled") == 0
        assert _is_enabled_on(site) is False

    def test_a_second_install_pass_keeps_what_is_stored(self):
        site = FrappeSite()
        site.install_app([_meta()])
        site.save_single(DOCTYPE, {**site.rows_of(DOCTYPE), "enabled": 1})
        site.init_singles()
        assert site.get_single_value(DOCTYPE, "enabled") == 1


class TestMigrateKeepsTheStoredValue:
    @pytest.mark.parametrize("stored, on", [(1, True), (0, False)])
    def test_migrate_over_a_stored_value_keeps_it(self, stored, on):
        site = FrappeSite()
        site.install_app([_meta()])
        site.save_single(DOCTYPE, {**site.rows_of(DOCTYPE), "enabled": stored})
        before = dict(site.singles)
        site.migrate([_meta()], fixtures=self._fixtures_this_app_ships())
        assert site.singles == before
        assert site.get_single_value(DOCTYPE, "enabled") == stored
        assert _is_enabled_on(site) is on

    def test_migrate_over_a_site_installed_with_the_old_default_keeps_1(self):
        old = _meta()
        for df in old["fields"]:
            if df["fieldname"] == "enabled":
                df["default"] = "1"
        site = FrappeSite()
        site.install_app([old])
        assert site.get_single_value(DOCTYPE, "enabled") == 1
        site.migrate([_meta()], fixtures=self._fixtures_this_app_ships())
        assert site.get_single_value(DOCTYPE, "enabled") == 1

    @staticmethod
    def _fixtures_this_app_ships():
        """(doctype, values) for every Single fixture of AI Agent Settings."""
        out = []
        if DOCTYPE in [
            f if isinstance(f, str) else f.get("dt") for f in _app_fixtures()
        ]:
            path = os.path.join(PKG, "fixtures", "ai_agent_settings.json")
            values = {"enabled": 1}  # a fixture record overwrites what is stored
            if os.path.exists(path):
                with open(path) as f:
                    rows = json.load(f)
                values = {k: v for k, v in rows[0].items() if k != "doctype"}
            out.append((DOCTYPE, values))
        return out


class TestNothingInThisAppWritesTheField:
    def test_ai_agent_settings_is_no_fixture(self):
        names = [f if isinstance(f, str) else f.get("dt") for f in _app_fixtures()]
        assert DOCTYPE not in names

    def test_no_patch_and_no_hook_writes_enabled(self):
        writes = re.compile(
            r"(set_single_value|set_value|db_set|\.save\(|update_single)", re.S
        )
        with open(os.path.join(PKG, "patches.txt")) as f:
            patches = [
                ln.strip() for ln in f if ln.strip() and not ln.startswith(("#", "["))
            ]
        sources = []
        for dotted in patches:
            rel = dotted.split()[0].replace("raven_ai_agent.", "", 1).replace(".", "/")
            path = os.path.join(PKG, rel + ".py")
            if os.path.exists(path):
                sources.append(path)
        sources.append(os.path.join(PKG, "hooks.py"))
        for path in sources:
            with open(path) as f:
                text = f.read()
            for m in re.finditer(r"AI Agent Settings", text):
                window = text[m.start() : m.start() + 400]
                assert not (
                    writes.search(window) and re.search(r"[\"']enabled[\"']", window)
                ), f"{path} writes AI Agent Settings.enabled"

    def test_no_migrate_or_install_hook_touches_the_settings(self):
        with open(os.path.join(PKG, "hooks.py")) as f:
            tree = ast.parse(f.read())
        names = {
            t.id
            for n in tree.body
            if isinstance(n, ast.Assign)
            for t in n.targets
            if isinstance(t, ast.Name)
        }
        assert "after_migrate" not in names and "before_migrate" not in names


def _frappe_source():
    spec = importlib.machinery.PathFinder.find_spec("frappe")
    if spec is None or not spec.submodule_search_locations:
        return None
    return list(spec.submodule_search_locations)[0]


class TestFrappeSourceStillSaysSo:
    """The lines FrappeSite mirrors, read from the Frappe tree on sys.path."""

    @pytest.fixture()
    def src(self):
        root = _frappe_source()
        if root is None or not os.path.exists(os.path.join(root, "installer.py")):
            pytest.skip("Frappe source tree not on sys.path")

        def read(rel):
            with open(os.path.join(root, rel)) as f:
                return f.read()

        return read

    def test_init_singles_skips_a_single_that_has_rows(self, src):
        text = src("installer.py")
        body = text[text.index("def init_singles") :][:600]
        assert "if frappe.db.get_singles_dict(single):" in body
        assert "continue" in body.split("get_singles_dict(single):", 1)[1][:40]

    def test_migrate_never_calls_init_singles(self, src):
        assert "init_singles" not in src("migrate.py")

    def test_reimporting_a_doctype_keeps_its_singles_rows(self, src):
        text = src(os.path.join("model", "delete_doc.py"))
        body = text[text.index("def delete_from_table") :][:300]
        assert 'if doctype != "DocType" and doctype == name:' in body

    def test_a_check_value_is_read_with_cint(self, src):
        text = src(os.path.join("utils", "data.py"))
        body = text[text.index("def cast_fieldtype") :][:900]
        assert re.search(r'"Int", "Check"\):\s*\n\s*value = cint\(value\)', body)
