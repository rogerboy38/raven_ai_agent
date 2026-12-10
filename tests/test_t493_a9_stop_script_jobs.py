"""TASKS-493 A9 (VM3 minor 2): a new idempotent patch stops the Scheduled
Job Type of any of the six named Server Scripts whose job is still running,
whether or not the script was disabled by the earlier patch. One line per
job stopped and a total; on a site with no such job, the zero total.

A fake ``frappe.db`` holds Scheduled Job Type rows and records every write;
``frappe.delete_doc`` and any document load or save fail the test.
"""

import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "raven_ai_agent")
DOTTED = "raven_ai_agent.patches.v13_7.stop_six_script_jobs"
TAG = "[raven_ai_agent] script jobs"

SIX = (
    "deploy_raven",
    "openai_webhook.handler",
    "sales_order_webhook.handler",
    "Sales Order Webhook Handler",
    "Raven Webhook Handler Script",
    "/api/method/raven_webhook_handler.handle",
)


@pytest.fixture()
def site(monkeypatch):
    fr = sys.modules["frappe"]
    state = {"writes": [], "printed": []}

    def build(jobs):
        table = {j["name"]: dict(j) for j in jobs}

        def get_all(doctype, filters=None, pluck=None, **kw):
            assert doctype == "Scheduled Job Type" and pluck == "name"
            return [
                j["name"]
                for j in table.values()
                if j["server_script"] == filters["server_script"]
                and j["stopped"] == filters["stopped"]
            ]

        def set_value(doctype, name, field, value, *a, **kw):
            state["writes"].append((doctype, name, field, value))
            table[name][field] = value

        def forbidden(*a, **kw):
            raise AssertionError("no delete, load or save")

        monkeypatch.setattr(fr, "get_all", get_all, raising=False)
        monkeypatch.setattr(fr.db, "set_value", set_value, raising=False)
        for name in ("delete_doc", "get_doc", "get_cached_doc"):
            monkeypatch.setattr(fr, name, forbidden, raising=False)
        state["table"] = table
        return state

    monkeypatch.setattr(
        "builtins.print",
        lambda *a, **k: state["printed"].append(" ".join(str(x) for x in a)),
    )
    return build


def _patch():
    import importlib

    return importlib.import_module(DOTTED)


def test_the_zero_total(site):
    st = site([{"name": "other-job", "server_script": "Triggers Script", "stopped": 0}])
    assert _patch().execute() == 0
    assert st["writes"] == []
    assert st["printed"] == [f"{TAG}: total 0 stopped"]


def test_a_running_job_of_each_script_is_stopped(site):
    jobs = [{"name": f"job-{i}", "server_script": s, "stopped": 0} for i, s in enumerate(SIX)]
    jobs += [
        {"name": "job-old", "server_script": SIX[0], "stopped": 1},
        {"name": "job-other", "server_script": "Triggers Script", "stopped": 0},
        {"name": "job-none", "server_script": None, "stopped": 0},
    ]
    st = site(jobs)
    assert _patch().execute() == 6
    assert sorted(w[1] for w in st["writes"]) == [f"job-{i}" for i in range(6)]
    assert all(w[0] == "Scheduled Job Type" and w[2:] == ("stopped", 1) for w in st["writes"])
    assert st["table"]["job-other"]["stopped"] == 0
    assert st["table"]["job-none"]["stopped"] == 0
    assert st["printed"][:-1] == [f"{TAG}: job-{i} ({s}): stopped" for i, s in enumerate(SIX)]
    assert st["printed"][-1] == f"{TAG}: total 6 stopped"


def test_the_one_job_case_and_a_second_run(site):
    st = site([{"name": "deploy-job", "server_script": "deploy_raven", "stopped": 0}])
    assert _patch().execute() == 1
    assert st["printed"] == [f"{TAG}: deploy-job (deploy_raven): stopped", f"{TAG}: total 1 stopped"]
    st["printed"].clear()
    assert _patch().execute() == 0
    assert st["printed"] == [f"{TAG}: total 0 stopped"]
    assert len(st["writes"]) == 1


def test_whatever_the_script_state():
    """No read of the Server Script: its job is stopped whether the script is
    enabled, disabled or missing."""
    with open(os.path.join(PKG, "patches", "v13_7", "stop_six_script_jobs.py"), encoding="utf-8") as fh:
        src = fh.read()
    assert '"Server Script"' not in src and "disabled" not in src.split('"""')[2]


def test_the_six_names_are_the_earlier_patch_s():
    from raven_ai_agent.patches.v13_7 import disable_six_server_scripts as earlier

    assert _patch().SCRIPT_NAMES == earlier.SCRIPT_NAMES == SIX


def test_listed_after_provider_retries_default():
    with open(os.path.join(PKG, "patches.txt"), encoding="utf-8") as fh:
        lines = [x.strip() for x in fh if x.strip() and not x.startswith("#")]
    assert not any(x.startswith("[") for x in lines)
    assert lines[-2:] == ["raven_ai_agent.patches.v13_7.provider_retries_default", DOTTED]
