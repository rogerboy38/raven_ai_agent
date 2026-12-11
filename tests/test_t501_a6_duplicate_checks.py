"""TASKS-501 A6 (VM3 note 3): the duplicate BOM permission checks are each
pinned in their own layer.

VM3's mutants that survived the TASKS-493 tests: the packaging Item check
removed from the REST entry ``create_bom_for_batch``, and the named template
check removed from the checked agent's ``create_bom_from_tds``. Each layer
was backed by the same check in the other, so the behaviour did not change
and no test saw the removal. Here each layer runs with the other one taken
out (the REST entry with its body stubbed, the checked agent called
directly with its parent's method stubbed): the check of that layer alone
must refuse, and nothing below it runs.

Same fake Frappe as ``test_t493_a2_bom_doc_checks.py``; DB-free.
"""

import json
from unittest.mock import MagicMock

import pytest

from test_t493_a2_bom_doc_checks import fk  # noqa: F401

PKG_HIDDEN = json.dumps({"primary_packaging": "ITEM-HIDDEN"})


def _bc():
    from raven_ai_agent.agents import bom_creator_agent as bc

    return bc


def test_rest_create_bom_for_batch_checks_the_packaging_item_itself(fk, monkeypatch):  # noqa: F811
    bc = _bc()
    body = MagicMock(name="create_bom_for_batch_internal")
    monkeypatch.setattr(bc, "create_bom_for_batch_internal", body)
    with pytest.raises(fk.PermissionError):
        bc.create_bom_for_batch("BATCH-OK", PKG_HIDDEN)
    assert not body.called
    bc.create_bom_for_batch("BATCH-OK", json.dumps({"primary_packaging": "ITEM-OK"}))
    assert body.call_count == 1


def test_checked_agent_create_bom_for_batch_checks_the_packaging_item_itself(
    fk,  # noqa: F811
    monkeypatch,
):
    bc = _bc()
    parent = MagicMock(name="BOMCreatorAgent.create_bom_for_batch")
    monkeypatch.setattr(bc.BOMCreatorAgent, "create_bom_for_batch", parent)
    agent = bc._CheckedBOMCreatorAgent()
    with pytest.raises(fk.PermissionError):
        agent.create_bom_for_batch("BATCH-OK", {"primary_packaging": "ITEM-HIDDEN"})
    assert not parent.called
    agent.create_bom_for_batch("BATCH-OK", {"primary_packaging": "ITEM-OK"})
    assert parent.call_count == 1


def test_checked_agent_create_bom_from_tds_checks_the_named_template_itself(
    fk,  # noqa: F811
    monkeypatch,
):
    bc = _bc()
    parent = MagicMock(name="BOMCreatorAgent.create_bom_from_tds")
    monkeypatch.setattr(bc.BOMCreatorAgent, "create_bom_from_tds", parent)
    agent = bc._CheckedBOMCreatorAgent()
    with pytest.raises(fk.PermissionError):
        agent.create_bom_from_tds("TDS-OK", "BC-HIDDEN")
    assert not parent.called
    agent.create_bom_from_tds("TDS-OK", "BC-OK")
    assert parent.call_count == 1


def test_rest_create_bom_from_tds_checks_the_named_template_itself(fk, monkeypatch):  # noqa: F811
    bc = _bc()
    agent_method = MagicMock(name="_CheckedBOMCreatorAgent.create_bom_from_tds")
    monkeypatch.setattr(bc._CheckedBOMCreatorAgent, "create_bom_from_tds", agent_method)
    with pytest.raises(fk.PermissionError):
        bc.create_bom_from_tds("TDS-OK", "BC-HIDDEN")
    assert not agent_method.called
    bc.create_bom_from_tds("TDS-OK", "BC-OK")
    assert agent_method.call_count == 1
