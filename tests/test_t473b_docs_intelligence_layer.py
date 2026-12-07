"""TASKS-473b point 3: the docs drop the intelligence layer's env flag.

Ruled: the intelligence layer is accepted as off, with no field. ``README.md``
and ``docs/AGENTIC_PATTERNS.md`` no longer describe an environment flag; they
say the layer is off and is switched on only by
``AI Agent Settings.intelligence_layer_enabled``, which the DocType does not
have. No code reads the old flag (TASKS-473 F.3).
"""

import json
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS = ["README.md", os.path.join("docs", "AGENTIC_PATTERNS.md")]
OLD_FLAG = "RAVEN_" + "INTELLIGENCE_LAYER"


def _read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


@pytest.mark.parametrize("rel", DOCS)
def test_the_doc_names_no_env_flag(rel):
    text = _read(rel)
    assert OLD_FLAG not in text
    assert "environ=" not in text.replace(" ", "")


@pytest.mark.parametrize("rel", DOCS)
def test_the_doc_says_the_layer_is_off_and_names_the_setting(rel):
    text = _read(rel)
    assert "intelligence_layer_enabled" in text
    assert "layer is off" in text or "layer is **off**" in text
    assert "No environment variable switches it on." in text


def test_no_file_outside_the_tests_names_the_flag():
    hits = []
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", "__pycache__")]
        if os.sep + "tests" in base or base.endswith("tests"):
            continue
        for name in files:
            if not name.endswith(
                (".py", ".md", ".json", ".js", ".txt", ".sh", ".cfg", ".toml")
            ):
                continue
            path = os.path.join(base, name)
            try:
                with open(path, encoding="utf-8") as f:
                    if OLD_FLAG in f.read():
                        hits.append(os.path.relpath(path, ROOT))
            except UnicodeDecodeError:
                continue
    assert hits == []


def test_the_doctype_has_no_intelligence_layer_field():
    path = os.path.join(
        ROOT,
        "raven_ai_agent",
        "raven_ai_agent",
        "doctype",
        "ai_agent_settings",
        "ai_agent_settings.json",
    )
    with open(path) as f:
        meta = json.load(f)
    names = [df["fieldname"] for df in meta["fields"]] + meta["field_order"]
    assert "intelligence_layer_enabled" not in names
