"""TASKS-475c ruling 3: every whitelisted function of the app is locked.

- ``api.webhook.git_pull`` and ``api.deploy.deploy_raven`` are no longer
  web-callable (no ``@frappe.whitelist``): command line only.
- The migration fixer's APIs, ``utils.bom_migration.import_bom`` and the bug
  reporter's two setup calls require System Manager; so do (TASKS-475d
  ruling 1) ``api_force_fix_bom``, ``git_status``, ``api_clear_cache`` and
  the bug ``acknowledge`` (``agent_role.require_system_manager``; AI Agent
  User alone is refused).
- TASKS-475d ruling (a): the two invoice fixers (``fix_invoice_debit_to``,
  ``repost_invoice_gl``) are a third class: System Manager OR Accounts
  Manager (``agent_role.require_system_or_accounts_manager``; AI Agent User
  alone is refused).
- Every other non-guest whitelisted function requires AI Agent User or
  System Manager (``agent_role.require_agent_role``; consolidation keeps its
  475b ``consolidation_scope``, which checks the role first).
- The check is the first statement (after the docstring), before any read.
- Guest endpoints (``allow_guest=True``) are unchanged: no role check.
- Where the app's own Python calls a whitelisted function (the chat hook,
  document hooks, scheduled jobs, the chat skills), it calls a plain
  ``<name>_internal`` without the check, so only the web call is gated.

``TABLE`` below is the declared class of every whitelisted function. The
walker (``TestWalker``) reads the source of the whole package with ``ast``
and fails when a whitelisted function is missing from the table, is in the
table but gone, does not start with the check of its class, or when a guest
endpoint carries a role check. A new API added later without a check, or
without a line in the table, goes red here.

``TestRefusalComesFirst`` runs every non-guest entry for real: it imports the
module under a recording ``frappe`` (every attribute read is logged), calls
the function as a caller without the role, and requires the 403 with the
bilingual sentence and no ``frappe`` read other than the role lookup and
the refusal itself. The recording ``frappe.whitelist`` also gives the set of
functions Frappe would register, compared with the table.

DB-free (tests/conftest.py mocks frappe). No test reaches a network or a
provider: the refusal comes before any body runs, and the few bodies that
run are fed stubs.
"""

import ast
import inspect
import importlib
import os
import re
import sys
import types
from collections import Counter
from unittest.mock import MagicMock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "raven_ai_agent")
ROLE = "AI Agent User"
SM = "System Manager"

AGENT, SMGR, GUEST = "agent", "sm", "guest"
ACCT = "sm_or_accounts"  # TASKS-475d ruling (a)
AM = "Accounts Manager"

# module:function -> class. The reply's table.
TABLE = {
    "raven_ai_agent.agents.bom_creator_agent:create_bom_for_batch": AGENT,
    "raven_ai_agent.agents.bom_creator_agent:create_bom_from_tds": AGENT,
    "raven_ai_agent.agents.bom_creator_agent:create_bom_from_template": AGENT,
    "raven_ai_agent.agents.bom_creator_agent:handle_bom_request": AGENT,
    "raven_ai_agent.agents.bom_creator_agent:submit_bom_creator": AGENT,
    "raven_ai_agent.agents.bom_creator_agent:validate_bom_creator": AGENT,
    "raven_ai_agent.api.account_utils:discover_customer_account": AGENT,
    "raven_ai_agent.api.account_utils:fix_invoice_debit_to": ACCT,  # TASKS-475d ruling (a)
    "raven_ai_agent.api.account_utils:repost_invoice_gl": ACCT,  # TASKS-475d ruling (a)
    "raven_ai_agent.api.agent:process_message": AGENT,
    "raven_ai_agent.api.agent_v2:get_available_providers": AGENT,
    "raven_ai_agent.api.agent_v2:get_available_skills": AGENT,
    "raven_ai_agent.api.agent_v2:process_message_v2": AGENT,
    "raven_ai_agent.api.agent_v2:route_to_skill": AGENT,
    "raven_ai_agent.api.alexa_to_raven:alexa_to_raven": AGENT,
    "raven_ai_agent.api.batch_sync:batch_sync_so": AGENT,
    "raven_ai_agent.api.batch_sync:single_sync_so": AGENT,
    "raven_ai_agent.api.bom_fixer:api_check_and_fix_item": AGENT,
    "raven_ai_agent.api.bom_fixer:api_fix_multiple_items": AGENT,
    "raven_ai_agent.api.bom_fixer:api_force_fix_bom": SMGR,  # TASKS-475d ruling 1
    "raven_ai_agent.api.bom_helpers:create_work_order_from_bom": AGENT,
    "raven_ai_agent.api.bom_helpers:diagnose_and_fix_work_order": AGENT,
    "raven_ai_agent.api.bom_helpers:validate_and_fix_bom": AGENT,
    "raven_ai_agent.api.cache_layer:api_cache_stats": AGENT,
    "raven_ai_agent.api.cache_layer:api_clear_cache": SMGR,  # TASKS-475d ruling 1
    "raven_ai_agent.api.channel_utils:diagnose_realtime_connection": AGENT,
    "raven_ai_agent.api.channel_utils:get_all_non_dm_channels": AGENT,
    "raven_ai_agent.api.channel_utils:get_channels_for_bot": AGENT,
    "raven_ai_agent.api.channel_utils:get_environment_info": AGENT,
    "raven_ai_agent.api.channel_utils:get_realtime_config": AGENT,
    "raven_ai_agent.api.consolidation_agent:consolidate_all_users": AGENT,
    "raven_ai_agent.api.document_reports:get_document_summary": AGENT,
    "raven_ai_agent.api.document_reports:get_missing_documents_report": AGENT,
    "raven_ai_agent.api.enhanced_search:enhanced_search": AGENT,
    "raven_ai_agent.api.enhanced_search:semantic_search_api": AGENT,
    "raven_ai_agent.api.intent_resolver:resolve_intent_message": AGENT,
    "raven_ai_agent.api.openai_webhook:handler": GUEST,
    "raven_ai_agent.api.po_extractor:extract_po_from_attachment": AGENT,
    "raven_ai_agent.api.po_extractor:manual_extract": AGENT,
    "raven_ai_agent.api.po_extractor:validate_po_against_so": AGENT,
    "raven_ai_agent.api.queue_handlers:api_task_status": AGENT,
    "raven_ai_agent.api.raven_v2_functions:complete_workflow_to_invoice": AGENT,
    "raven_ai_agent.api.raven_v2_functions:execute_workflow": AGENT,
    "raven_ai_agent.api.raven_v2_functions:get_document_details": AGENT,
    "raven_ai_agent.api.raven_v2_functions:get_recent_documents": AGENT,
    "raven_ai_agent.api.raven_v2_functions:list_functions": AGENT,
    "raven_ai_agent.api.raven_v2_functions:resolve_tds_bom": AGENT,
    "raven_ai_agent.api.raven_v2_functions:search_memories": AGENT,
    "raven_ai_agent.api.raven_v2_functions:store_memory": AGENT,
    "raven_ai_agent.api.raven_v2_functions:submit_bom_creator": AGENT,
    "raven_ai_agent.api.raven_webhook_handler:handle": GUEST,
    "raven_ai_agent.api.raven_webhook_handler:handle_webhook": GUEST,
    "raven_ai_agent.api.sales_invoice_upload:upload_pedimento": AGENT,
    "raven_ai_agent.api.sales_order_upload:upload_customer_po": AGENT,
    "raven_ai_agent.api.sales_order_webhook:handler": GUEST,
    "raven_ai_agent.api.tds_resolver:api_create_work_order_from_tds": AGENT,
    "raven_ai_agent.api.tds_resolver:api_create_work_orders_from_so_with_tds": AGENT,
    "raven_ai_agent.api.tds_resolver:api_resolve_tds_bom": AGENT,
    "raven_ai_agent.api.webhook:git_status": SMGR,  # TASKS-475d ruling 1
    "raven_ai_agent.api.webhook:ping": AGENT,
    "raven_ai_agent.api.weight_api:get_device_config": AGENT,
    "raven_ai_agent.api.weight_api:get_weight_history": AGENT,
    "raven_ai_agent.api.weight_api:submit_weight_reading": AGENT,
    "raven_ai_agent.api.weight_api:validate_barrel_serial": AGENT,
    "raven_ai_agent.api.workflows:api_batch_migrate": AGENT,
    "raven_ai_agent.api.workflows:api_complete_workflow": AGENT,
    "raven_ai_agent.api.workflows:api_create_work_order": AGENT,
    "raven_ai_agent.api.workflows:api_diagnose_work_order": AGENT,
    "raven_ai_agent.api.workflows:api_validate_bom": AGENT,
    "raven_ai_agent.bug_reporter.setup:bootstrap_forks": SMGR,
    "raven_ai_agent.bug_reporter.setup:sync_forks_from_prod_state": SMGR,
    "raven_ai_agent.raven_ai_agent.api:get_device_status": AGENT,
    "raven_ai_agent.raven_ai_agent.api:get_latest_readings": AGENT,
    "raven_ai_agent.raven_ai_agent.api:submit_batch_readings": AGENT,
    "raven_ai_agent.raven_ai_agent.api:submit_sensor_reading": AGENT,
    "raven_ai_agent.raven_ai_agent.doctype.raven_agent_bug.raven_agent_bug:acknowledge": SMGR,  # TASKS-475d ruling 1
    "raven_ai_agent.skills.crm_agent.tools.activities:add_note": AGENT,
    "raven_ai_agent.skills.crm_agent.tools.activities:create_todo": AGENT,
    "raven_ai_agent.skills.crm_agent.tools.activities:schedule_event": AGENT,
    "raven_ai_agent.skills.crm_agent.tools.communications:log_communication": AGENT,
    "raven_ai_agent.skills.crm_agent.tools.communications:send_email": AGENT,
    "raven_ai_agent.skills.crm_agent.tools.contacts:enrich_contact": AGENT,
    "raven_ai_agent.skills.crm_agent.tools.contacts:find_duplicates": AGENT,
    "raven_ai_agent.skills.crm_agent.tools.contacts:find_or_create_contact": AGENT,
    "raven_ai_agent.skills.crm_agent.tools.leads:convert_lead_to_opportunity": AGENT,
    "raven_ai_agent.skills.crm_agent.tools.leads:create_lead": AGENT,
    "raven_ai_agent.skills.crm_agent.tools.leads:list_leads": AGENT,
    "raven_ai_agent.skills.crm_agent.tools.leads:qualify_lead": AGENT,
    "raven_ai_agent.skills.crm_agent.tools.leads:update_lead": AGENT,
    "raven_ai_agent.skills.crm_agent.tools.opportunities:create_opportunity": AGENT,
    "raven_ai_agent.skills.crm_agent.tools.opportunities:forecast": AGENT,
    "raven_ai_agent.skills.crm_agent.tools.opportunities:list_open_opportunities": AGENT,
    "raven_ai_agent.skills.crm_agent.tools.opportunities:move_stage": AGENT,
    "raven_ai_agent.skills.crm_agent.tools.opportunities:set_amount": AGENT,
    "raven_ai_agent.skills.migration_fixer.api:apply_fix": SMGR,
    "raven_ai_agent.skills.migration_fixer.api:bulk_apply": SMGR,
    "raven_ai_agent.skills.migration_fixer.api:bulk_preview": SMGR,
    "raven_ai_agent.skills.migration_fixer.api:compare_folio": SMGR,
    "raven_ai_agent.skills.migration_fixer.api:get_foxpro_data": SMGR,
    "raven_ai_agent.skills.migration_fixer.api:get_migration_report": SMGR,
    "raven_ai_agent.skills.migration_fixer.api:preview_fix": SMGR,
    "raven_ai_agent.skills.migration_fixer.api:scan_folios": SMGR,
    "raven_ai_agent.skills.migration_fixer.api:validate_folio": SMGR,
    "raven_ai_agent.utils.bom_migration:export_bom": AGENT,
    "raven_ai_agent.utils.bom_migration:import_bom": SMGR,
    "raven_ai_agent.utils.cost_monitor:get_current_usage": AGENT,
    "raven_ai_agent.utils.cost_monitor:get_model_pricing": AGENT,
    "raven_ai_agent.utils.cost_monitor:get_usage_report": AGENT,
    "raven_ai_agent.utils.vector_store:backfill_embeddings": AGENT,
    "raven_ai_agent.utils.vector_store:find_duplicate_memories": AGENT,
    "raven_ai_agent.utils.vector_store:store_with_embedding": AGENT,
    "raven_ai_agent.utils.vector_store:vector_search": AGENT,
}
# The Sales Order webhook module defined ``handler`` twice (the second
# shadowed the first); TASKS-475e ruling 2 deleted the shadowed one, so no
# whitelisted function is defined twice any more.
DEFINED_TWICE = {}

# Command line only: plain functions, not whitelisted.
CLI_ONLY = {
    "raven_ai_agent.api.webhook:git_pull",
    "raven_ai_agent.api.deploy:deploy_raven",
}

# The 475b consolidation entry checks through consolidation_scope (which
# calls require_agent_role first).
SCOPE_CHECK = {"raven_ai_agent.api.consolidation_agent:consolidate_all_users"}

# Splits: whitelisted entry -> plain inner function, and the internal
# callers that must use the inner one (file, text that must be there).
SPLITS = {
    "raven_ai_agent.api.agent:handle_raven_message": [
        ("hooks.py", '"raven_ai_agent.api.agent.handle_raven_message_internal"'),
    ],
    "raven_ai_agent.skills.crm_agent.tools.leads:create_lead": [
        ("skills/crm_agent/skill.py", "leads.create_lead_internal(**parsed)"),
        (
            "skills/crm_agent/agents/meeting_capturer.py",
            "import create_lead_internal as create_lead",
        ),
    ],
    "raven_ai_agent.skills.crm_agent.tools.leads:update_lead": [
        (
            "skills/crm_agent/agents/lead_enricher.py",
            "import update_lead_internal as update_lead",
        ),
        (
            "skills/crm_agent/tools/leads.py",
            "return update_lead_internal(name=name, qualification_status",
        ),
    ],
    "raven_ai_agent.skills.crm_agent.tools.opportunities:create_opportunity": [
        (
            "skills/crm_agent/skill.py",
            "opportunities.create_opportunity_internal(**parsed)",
        ),
    ],
    "raven_ai_agent.skills.crm_agent.tools.opportunities:move_stage": [
        ("skills/crm_agent/skill.py", "opportunities.move_stage_internal(name=opp_id"),
        (
            "skills/crm_agent/agents/opportunity_mover.py",
            "import move_stage_internal as move_stage",
        ),
    ],
    "raven_ai_agent.skills.crm_agent.tools.opportunities:list_open_opportunities": [
        (
            "skills/crm_agent/skill.py",
            "opportunities.list_open_opportunities_internal(limit=20)",
        ),
    ],
    "raven_ai_agent.skills.migration_fixer.api:compare_folio": [
        ("skills/migration_fixer/api.py", "result = compare_folio_internal(folio)"),
        (
            "skills/migration_fixer/skill.py",
            "import compare_folio_internal as compare_folio",
        ),
    ],
    "raven_ai_agent.skills.migration_fixer.api:get_migration_report": [
        (
            "skills/migration_fixer/api.py",
            "return get_migration_report_internal(year=year)",
        ),
    ],
    "raven_ai_agent.api.bom_helpers:validate_and_fix_bom": [
        (
            "agents/task_validator.py",
            "import validate_and_fix_bom_internal as validate_and_fix_bom",
        ),
    ],
    "raven_ai_agent.agents.bom_creator_agent:submit_bom_creator": [
        (
            "api/command_router.py",
            "import submit_bom_creator_internal as submit_bom_creator",
        ),
    ],
    "raven_ai_agent.agents.bom_creator_agent:create_bom_for_batch": [
        (
            "api/command_router.py",
            "import create_bom_for_batch_internal as create_bom_for_batch",
        ),
    ],
}

CHECK_OF = {
    AGENT: "require_agent_role",
    SMGR: "require_system_manager",
    ACCT: "require_system_or_accounts_manager",
}


# ----------------------------------------------------------------- walker --
def _production_files():
    for dp, dn, fn in os.walk(PKG):
        dn[:] = [d for d in dn if d not in ("tests", "__pycache__")]
        for f in sorted(fn):
            if f.endswith(".py") and not f.startswith("test_"):
                yield os.path.join(dp, f)


def _module_of(path):
    return os.path.relpath(path, ROOT)[:-3].replace(os.sep, ".")


def _is_whitelist(dec):
    node = dec.func if isinstance(dec, ast.Call) else dec
    name = node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", None)
    return name == "whitelist"


def _allow_guest(dec):
    if not isinstance(dec, ast.Call):
        return False
    for kw in dec.keywords:
        if kw.arg == "allow_guest":
            return isinstance(kw.value, ast.Constant) and kw.value.value is True
    return False


def _body_after_docstring(fn):
    body = list(fn.body)
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    return body


def _agent_role_call(stmt):
    """The helper name when ``stmt`` is ``agent_role.<helper>(...)`` (as an
    expression, or assigned), else None."""
    value = stmt.value if isinstance(stmt, (ast.Expr, ast.Assign)) else None
    if not isinstance(value, ast.Call):
        return None
    f = value.func
    if (
        isinstance(f, ast.Attribute)
        and isinstance(f.value, ast.Name)
        and f.value.id == "agent_role"
    ):
        return f.attr
    return None


def _calls_agent_role(fn):
    for node in ast.walk(fn):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "agent_role"
            and node.func.attr.startswith(("require_", "consolidation_scope"))
        ):
            return True
    return False


def _imports_agent_role_at_module_level(tree):
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "raven_ai_agent.api":
            if any(a.name == "agent_role" and a.asname is None for a in node.names):
                return True
    return False


def _binds_agent_role_locally(fn):
    names = [a.arg for a in fn.args.args + fn.args.kwonlyargs]
    for node in ast.walk(fn):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.append(node.id)
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names += [a.asname or a.name.split(".")[0] for a in node.names]
    return "agent_role" in names


def _walk():
    """Every whitelisted function: (key, guest, fn node, module tree)."""
    found = []
    for path in _production_files():
        tree = ast.parse(open(path, encoding="utf-8").read())
        mod = _module_of(path)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            decs = [d for d in node.decorator_list if _is_whitelist(d)]
            if decs:
                found.append((f"{mod}:{node.name}", _allow_guest(decs[0]), node, tree))
    return found


def _all_defs():
    defs = {}
    for path in _production_files():
        tree = ast.parse(open(path, encoding="utf-8").read())
        mod = _module_of(path)
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                defs.setdefault(f"{mod}:{node.name}", []).append(node)
    return defs


class TestWalker:
    def test_the_walker_sees_the_whole_package(self):
        found = _walk()
        # 113 whitelisted functions (118 at 6836913c, minus git_pull and
        # deploy_raven, minus handle_sales_order_webhook: TASKS-475d ruling
        # (b), minus the shadowed first sales_order_webhook.handler:
        # TASKS-475e ruling 2, minus create_installation_project: TASKS-475e
        # ruling 3), each defined once. TASKS-511 F1: minus
        # handle_raven_message (112).
        assert len(found) == 112
        assert len({k for k, *_ in found}) == 112

    def test_every_whitelisted_function_is_declared_and_every_declared_one_exists(self):
        counts = Counter(k for k, *_ in _walk())
        undeclared = sorted(set(counts) - set(TABLE))
        gone = sorted(set(TABLE) - set(counts))
        assert undeclared == [], f"whitelisted but not in TABLE: {undeclared}"
        assert gone == [], f"in TABLE but not whitelisted: {gone}"
        for key, n in counts.items():
            assert n == DEFINED_TWICE.get(key, 1), key

    def test_guest_flag_matches_the_table(self):
        for key, guest, *_ in _walk():
            assert guest == (TABLE[key] == GUEST), key

    def test_every_non_guest_function_starts_with_the_check_of_its_class(self):
        bad = []
        for key, guest, fn, tree in _walk():
            cls = TABLE.get(key)
            if guest or cls == GUEST:
                continue
            body = _body_after_docstring(fn)
            helper = _agent_role_call(body[0]) if body else None
            want = CHECK_OF[cls]
            if key in SCOPE_CHECK:
                ok = helper == "consolidation_scope" and isinstance(body[0], ast.Assign)
            else:
                ok = helper == want and isinstance(body[0], ast.Expr)
            if not ok:
                bad.append((key, want, ast.unparse(body[0])[:80] if body else None))
            elif not _imports_agent_role_at_module_level(tree):
                bad.append((key, "module-level import of agent_role", None))
            elif _binds_agent_role_locally(fn):
                bad.append((key, "agent_role rebound in the function", None))
        assert bad == []

    def test_no_guest_endpoint_checks_a_role(self):
        for key, guest, fn, _ in _walk():
            if guest:
                assert not _calls_agent_role(fn), key

    def test_cli_only_functions_are_plain_functions(self):
        defs = _all_defs()
        walked = {k for k, *_ in _walk()}
        for key in CLI_ONLY:
            assert key in defs, key
            [fn] = defs[key]
            assert fn.decorator_list == [], key
            assert key not in walked and key not in TABLE

    def test_no_override_of_whitelisted_methods_in_hooks(self):
        src = open(os.path.join(PKG, "hooks.py"), encoding="utf-8").read()
        tree = ast.parse(src)
        names = {
            t.id
            for n in tree.body
            if isinstance(n, ast.Assign)
            for t in n.targets
            if isinstance(t, ast.Name)
        }
        assert "override_whitelisted_methods" not in names

    def test_no_hook_or_job_targets_a_checked_function(self):
        """Every dotted path the app hands to Frappe (hooks.py strings and
        ``frappe.enqueue("...")`` in the code) names no checked whitelisted
        function: those run as the user who triggered them."""
        checked = {
            k.replace(":", ".") for k, c in TABLE.items() if c in (AGENT, SMGR, ACCT)
        }
        paths = []
        for path in list(_production_files()):
            src = open(path, encoding="utf-8").read()
            paths += re.findall(r"[\"'](raven_ai_agent(?:\.\w+)+)[\"']", src)
        hit = sorted({p for p in paths if p in checked})
        assert hit == []
        hooks = open(os.path.join(PKG, "hooks.py"), encoding="utf-8").read()
        assert '"raven_ai_agent.api.agent.handle_raven_message_internal"' in hooks


class TestSplits:
    def test_each_split_has_a_plain_inner_function_without_a_check(self):
        defs = _all_defs()
        walked = {k for k, *_ in _walk()}
        for entry in SPLITS:
            inner = entry + "_internal"
            assert inner in defs, inner
            [fn] = defs[inner]
            assert fn.decorator_list == [], inner
            assert inner not in walked
            assert not _calls_agent_role(fn), f"{inner} checks a role"
            # the entry checks, then hands over to the inner function
            # (TASKS-490 A9, VM3 479 m2: a document check may follow the
            # role check; every statement before the return is an
            # agent_role check)
            [entry_fn] = [n for n in defs[entry]]
            body = _body_after_docstring(entry_fn)
            # TASKS-501 A3: a CRM tool then reads both switches and answers
            # the off sentence (``off = ai_settings.crm_switched_off()`` and
            # ``if off: return off``) before handing over
            body = [
                stmt
                for stmt in body
                if not ast.unparse(stmt).startswith(
                    ("off = ai_settings.crm_switched_off()", "if off:\n    return off")
                )
            ]
            assert len(body) >= 2, entry
            for stmt in body[:-1]:
                assert isinstance(stmt, ast.Expr), entry
                assert ast.unparse(stmt).startswith("agent_role.require_"), entry
            assert isinstance(body[-1], ast.Return)
            call = body[-1].value
            assert isinstance(call, ast.Call) and getattr(call.func, "id", None) == (
                entry.split(":")[1] + "_internal"
            ), entry

    @pytest.mark.parametrize("entry", sorted(SPLITS))
    def test_internal_callers_use_the_inner_function(self, entry):
        for rel, text in SPLITS[entry]:
            src = open(os.path.join(PKG, rel), encoding="utf-8").read()
            assert text in src, (entry, rel)

    def test_no_production_code_imports_or_calls_a_split_entry(self):
        """Besides its own definition and the whitelisted wrappers that are
        themselves checked, nothing in the app names a split entry."""
        allowed = {
            # whitelisted wrappers of the same class (checked themselves)
            ("api/workflows.py", "validate_and_fix_bom"),
            ("api/raven_v2_functions.py", "submit_bom_creator"),
            # the package re-exports its API module's names
            ("skills/migration_fixer/__init__.py", "compare_folio"),
            ("skills/migration_fixer/__init__.py", "get_migration_report"),
        }
        bad = []
        for path in _production_files():
            rel = os.path.relpath(path, PKG)
            src = open(path, encoding="utf-8").read()
            for entry in SPLITS:
                mod, name = entry.split(":")
                if (rel, name) in allowed or path.endswith(
                    mod.replace(".", os.sep)[len("raven_ai_agent") + 1 :] + ".py"
                ):
                    continue
                last = mod.split(".")[-1]
                pats = [
                    rf"import\s+{name}\b(?!_internal)",
                    rf"import\s*\([^)]*\b{name}\b(?!_internal)",
                    rf"\b{last}\.{name}\(",
                    rf"[\"']{re.escape(mod)}\.{name}[\"']",
                ]
                for p in pats:
                    if re.search(p, src):
                        bad.append((rel, entry, p))
        assert bad == []


# ------------------------------------------------------ the check, for real --
def _permission_error():
    import frappe

    return frappe.PermissionError


_PermissionError = _permission_error()  # the conftest mock's real class (403)


def _recording_frappe(roles, user="caller@x.invalid"):
    """A ``frappe`` module that logs every attribute read; ``whitelist``
    records the functions Frappe would register."""
    import frappe as base  # the conftest mock

    reads = []
    registered = []

    def whitelist(fn=None, **kw):
        def register(f):
            registered.append(
                (f.__module__, f.__qualname__, bool(kw.get("allow_guest")))
            )
            return f

        return register(fn) if fn is not None else register

    def get_roles(username=None):
        return list(roles)

    overrides = {
        "whitelist": whitelist,
        "get_roles": get_roles,
        "session": types.SimpleNamespace(user=user),
        "msgprint": MagicMock(name="msgprint"),
    }

    class Recording(types.ModuleType):
        def __getattr__(self, name):
            if name.startswith("__"):
                return getattr(base, name)
            reads.append(name)
            if name in overrides:
                return overrides[name]
            return getattr(base, name)

    rec = Recording("frappe")
    rec.exceptions = base.exceptions
    return rec, reads, registered


def _redis_cache(*a, **kw):
    if len(a) == 1 and callable(a[0]) and not kw:
        return a[0]
    return lambda f: f


def _import_fresh(monkeypatch, rec, module):
    for k in list(sys.modules):
        if k.startswith("raven_ai_agent"):
            monkeypatch.delitem(sys.modules, k)
    monkeypatch.setitem(sys.modules, "frappe", rec)
    # names a few modules import that the conftest mock lacks
    utils = sys.modules["frappe.utils"]
    for name in ("now", "get_datetime"):
        monkeypatch.setattr(utils, name, MagicMock(name=name), raising=False)
    caching = types.ModuleType("frappe.utils.caching")
    caching.redis_cache = _redis_cache
    monkeypatch.setitem(sys.modules, "frappe.utils.caching", caching)
    if module == "raven_ai_agent.api.alexa_to_raven" or module == MODULES_FIRST:
        # api/alexa_to_raven.py imports post_message_to_channel, which
        # api/channel_utils.py does not define (the module cannot be imported
        # on a site either; reported). A stub lets the check be exercised.
        cu = importlib.import_module("raven_ai_agent.api.channel_utils")
        monkeypatch.setattr(cu, "post_message_to_channel", MagicMock(), raising=False)
    return importlib.import_module(module)


def _dummy_args(fn):
    args = []
    for p in inspect.signature(fn).parameters.values():
        if (
            p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
            and p.default is p.empty
        ):
            args.append("x")
    return args


MODULES_FIRST = None  # set below
NON_GUEST = sorted(k for k, c in TABLE.items() if c != GUEST)
MODULES = sorted({k.split(":")[0] for k in TABLE} | {k.split(":")[0] for k in CLI_ONLY})
MODULES_FIRST = MODULES[0]
ALLOWED_READS = {"get_roles", "msgprint", "PermissionError"}


def _expected_refusal(agent_role, key):
    return {
        AGENT: agent_role.ROLE_REFUSAL,
        SMGR: agent_role.SYSTEM_MANAGER_REFUSAL,
        ACCT: agent_role.ACCOUNTS_REFUSAL,
    }[TABLE[key]]


class TestRefusalComesFirst:
    @pytest.mark.parametrize("key", NON_GUEST)
    def test_a_caller_without_the_role_gets_403_before_any_read(self, monkeypatch, key):
        rec, reads, _ = _recording_frappe(roles=["Employee"])
        mod_name, fn_name = key.split(":")
        mod = _import_fresh(monkeypatch, rec, mod_name)
        fn = getattr(mod, fn_name)
        from raven_ai_agent.api import agent_role

        expected = _expected_refusal(agent_role, key)
        del reads[:]
        with pytest.raises(_PermissionError) as exc:
            fn(*_dummy_args(fn))
        assert str(exc.value) == expected
        assert set(reads) <= ALLOWED_READS, (key, reads)
        assert reads[0] == "get_roles", (key, reads)

    @pytest.mark.parametrize(
        "key", sorted(k for k, c in TABLE.items() if c in (SMGR, ACCT))
    )
    def test_ai_agent_user_alone_is_refused_by_the_system_manager_class(
        self, monkeypatch, key
    ):
        rec, reads, _ = _recording_frappe(roles=[ROLE])
        mod_name, fn_name = key.split(":")
        mod = _import_fresh(monkeypatch, rec, mod_name)
        fn = getattr(mod, fn_name)
        from raven_ai_agent.api import agent_role

        del reads[:]
        with pytest.raises(_PermissionError) as exc:
            fn(*_dummy_args(fn))
        assert str(exc.value) == _expected_refusal(agent_role, key)
        assert set(reads) <= ALLOWED_READS, (key, reads)

    def test_frappe_registers_exactly_the_table(self, monkeypatch):
        """The functions ``frappe.whitelist`` receives when every module is
        imported: the table, and neither CLI-only function."""
        rec, _, registered = _recording_frappe(roles=[])
        _import_fresh(monkeypatch, rec, MODULES[0])
        for m in MODULES:  # each module imported (and registered) once
            importlib.import_module(m)
        got = Counter(f"{m}:{q}" for m, q, _ in registered)
        want = Counter({k: DEFINED_TWICE.get(k, 1) for k in TABLE})
        assert got == want
        for m, q, guest in registered:
            assert guest == (TABLE[f"{m}:{q}"] == GUEST)
        for key in CLI_ONLY:
            assert key not in got

    def test_the_cli_only_functions_still_run_as_plain_functions(self, monkeypatch):
        rec, _, _ = _recording_frappe(roles=[])
        webhook = _import_fresh(monkeypatch, rec, "raven_ai_agent.api.webhook")
        # an app other than raven_ai_agent is refused before any git command
        out = webhook.git_pull(app_name="other_app")
        assert out["success"] is False and "not allowed" in out["error"]
        deploy = _import_fresh(monkeypatch, rec, "raven_ai_agent.api.deploy")
        assert callable(deploy.deploy_raven)


class TestRoleHoldersPass:
    def test_ping_answers_an_ai_agent_user(self, monkeypatch):
        rec, _, _ = _recording_frappe(roles=[ROLE])
        webhook = _import_fresh(monkeypatch, rec, "raven_ai_agent.api.webhook")
        assert webhook.ping()["message"] == "pong"

    def test_ping_answers_a_system_manager(self, monkeypatch):
        rec, _, _ = _recording_frappe(roles=[SM])
        webhook = _import_fresh(monkeypatch, rec, "raven_ai_agent.api.webhook")
        assert webhook.ping()["message"] == "pong"

    def test_a_system_manager_reaches_the_migration_fixer(self, monkeypatch):
        rec, _, _ = _recording_frappe(roles=[SM])
        api = _import_fresh(
            monkeypatch, rec, "raven_ai_agent.skills.migration_fixer.api"
        )
        fixer = MagicMock()
        fixer.load_foxpro_json.return_value = {"folio": "00752"}
        monkeypatch.setattr(api, "MigrationFixer", lambda: fixer)
        assert api.get_foxpro_data("00752") == {"folio": "00752"}

    def test_an_ai_agent_user_reaches_a_crm_tool(self, monkeypatch):
        rec, _, _ = _recording_frappe(roles=[ROLE])
        opp = _import_fresh(
            monkeypatch, rec, "raven_ai_agent.skills.crm_agent.tools.opportunities"
        )
        monkeypatch.setattr(opp, "_valid_statuses", lambda: opp._STATIC_VALID_STATUSES)
        # TASKS-490 review 6: move_stage also asks write on the named
        # Opportunity; this caller may write it
        monkeypatch.setattr(opp.agent_role, "may", lambda *a: True)
        # TASKS-501 A3: the CRM switches on
        monkeypatch.setattr(opp.ai_settings, "crm_switched_off", lambda: None)
        r = opp.move_stage("OPP-1", "Wibble")
        assert r["ok"] is False and "Unknown status" in r["error"]


class TestHelpers:
    @pytest.fixture()
    def ar(self, monkeypatch):
        import frappe

        state = types.SimpleNamespace(roles=[])
        monkeypatch.setattr(
            frappe,
            "get_roles",
            MagicMock(side_effect=lambda *a: state.roles),
            raising=False,
        )
        monkeypatch.setattr(frappe, "msgprint", MagicMock(), raising=False)
        from raven_ai_agent.api import agent_role

        agent_role._state = state
        return agent_role

    @pytest.mark.parametrize(
        "roles,ok",
        [
            ([], False),
            (["Employee"], False),
            ([ROLE], False),
            ([SM], True),
            ([ROLE, SM], True),
        ],
    )
    def test_require_system_manager(self, ar, roles, ok):
        import frappe

        ar._state.roles = roles
        if ok:
            ar.require_system_manager()
        else:
            with pytest.raises(frappe.PermissionError) as exc:
                ar.require_system_manager()
            assert str(exc.value) == ar.SYSTEM_MANAGER_REFUSAL

    @pytest.mark.parametrize(
        "roles,ok",
        [([], False), (["Employee"], False), ([ROLE], True), ([SM], True)],
    )
    def test_require_agent_role(self, ar, roles, ok):
        import frappe

        ar._state.roles = roles
        if ok:
            ar.require_agent_role()
        else:
            with pytest.raises(frappe.PermissionError):
                ar.require_agent_role()

    def test_refusals_are_bilingual_403(self, ar):
        import frappe

        assert frappe.PermissionError.http_status_code == 403
        for msg in (ar.SYSTEM_MANAGER_REFUSAL, ar.ROLE_REFUSAL):
            en, es = msg.split(" / ")
            assert en.startswith("You need") and es.startswith("Necesita")


class TestInternalCallersWithoutTheRole:
    """The app's own paths run for a user holding no agent role."""

    def test_the_raven_message_hook_target_is_not_checked(self, monkeypatch):
        rec, reads, _ = _recording_frappe(roles=[])
        agent = _import_fresh(monkeypatch, rec, "raven_ai_agent.api.agent")
        doc = types.SimpleNamespace(is_bot_message=1, text="@ai hello")
        del reads[:]
        assert agent.handle_raven_message_internal(doc, "after_insert") is None
        assert "get_roles" not in reads
        # the former entry (TASKS-511 F1: no longer whitelisted), called
        # directly by the same user: still 403
        with pytest.raises(_PermissionError):
            agent.handle_raven_message(doc, "after_insert")

    def test_the_crm_chat_skill_lists_the_pipeline(self, monkeypatch):
        rec, reads, _ = _recording_frappe(roles=[])
        skill_mod = _import_fresh(
            monkeypatch, rec, "raven_ai_agent.skills.crm_agent.skill"
        )
        from raven_ai_agent.skills.crm_agent.tools import opportunities

        seen = []
        monkeypatch.setattr(
            opportunities,
            "list_open_opportunities_internal",
            lambda **kw: seen.append(kw) or [],
        )
        # TASKS-501 A3: the CRM switches on
        monkeypatch.setattr(skill_mod.ai_settings, "crm_off_sentence", lambda: None)
        out = skill_mod.CRMAgentSkill().handle("show pipeline")
        assert out["intent"] == "pipeline_list" and seen == [{"limit": 20}]
        assert "get_roles" not in reads

    def test_the_opportunity_mover_and_the_inner_move_stage(self, monkeypatch):
        rec, reads, _ = _recording_frappe(roles=[])
        opp = _import_fresh(
            monkeypatch, rec, "raven_ai_agent.skills.crm_agent.tools.opportunities"
        )
        monkeypatch.setattr(opp, "_valid_statuses", lambda: opp._STATIC_VALID_STATUSES)
        del reads[:]
        r = opp.move_stage_internal("OPP-1", "Wibble")
        assert r["ok"] is False and "get_roles" not in reads
        with pytest.raises(_PermissionError):
            opp.move_stage("OPP-1", "Wibble")

    def test_the_migration_chat_command_compares_a_folio(self, monkeypatch):
        # TASKS-493 R11: the chat command is System Manager only now (it was
        # pinned as reading no roles): refused without the role, the fixer
        # untouched; a System Manager gets the comparison.
        rec, reads, _ = _recording_frappe(roles=[])
        api = _import_fresh(
            monkeypatch, rec, "raven_ai_agent.skills.migration_fixer.api"
        )
        fixer = MagicMock()
        fixer.load_foxpro_json.return_value = None
        fixer.get_quotation_by_folio.return_value = None
        monkeypatch.setattr(api, "MigrationFixer", lambda: fixer)
        with pytest.raises(_PermissionError):
            api.handle_migration_command("compare folio 00752")
        assert fixer.mock_calls == []
        with pytest.raises(_PermissionError):
            api.compare_folio("00752")
        rec, reads, _ = _recording_frappe(roles=[SM])
        api = _import_fresh(
            monkeypatch, rec, "raven_ai_agent.skills.migration_fixer.api"
        )
        monkeypatch.setattr(api, "MigrationFixer", lambda: fixer)
        out = api.handle_migration_command("compare folio 00752")
        assert "Comparison for Folio 00752" in out

    def test_the_migration_chat_command_reports(self, monkeypatch):
        rec, reads, _ = _recording_frappe(roles=[])
        api = _import_fresh(
            monkeypatch, rec, "raven_ai_agent.skills.migration_fixer.api"
        )
        fixer = MagicMock()
        fixer.generate_report.return_value = "REPORT"
        monkeypatch.setattr(api, "MigrationFixer", lambda: fixer)
        # TASKS-493 R11: refused without System Manager, as the REST twin
        with pytest.raises(_PermissionError):
            api.handle_migration_command("migration report 2025")
        assert fixer.generate_report.call_count == 0
        with pytest.raises(_PermissionError):
            api.get_migration_report(2025)
        rec, reads, _ = _recording_frappe(roles=[SM])
        api = _import_fresh(
            monkeypatch, rec, "raven_ai_agent.skills.migration_fixer.api"
        )
        monkeypatch.setattr(api, "MigrationFixer", lambda: fixer)
        assert api.handle_migration_command("migration report 2025") == "REPORT"

    def test_the_lead_hooks_use_the_inner_tools(self, monkeypatch):
        rec, reads, _ = _recording_frappe(roles=[])
        leads = _import_fresh(
            monkeypatch, rec, "raven_ai_agent.skills.crm_agent.tools.leads"
        )
        lead_doc = MagicMock()
        monkeypatch.setattr(
            rec, "get_doc", MagicMock(return_value=lead_doc), raising=False
        )
        del reads[:]
        r = leads.update_lead_internal("LEAD-1", lead_name="n")
        assert "get_roles" not in reads and r is not None
        with pytest.raises(_PermissionError):
            leads.update_lead("LEAD-1", lead_name="n")
