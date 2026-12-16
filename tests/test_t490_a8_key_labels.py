"""TASKS-490 A8: each provider's key, group id and model under a section
named for that provider, with labels that name it. Labels and layout only:
the data fields are the same fieldnames, types and options as before (the
only new fields are a Section Break and a Column Break)."""

import json
import os
import subprocess

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REL = "raven_ai_agent/raven_ai_agent/doctype/ai_agent_settings/ai_agent_settings.json"
PATH = os.path.join(os.path.dirname(HERE), REL)
LAYOUT = {"Section Break", "Column Break", "Tab Break"}

PROVIDER_FIELDS = {
    "OpenAI": ["openai_api_key", "model"],
    "DeepSeek": ["deepseek_api_key", "deepseek_model", "deepseek_use_reasoning"],
    "Claude": ["claude_api_key", "claude_model"],
    "MiniMax": ["minimax_api_key", "minimax_group_id", "minimax_model"],
}


def _doc():
    with open(PATH, encoding="utf-8") as f:
        return json.load(f)


def _section_of(doc):
    fields = {f["fieldname"]: f for f in doc["fields"]}
    out, current = {}, None
    for name in doc["field_order"]:
        f = fields[name]
        if f["fieldtype"] in ("Section Break", "Tab Break"):
            current = f.get("label")
        out[name] = current
    return out


@pytest.mark.parametrize("provider", sorted(PROVIDER_FIELDS))
def test_fields_sit_under_a_section_named_for_their_provider(provider):
    doc = _doc()
    sections = _section_of(doc)
    fields = {f["fieldname"]: f for f in doc["fields"]}
    for name in PROVIDER_FIELDS[provider]:
        assert provider in (sections[name] or ""), (name, sections[name])
        assert provider in fields[name]["label"], (name, fields[name]["label"])


def test_no_provider_field_in_the_generic_section():
    doc = _doc()
    sections = _section_of(doc)
    generic = {n for n, s in sections.items() if s == sections["default_provider"]}
    every = {n for names in PROVIDER_FIELDS.values() for n in names}
    assert not generic & every
    assert not any(p in (sections["default_provider"] or "") for p in PROVIDER_FIELDS)


@pytest.mark.parametrize(
    "name", ["openai_api_key", "deepseek_api_key", "claude_api_key", "minimax_api_key"]
)
def test_each_key_says_it_is_for_its_provider_only_in_both_languages(name):
    fields = {f["fieldname"]: f for f in _doc()["fields"]}
    d = fields[name]["description"]
    assert "Aquí va solo" in d
    # TASKS-490 review 8: the article agrees with the provider's name
    assert (
        d.startswith("Only an OpenAI key")
        if name == "openai_api_key"
        else "Only a " in d
    )


def test_no_article_before_a_vowel_in_any_description():
    import re

    bad = [
        (f["fieldname"], m.group(0))
        for f in _doc()["fields"]
        for m in re.finditer(r"\b[Aa] [AEIOUaeiou]\w*", f.get("description") or "")
        if not m.group(0).split()[1].lower().startswith(("one", "uni", "use", "usu"))
    ]
    assert bad == []


BASE_SHA = "440737fb"
SNAPSHOT = os.path.join(HERE, "t490_a8_base_fields.json")
# Fields added at this round by other items (A3, A5); A8 adds layout only.
# TASKS-530 adds the ai handle's reply bot (a later round, not layout).
OTHER_ITEMS = {"crm_hooks_enabled", "provider_retries", "ai_reply_bot"}


def _snapshot():
    """The settings JSON at 440737fb, as committed next to this test."""
    with open(SNAPSHOT, encoding="utf-8") as f:
        return json.load(f)


def _git_base():
    """The same file read with ``git show 440737fb:...``; None without git."""
    root = os.path.dirname(HERE)
    try:
        raw = subprocess.run(
            ["git", "-C", root, "show", f"{BASE_SHA}:{REL}"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        return json.loads(raw)
    except Exception:
        return None


def test_the_snapshot_is_the_base_file():
    """Where git can read 440737fb, the committed snapshot is that file."""
    base = _git_base()
    snap = _snapshot()
    assert snap["source"].startswith(BASE_SHA + ":")
    if base is not None:
        assert snap["fields"] == base["fields"]
        assert snap["field_order"] == base["field_order"]


def test_labels_and_layout_only():
    base = _snapshot()
    now = _doc()

    def data(doc):
        return {
            f["fieldname"]: {
                k: v for k, v in f.items() if k not in ("label", "description")
            }
            for f in doc["fields"]
            if f["fieldtype"] not in LAYOUT and f["fieldname"] not in OTHER_ITEMS
        }

    assert data(now) == data(base)
    names_now = {f["fieldname"] for f in now["fields"]}
    names_base = {f["fieldname"] for f in base["fields"]}
    assert names_now - names_base == {"sb_openai", "cb_openai"} | OTHER_ITEMS
    assert not names_base - names_now
    assert now["modified"] > base["modified"]
    assert now["field_order"] == [f["fieldname"] for f in now["fields"]]
