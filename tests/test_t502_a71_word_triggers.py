"""TASKS-502 A7.1: skill triggers are matched as words, not as substrings.

- A trigger matches a whole word (or whole words), never a fragment of
  another word; a pattern may neither start nor end inside a word.
- The document rule: a sentence that names a document (a document-shaped
  id), an item, a lot or an order is answered by a skill only on one of its
  patterns or on two different trigger words of its own.
- A skill offered the message that declines leaves "offered: <skill>,
  declined" in the episode's trace (no text).
- The V1 skill router keeps the same rules; skill-creator declines;
  agent_v2's skills-first step has the trigger score as its bar.

DB-free; no provider, no socket.
"""

import os
import types
from unittest.mock import MagicMock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "raven_ai_agent")


@pytest.fixture()
def fw(monkeypatch):
    import frappe

    monkeypatch.setattr(frappe, "get_all", MagicMock(return_value=[]), raising=False)
    from raven_ai_agent.skills import framework

    return framework


@pytest.fixture()
def skills(fw):
    reg = fw.get_registry()
    out = {}
    for name, cls in reg.get_all().items():
        try:
            out[name] = cls()
        except Exception:  # migration-fixer needs a bound agent
            continue
    return out


def _score(skill, q):
    ok, score = skill.can_handle(q)
    return score if ok else 0.0


# --------------------------------------------------------- whole words --
@pytest.mark.parametrize(
    "trigger,text,hit",
    [
        ("movement", "stock movements of the item", False),
        ("movement", "any movement in L1", True),
        ("pir", "lots near expiry", False),
        ("pir", "is the pir on", True),
        ("detect", "detected", False),
        ("follow up", "follow-up", True),
        ("follow up", "follow   up", True),
        ("create skill", "recreate skill", False),
        ("ph", "phone", False),
        ("temp", "template", False),
        ("scan", "scanned", False),
        ("pre-flight", "run pre-flight now", True),
        ("valida coa", "invalida coa", False),
        ("cotización", "cotización 5", True),
    ],
)
def test_a_trigger_is_whole_words(fw, trigger, text, hit):
    assert bool(fw.trigger_regex(trigger).search(text)) is hit


@pytest.mark.parametrize(
    "pattern,text,hit",
    [
        ("(?:motion|movement|pir).*(?:l\\d{1,2}|bot)", "expiry of lot l12", False),
        ("(?:motion|movement|pir).*(?:l\\d{1,2}|bot)", "motion on l12", True),
        ("(?:what|how).*(?:temperature|temp)", "how do i fill the template", False),
        ("al-?[a-z]+-?\\d+-?\\d*", "total-12", False),
        ("al-?[a-z]+-?\\d+-?\\d*", "show al-qx-12", True),
    ],
)
def test_a_pattern_neither_starts_nor_ends_inside_a_word(fw, pattern, text, hit):
    assert bool(fw.word_search(pattern, text)) is hit


def test_a_bad_pattern_is_no_match(fw):
    assert fw.word_search("(", "x") is None


def test_a_trigger_inside_a_longer_one_counts_once(fw):
    class S(fw.SkillBase):
        name = "s-test"
        triggers = ["sensor", "sensor status"]
        patterns = []

        def handle(self, q, c=None):
            return None

    assert S().trigger_hits("sensor status please") == ["sensor status"]
    assert S().trigger_hits("") == []


# --------------------------------------------------------- the owner's --
OWNER = "show the stock movements of item 0302 this month"
EXPIRY = "which lots expire this month, detect the expired ones"


def test_the_movements_sentence_reaches_no_sensor_skill(skills):
    for name in ("iot_motion", "iot_sensor_manager", "iot_humidity", "iot_temperature"):
        assert _score(skills[name], OWNER) == 0.0, name


def test_the_expiry_sentence_reaches_no_sensor_skill(skills):
    for name in ("iot_motion", "iot_sensor_manager", "iot_humidity", "iot_temperature"):
        assert _score(skills[name], EXPIRY) == 0.0, name


@pytest.mark.parametrize(
    "text,named",
    [
        (OWNER, True),
        (EXPIRY, True),
        ("validate SO-00752", True),
        ("check MFG-WO-0001", True),
        ("orden de venta", True),
        ("la caducidad del lote", True),
        ("any motion in L1", False),
        ("what is the temperature", False),
        ("SO 12", False),
    ],
)
def test_names_a_document(fw, text, named):
    assert fw.names_a_document(text) is named


def test_the_rule_on_one_trigger_word(fw):
    class S(fw.SkillBase):
        name = "s-rule"
        triggers = ["stock", "movement", "movements"]
        patterns = ["kardex\\s+\\d+"]

        def handle(self, q, c=None):
            return None

    s = S()
    assert s.can_handle("stock of item 0302") == (False, 0.0)  # one word, a document
    assert s.can_handle("stock movements of item 0302") == (
        True,
        fw.TRIGGER_SCORE,
    )  # two words
    assert s.can_handle("kardex 12 of item 0302") == (
        True,
        fw.PATTERN_SCORE,
    )  # a pattern
    assert s.can_handle("movement today") == (True, fw.TRIGGER_SCORE)  # no document
    assert s.can_handle("stock today") == (False, 0.0)  # "stock" itself names stock


@pytest.mark.parametrize(
    "skill,text",
    [
        ("iot_motion", "any motion in L1"),
        ("iot_temperature", "what is the temperature in L1"),
        ("coa_validator", "validate COA-26-0011"),
        ("data-quality-scanner", "validate SO-00752"),
        ("formulation-reader", "show batches for item 0302"),
        ("bom-agent", "bom health FMIX-0302-01"),
        ("crm-agent", "show pipeline"),
        ("crm-agent", "next step OPP-0001"),
        ("skill-creator", "create skill demo"),
    ],
)
def test_the_routes_that_were_meant_still_score(skills, skill, text):
    assert _score(skills[skill], text) >= 0.8


# --------------------------------------------------------- the trace --
def test_a_declining_skill_leaves_offered_declined(fw, monkeypatch):
    from raven_ai_agent.api import route_trace

    class Decl(fw.SkillBase):
        name = "decl-501"
        triggers = ["zebra"]
        patterns = []

        def handle(self, q, c=None):
            return None

    class Boom(Decl):
        name = "boom-501"

        def handle(self, q, c=None):
            raise RuntimeError("secret text")

    classes = {"decl-501": Decl, "boom-501": Boom}
    reg = types.SimpleNamespace(get_all=lambda: dict(classes))
    router = fw.SkillRouter.__new__(fw.SkillRouter)
    router.registry = reg
    router._skill_instances = {}
    router._learner = types.SimpleNamespace(
        get_confidence_boost=lambda q, n: 0.0, record=lambda *a, **k: None
    )
    router.declined = []
    monkeypatch.setattr(router, "_get_or_create_skill", lambda n: classes[n]())
    with route_trace.trace() as t:
        assert router.route("zebra crossing") is None
        lines = route_trace.lines(t)
    assert sorted(router.declined) == ["boom-501", "decl-501"]
    assert sorted(lines) == [
        "offered: boom-501, declined",
        "offered: decl-501, declined",
    ]
    assert "secret" not in "\n".join(lines) and "zebra" not in "\n".join(lines)


def test_the_bar_keeps_a_low_score_out(fw, monkeypatch):
    router = fw.SkillRouter.__new__(fw.SkillRouter)
    router.declined = []
    offered = []
    monkeypatch.setattr(router, "_find_matches", lambda q: [("low", 0.6, 50)])
    monkeypatch.setattr(router, "_get_or_create_skill", lambda n: offered.append(n))
    assert router.route("q", min_confidence=0.8) is None and offered == []


def test_agent_v2_skills_first_has_the_bar():
    src = open(os.path.join(PKG, "api", "agent_v2.py"), encoding="utf-8").read()
    assert "min_confidence=TRIGGER_SCORE" in src


# --------------------------------------------------------- V1, creator --
def test_the_v1_router_uses_the_same_rules(fw, skills, monkeypatch):
    from raven_ai_agent.skills import router as v1

    r = v1.SkillRouter.__new__(v1.SkillRouter)
    r.skills = {s.name: s for s in skills.values()}
    called = []
    for s in r.skills.values():
        monkeypatch.setattr(
            s,
            "handle",
            lambda q, c=None, _n=s.name: called.append(_n) or {"handled": True},
        )
    assert r.route(OWNER) is None or called[-1] not in (
        "iot_motion",
        "iot_sensor_manager",
    )
    assert not r.can_handle("lots near expiry, detected yesterday")
    assert v1._score(skills["iot_motion"], "any motion in L1") > 0
    assert v1._score(skills["iot_motion"], "stock movements of item 0302") == 0


def test_skill_creator_declines_what_it_does_not_match(skills, monkeypatch):
    sc = skills["skill-creator"]
    made = MagicMock()
    monkeypatch.setattr(type(sc), "_create_skill", made)
    assert sc.handle("recreate skill demo") is None
    assert sc.can_handle("recreate skill demo") == (False, 0.0)
    assert not made.called
    from raven_ai_agent.skills.skill_creator import skill as mod

    assert "def can_handle" not in mod.SKILL_PY_TEMPLATE
    assert "def can_handle" not in open(mod.__file__, encoding="utf-8").read()


def test_the_v1_score_keeps_the_document_rule(fw):
    from raven_ai_agent.skills import router as v1

    class S(fw.SkillBase):
        name = "s-v1"
        triggers = ["stock", "movement"]
        patterns = ["kardex\\s+\\d+"]

        def handle(self, q, c=None):
            return None

    assert v1._score(S(), "stock of item 0302") == 0
    assert v1._score(S(), "stock movement of item 0302") == 20
    assert v1._score(S(), "kardex 12 of item 0302") == 20
    assert v1._score(S(), "movement today") == 10
