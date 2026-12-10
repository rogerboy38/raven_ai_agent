"""TASKS-490 A2: the Server-Script patch disables exactly six scripts by
name, never deletes, is idempotent, and is listed in the package's own
``patches.txt`` (the one Frappe reads), while the old kill-patch and the
repository-root ``patches.txt`` entry are gone.

A fake ``frappe.db`` holds Server Script rows (the six, the eight other names
of the old kill list, among them a live DocType-Event script) and records
every write; ``frappe.delete_doc`` and any document load/save fail the test.
"""

import os
import sys
from types import SimpleNamespace

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "raven_ai_agent")
DOTTED = "raven_ai_agent.patches.v13_7.disable_six_server_scripts"

SIX = (
    "deploy_raven",
    "openai_webhook.handler",
    "sales_order_webhook.handler",
    "Sales Order Webhook Handler",
    "Raven Webhook Handler Script",
    "/api/method/raven_webhook_handler.handle",
)
# The other eight names of the old kill list.
EIGHT = (
    "pdf_to_erpnext_processor",
    "Raven Channel Permission Patch - Startup",
    "Raven Channel Permission Patch",
    "Raven Channel Permission Fix",
    "Batch Raven Channel Creator",
    "Triggers Script",
    "Sales Order PDF Processor",
    "Raven Channel Permission Patch - Global",
)


class FakeDB:
    def __init__(self, rows, jobs=()):
        self.rows = {r["name"]: dict(r) for r in rows}
        self.jobs = {j["name"]: dict(j) for j in jobs}
        self.writes = []

    def get_value(self, doctype, name, fields, as_dict=False):
        assert doctype == "Server Script"
        row = self.rows.get(name)
        if row is None:
            return None
        return SimpleNamespace(
            **{f: row.get(f) for f in fields}, get=lambda k, r=row: r.get(k)
        )

    def set_value(self, doctype, name, field, value, *a, **kw):
        self.writes.append((doctype, name, field, value))
        table = self.rows if doctype == "Server Script" else self.jobs
        table[name][field] = value


@pytest.fixture()
def site(monkeypatch):
    fr = sys.modules["frappe"]
    state = {"cleared": [], "printed": []}

    def build(rows, jobs=()):
        db = FakeDB(rows, jobs)
        monkeypatch.setattr(fr, "db", db, raising=False)

        def get_all(doctype, filters=None, pluck=None, **kw):
            assert doctype == "Scheduled Job Type"
            return [
                j["name"]
                for j in db.jobs.values()
                if j["server_script"] == filters["server_script"]
                and j["stopped"] == filters["stopped"]
            ]

        monkeypatch.setattr(fr, "get_all", get_all, raising=False)
        monkeypatch.setattr(
            fr,
            "client_cache",
            SimpleNamespace(delete_value=lambda k: state["cleared"].append(k)),
            raising=False,
        )

        def forbidden(*a, **kw):
            raise AssertionError("the patch must not delete, load or save a document")

        for attr in ("delete_doc", "get_doc", "get_cached_doc"):
            monkeypatch.setattr(fr, attr, forbidden, raising=False)
        return db

    import builtins

    real_print = builtins.print
    monkeypatch.setattr(
        builtins,
        "print",
        lambda *a, **kw: state["printed"].append(" ".join(map(str, a))),
    )
    state["build"] = build
    yield state
    builtins.print = real_print


def _row(name, disabled=0, script_type="API", **kw):
    return dict(name=name, disabled=disabled, script_type=script_type, **kw)


def _patch():
    import importlib

    return importlib.import_module(DOTTED)


def test_disables_exactly_the_six_and_leaves_the_eight(site):
    rows = [_row(n) for n in SIX] + [
        _row(n, script_type="DocType Event", reference_doctype="Sales Order")
        if n == "Triggers Script"
        else _row(n)
        for n in EIGHT
    ]
    db = site["build"](rows)
    counts = _patch().execute()
    assert counts == {"disabled": 6, "already disabled": 0, "missing": 0}
    assert sorted(w[1] for w in db.writes) == sorted(SIX)
    assert all(w[0] == "Server Script" and w[2:] == ("disabled", 1) for w in db.writes)
    for n in EIGHT:  # untouched, the live DocType-Event one included
        assert db.rows[n]["disabled"] == 0
    assert site["cleared"] == ["server_script_map"]


def test_prints_one_line_per_name_and_a_total(site):
    site["build"]([_row(SIX[0]), _row(SIX[1], disabled=1)])
    _patch().execute()
    lines = site["printed"]
    assert len(lines) == 7
    assert lines[0].endswith(f"{SIX[0]}: disabled")
    assert lines[1].endswith(f"{SIX[1]}: already disabled")
    assert all(line.endswith(": missing") for line in lines[2:6])
    assert lines[6].endswith("total 6: disabled 1, already disabled 1, missing 4")


def test_second_run_changes_nothing(site):
    db = site["build"]([_row(n) for n in SIX] + [_row(n) for n in EIGHT])
    _patch().execute()
    first = list(db.writes)
    site["cleared"].clear()
    counts = _patch().execute()
    assert db.writes == first
    assert counts == {"disabled": 0, "already disabled": 6, "missing": 0}
    assert site["cleared"] == []  # nothing changed: no cache clear


def test_all_six_already_disabled_is_a_no_op(site):
    db = site["build"]([_row(n, disabled=1) for n in SIX])
    counts = _patch().execute()
    assert db.writes == [] and site["cleared"] == []
    assert counts["already disabled"] == 6


def test_three_enabled_three_disabled(site):
    db = site["build"]([_row(n, disabled=i % 2) for i, n in enumerate(SIX)])
    counts = _patch().execute()
    assert counts == {"disabled": 3, "already disabled": 3, "missing": 0}
    assert sorted(w[1] for w in db.writes) == sorted(SIX[0::2])


def test_a_scheduler_script_has_its_jobs_stopped(site):
    db = site["build"](
        [_row("deploy_raven", script_type="Scheduler Event")],
        jobs=[
            dict(name="job-a", server_script="deploy_raven", stopped=0),
            dict(name="job-b", server_script="Triggers Script", stopped=0),
        ],
    )
    _patch().execute()
    assert ("Scheduled Job Type", "job-a", "stopped", 1) in db.writes
    assert db.jobs["job-b"]["stopped"] == 0


def test_listed_in_the_package_patches_txt_only_once():
    with open(os.path.join(PKG, "patches.txt")) as f:
        lines = [ln.strip() for ln in f if ln.strip()]
    assert lines.count(DOTTED) == 1
    assert not any(ln.startswith("[") for ln in lines)  # no section header added


def test_old_kill_patch_and_root_entry_are_gone():
    assert not os.path.exists(
        os.path.join(
            PKG,
            "patches",
            "v13_6",
            "p3_kill_patches",
            "kill_migrated_server_scripts.py",
        )
    )
    root = os.path.join(ROOT, "patches.txt")
    if os.path.exists(root):
        with open(root) as f:
            assert "kill_migrated_server_scripts" not in f.read()


def test_the_source_never_deletes():
    import re

    with open(os.path.join(PKG, *DOTTED.split(".")[1:]) + ".py") as f:
        src = f.read()
    assert not re.search(r"delete_doc|\.delete\(|DELETE\s+FROM|\bsql\(", src)
