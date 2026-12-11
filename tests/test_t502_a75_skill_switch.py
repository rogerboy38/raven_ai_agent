"""TASKS-502 A7.5: the skill switch matches its skills.

- One normal form for a skill code and a registry name
  (``framework.norm_skill_code``): lower case, ``_`` and spaces as ``-``.
- A row switched off in either spelling switches the skill off, in the V2
  router, the V1 router and the V1 data-quality pre-processor; an "off" row
  wins over an "on" row of the same normal form.
- ``sync_doctype_registry`` makes no second row for a code that has a row in
  another spelling, and so never adds an "on" row beside an "off" one.

DB-free; frappe is faked.
"""

import os
from unittest.mock import MagicMock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "raven_ai_agent")


@pytest.fixture()
def reg(monkeypatch):
    """AI Skill Registry rows: [(skill_code, is_active)]."""
    import frappe

    rows = []

    def get_all(doctype, filters=None, pluck=None, **kw):
        assert doctype == "AI Skill Registry"
        out = [
            r
            for r in rows
            if not filters
            or all(r[1] == v for k, v in filters.items() if k == "is_active")
        ]
        return [r[0] for r in out]

    monkeypatch.setattr(frappe, "get_all", get_all, raising=False)
    monkeypatch.setattr(
        frappe.db,
        "exists",
        lambda dt, name: any(r[0] == name for r in rows),
        raising=False,
    )
    return rows


@pytest.mark.parametrize(
    "code,norm",
    [
        ("migration_fixer", "migration-fixer"),
        ("migration-fixer", "migration-fixer"),
        ("Migration_Fixer", "migration-fixer"),
        (" skill creator ", "skill-creator"),
        ("iot__motion", "iot-motion"),
        ("_iot_motion_", "iot-motion"),
        ("iot-motion", "iot-motion"),
        (None, ""),
        (5, ""),
    ],
)
def test_the_normal_form(code, norm):
    from raven_ai_agent.skills.framework import norm_skill_code

    assert norm_skill_code(code) == norm


@pytest.mark.parametrize(
    "spelling", ["migration_fixer", "migration-fixer", "MIGRATION_FIXER"]
)
@pytest.mark.parametrize("registered", ["migration-fixer", "migration_fixer"])
def test_either_spelling_switches_the_skill_off(reg, spelling, registered):
    from raven_ai_agent.skills import framework

    reg.append((spelling, 0))
    assert framework.skill_switched_off(registered)
    router = framework.SkillRouter.__new__(framework.SkillRouter)
    assert framework.norm_skill_code(registered) in router._disabled_skills()


def test_off_wins_over_on(reg):
    from raven_ai_agent.skills import framework

    reg.extend([("skill-creator", 1), ("skill_creator", 0)])
    assert framework.skill_switched_off("skill-creator")
    reg.clear()
    reg.append(("skill-creator", 1))
    assert not framework.skill_switched_off("skill-creator")


def test_outside_frappe_nothing_is_off(monkeypatch):
    import frappe

    from raven_ai_agent.skills import framework

    monkeypatch.setattr(
        frappe,
        "get_all",
        MagicMock(side_effect=RuntimeError("no table")),
        raising=False,
    )
    assert framework.disabled_skill_codes() == set()


@pytest.mark.parametrize(
    "registered,row",
    [("migration-fixer", "migration_fixer"), ("migration_fixer", "migration-fixer")],
)
def test_the_v2_router_skips_a_skill_off_in_the_other_spelling(
    reg, monkeypatch, registered, row
):
    import types

    from raven_ai_agent.skills import framework

    class Mf(framework.SkillBase):
        name = registered
        triggers = ["zebra"]
        patterns = []

        def handle(self, q, c=None):
            return {"handled": True, "response": "x"}

    router = framework.SkillRouter.__new__(framework.SkillRouter)
    router.registry = types.SimpleNamespace(get_all=lambda: {registered: Mf})
    router._skill_instances = {}
    router._learner = types.SimpleNamespace(get_confidence_boost=lambda q, n: 0.0)
    monkeypatch.setattr(router, "_get_or_create_skill", lambda n: Mf())
    assert [m[0] for m in router._find_matches("zebra")] == [registered]
    reg.append((row, 0))
    assert router._find_matches("zebra") == []


def test_the_v1_router_honours_the_switch(reg):
    from raven_ai_agent.skills import framework
    from raven_ai_agent.skills import router as v1

    class Sc(framework.SkillBase):
        name = "skill-creator"
        triggers = ["create skill"]
        patterns = []

        def handle(self, q, c=None):
            return {"handled": True, "response": "made"}

    r = v1.SkillRouter.__new__(v1.SkillRouter)
    r.skills = {"skill-creator": Sc()}
    assert r.route("create skill demo")["response"] == "made"
    assert r.can_handle("create skill demo")
    reg.append(("skill_creator", 0))
    assert r.route("create skill demo") is None
    assert not r.can_handle("create skill demo")


def test_the_v1_scanner_pre_processor_reads_the_switch():
    src = open(os.path.join(PKG, "api", "agent.py"), encoding="utf-8").read()
    i = src.index('scanner_keywords = ["scan"')
    # combined with TASKS-501 A2/A4: their lines come first
    block = src[i : i + 1800]
    assert (
        'skill_switched_off(\n                "data-quality-scanner"\n            )'
        in block
    )
    assert "trigger_regex(kw).search(query)" in block


def test_sync_makes_no_second_row(reg, monkeypatch):
    import frappe

    from raven_ai_agent.skills import framework

    class A(framework.SkillBase):
        name = "skill-creator"
        description = "d"
        triggers = []

        def handle(self, q, c=None):
            return None

    class B(A):
        name = "iot_motion"

    class C(A):
        name = "bom-agent"

    import types

    router = framework.SkillRouter.__new__(framework.SkillRouter)
    router.registry = types.SimpleNamespace(
        get_all=lambda: {"skill-creator": A, "iot_motion": B, "bom-agent": C}
    )
    reg.extend([("skill_creator", 0), ("iot-motion", 1)])
    made = []

    def get_doc(d):
        made.append(dict(d))
        return MagicMock()

    monkeypatch.setattr(frappe, "get_doc", get_doc, raising=False)
    monkeypatch.setattr(frappe.db, "commit", MagicMock(), raising=False)
    router.sync_doctype_registry()
    assert [m["skill_code"] for m in made] == ["bom-agent"]
