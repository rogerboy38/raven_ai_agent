"""TASKS-501 A5: a real string ``after_install`` hook (the owner's ruling on
REPLY-493 point 2, option (a)), with VM3's must-nots (REPLY-TASKS-498, H).

- Frappe's hook loader sees it: ``_is_valid_hook`` (read from the Frappe
  source on this machine when it is there, else its 16.17.5 text) keeps it,
  and ``hooks.py`` defines no function, class or module a reader could
  mistake for a hook;
- it calls the two idempotent functions the patches use;
- it never raises (a failing step prints its class; the next step runs);
- it reads only Server Script and Scheduled Job Type rows (no role,
  fixture, setting or hook job), writes only ``disabled`` and ``stopped``
  by set-value, never on a script outside the six, deletes, inserts, saves
  and commits nothing, makes no Custom Field;
- it is not wired to migrate;
- it prints fixed words and counts only (a job's name is not printed).

DB-free: a fake ``frappe.db`` holds the rows and records every call.
"""

import ast
import importlib
import inspect
import os
import re
import sys
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "raven_ai_agent")
HOOK = "raven_ai_agent.install.after_install"

SIX = (
    "deploy_raven",
    "openai_webhook.handler",
    "sales_order_webhook.handler",
    "Sales Order Webhook Handler",
    "Raven Webhook Handler Script",
    "/api/method/raven_webhook_handler.handle",
)


def _frappe_init():
    """TASKS-511 F10: Frappe's ``__init__.py`` found by ``frappe.__file__``
    (any layout), not by a fixed bench path; None when there is none.

    Under tests/conftest.py ``frappe`` is a mock with no ``__file__``; then
    the installed package's import spec gives the same file (its ``origin``
    is what ``frappe.__file__`` is set from), without importing it."""
    import importlib.machinery

    import frappe

    path = getattr(frappe, "__file__", None)
    if not isinstance(path, str):
        spec = importlib.machinery.PathFinder.find_spec("frappe")
        path = spec.origin if spec is not None else None
    if isinstance(path, str) and path.endswith("__init__.py") and os.path.isfile(path):
        return path
    return None


def _is_valid_hook():
    """Frappe's predicate, from its source when present (16.17.5 text
    otherwise): ``not isinstance(obj, types.ModuleType | types.FunctionType | type)``."""
    text = None
    init = _frappe_init()
    if init:
        src = open(init, encoding="utf-8").read()
        for node in ast.walk(ast.parse(src)):
            if isinstance(node, ast.FunctionDef) and node.name == "_is_valid_hook":
                text = ast.unparse(node)
    if text is None:
        text = (
            "def _is_valid_hook(obj):\n"
            "    return not isinstance(obj, types.ModuleType | types.FunctionType | type)"
        )
    ns = {"types": types}
    exec(text, ns)  # noqa: S102 -- Frappe's own one-line predicate
    return ns["_is_valid_hook"]


def _loaded_hooks():
    hooks = importlib.import_module("raven_ai_agent.hooks")
    valid = _is_valid_hook()
    return {
        k: v
        for k, v in inspect.getmembers(hooks, predicate=valid)
        if not k.startswith("_")
    }


def test_the_loader_sees_the_string_hook():
    loaded = _loaded_hooks()
    assert loaded["after_install"] == [HOOK]
    mod, fn = HOOK.rsplit(".", 1)
    assert callable(getattr(importlib.import_module(mod), fn))


def test_hooks_py_defines_no_function_and_no_dead_install_name():
    hooks = importlib.import_module("raven_ai_agent.hooks")
    src = open(os.path.join(PKG, "hooks.py"), encoding="utf-8").read()
    tree = ast.parse(src)
    assert not [
        n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))
    ]
    for name in ("post_install", "app_install", "app_uninstall"):
        assert not hasattr(hooks, name), name
    loaded = _loaded_hooks()
    assert "post_install" not in loaded and "app_install" not in loaded


def test_not_wired_to_migrate():
    loaded = _loaded_hooks()
    for key, value in loaded.items():
        if "migrate" in key or "restore" in key:
            assert "install" not in repr(value), key
    assert "raven_ai_agent.install" not in repr(
        {k: v for k, v in loaded.items() if k != "after_install"}
    )


@pytest.fixture()
def site(monkeypatch):
    fr = sys.modules["frappe"]
    st = {"reads": [], "writes": [], "printed": [], "cache": []}
    scripts = {n: {"name": n, "disabled": 0, "script_type": "API"} for n in SIX}
    scripts["deploy_raven"]["script_type"] = "Scheduler Event"
    scripts["Seventh Script"] = {
        "name": "Seventh Script",
        "disabled": 0,
        "script_type": "API",
    }
    jobs = {
        "deploy_raven-SECRET-JOB-TEXT": {"server_script": "deploy_raven", "stopped": 0},
        "job-two": {"server_script": "Raven Webhook Handler Script", "stopped": 0},
        "job-seventh": {"server_script": "Seventh Script", "stopped": 0},
    }
    st["scripts"], st["jobs"] = scripts, jobs

    def get_value(doctype, name, fields=None, as_dict=False, **kw):
        st["reads"].append(doctype)
        assert doctype == "Server Script"
        row = scripts.get(name)
        return dict(row) if row and as_dict else row

    def get_all(doctype, filters=None, pluck=None, **kw):
        st["reads"].append(doctype)
        assert doctype == "Scheduled Job Type" and pluck == "name"
        return [
            n
            for n, j in jobs.items()
            if j["server_script"] == filters["server_script"]
            and j["stopped"] == filters["stopped"]
        ]

    def set_value(doctype, name, field, value, *a, **kw):
        st["writes"].append((doctype, name, field, value))
        (scripts if doctype == "Server Script" else jobs)[name][field] = value

    def forbidden(*a, **kw):
        raise AssertionError("the hook only reads rows and sets disabled / stopped")

    monkeypatch.setattr(fr.db, "get_value", get_value, raising=False)
    monkeypatch.setattr(fr, "get_all", get_all, raising=False)
    monkeypatch.setattr(fr.db, "set_value", set_value, raising=False)
    for name in (
        "delete_doc",
        "get_doc",
        "get_single",
        "get_cached_doc",
        "new_doc",
        "enqueue",
        "get_roles",
    ):
        monkeypatch.setattr(fr, name, forbidden, raising=False)
    for name in (
        "commit",
        "rollback",
        "sql",
        "get_single_value",
        "delete",
        "set_single_value",
    ):
        monkeypatch.setattr(fr.db, name, forbidden, raising=False)
    monkeypatch.setattr(
        fr,
        "client_cache",
        types.SimpleNamespace(delete_value=lambda k: st["cache"].append(k)),
        raising=False,
    )
    monkeypatch.setattr(
        "builtins.print",
        lambda *a, **k: st["printed"].append(" ".join(str(x) for x in a)),
    )
    return st


def _hook():
    return importlib.import_module("raven_ai_agent.install").after_install


LINE = re.compile(
    r"^\[raven_ai_agent\] (?:"
    r"install: (?:start|done|(?:server scripts|script jobs): failed \([A-Za-z_]\w*\))"
    r"|server scripts: (?:"
    + "|".join(re.escape(n) for n in SIX)
    + r"): (?:disabled|already disabled|missing)"
    r"|server scripts: total 6: disabled \d+, already disabled \d+, missing \d+"
    r"|script jobs: total \d+ stopped"
    r")$"
)


def test_first_install_disables_the_six_and_stops_their_jobs(site):
    assert _hook()() is None
    assert all(site["scripts"][n]["disabled"] == 1 for n in SIX)
    assert site["scripts"]["Seventh Script"]["disabled"] == 0
    assert site["jobs"]["job-seventh"]["stopped"] == 0
    assert site["jobs"]["deploy_raven-SECRET-JOB-TEXT"]["stopped"] == 1
    assert site["jobs"]["job-two"]["stopped"] == 1
    assert {w[2:] for w in site["writes"]} <= {("disabled", 1), ("stopped", 1)}
    assert {(w[0], w[2]) for w in site["writes"]} <= {
        ("Server Script", "disabled"),
        ("Scheduled Job Type", "stopped"),
    }
    assert not any(w[1] in ("Seventh Script", "job-seventh") for w in site["writes"])
    assert set(site["reads"]) == {"Server Script", "Scheduled Job Type"}
    assert site["cache"] == ["server_script_map"]


def test_it_prints_fixed_words_and_counts_only(site):
    _hook()()
    out = site["printed"]
    assert (
        out[0] == "[raven_ai_agent] install: start"
        and out[-1] == "[raven_ai_agent] install: done"
    )
    for line in out:
        assert LINE.match(line), line
    assert not any("SECRET" in line or "job-two" in line for line in out)
    assert (
        "[raven_ai_agent] server scripts: total 6: disabled 6, already disabled 0, missing 0"
        in out
    )
    assert (
        "[raven_ai_agent] script jobs: total 1 stopped" in out
    )  # deploy_raven's was stopped by step 1


def test_a_second_run_changes_nothing(site):
    _hook()()
    writes = list(site["writes"])
    site["printed"].clear()
    _hook()()
    assert site["writes"] == writes
    assert "[raven_ai_agent] script jobs: total 0 stopped" in site["printed"]


@pytest.mark.parametrize("failing", ["server scripts", "script jobs"])
def test_it_never_raises_and_the_other_step_runs(site, monkeypatch, failing):
    from raven_ai_agent import install

    class Boom(Exception):
        pass

    def boom():
        raise Boom("text that must not be printed")

    steps = tuple(
        (label, boom if label == failing else fn) for label, fn in install.STEPS
    )
    monkeypatch.setattr(install, "STEPS", steps)
    assert install.after_install() is None
    assert f"[raven_ai_agent] install: {failing}: failed (Boom)" in site["printed"]
    assert not any("must not" in line for line in site["printed"])
    other = "script jobs" if failing == "server scripts" else "server scripts"
    assert any(
        line.startswith(f"[raven_ai_agent] {other}: total") for line in site["printed"]
    )


def test_it_survives_a_missing_frappe_cache(site, monkeypatch):
    fr = sys.modules["frappe"]
    monkeypatch.setattr(fr, "client_cache", None, raising=False)
    _hook()()
    assert any(
        "server scripts: failed (AttributeError)" in line for line in site["printed"]
    )
    assert "[raven_ai_agent] script jobs: total 1 stopped" in site["printed"]


def test_the_module_makes_no_custom_field_and_names_the_patch_functions():
    src = open(os.path.join(PKG, "install.py"), encoding="utf-8").read()
    code = src.split('"""', 2)[2]
    assert "custom_field" not in code and "create_custom_fields" not in code
    assert "commit" not in code and "delete" not in code
    assert "disable_six_server_scripts" in code and "stop_six_script_jobs" in code


def test_the_patch_still_prints_its_job_lines(site):
    from raven_ai_agent.patches.v13_7 import stop_six_script_jobs

    assert stop_six_script_jobs.execute() == 2
    assert (
        "[raven_ai_agent] script jobs: deploy_raven-SECRET-JOB-TEXT (deploy_raven): stopped"
        in site["printed"]
    )
