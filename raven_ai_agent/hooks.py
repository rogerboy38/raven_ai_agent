app_name = "raven_ai_agent"
app_title = "Raven AI Agent"
app_publisher = "Your Company"
app_description = "Raymond-Lucy AI Agent for ERPNext - Anti-Hallucination + Persistent Memory"
app_email = "your@email.com"
app_license = "MIT"
required_apps = ["frappe"]

# App includes (required for build)
# BUG 80C: Switched from doctype_js to app_include_js to avoid bench build in Docker
app_include_js = [
    "/assets/raven_ai_agent/js/raven_ai_agent.js",
]

# Commented out doctype_js - not used (switched to app_include_js for Docker compatibility)
# doctype_js = {
#     "Sales Order": [
#         "raven_ai_agent/public/js/sales_order_upload.js",
#         "raven_ai_agent/public/js/documents_panel.js"
#     ],
#     "Sales Invoice": [
#         "raven_ai_agent/public/js/sales_invoice_upload.js",
#         "raven_ai_agent/public/js/documents_panel.js"
#     ]
# }

# Hooks
doc_events = {
    "Raven Message": {
        "after_insert": "raven_ai_agent.api.agent.handle_raven_message_internal"
    },
    "File": {
        "after_insert": "raven_ai_agent.api.po_extractor.on_file_added"
    },
    # --- crm_agent skill ---------------------------------------------------
    "Lead": {
        "after_insert": "raven_ai_agent.skills.crm_agent.agents.lead_enricher.on_lead_after_insert"
    },
    "Opportunity": {
        "on_update": "raven_ai_agent.skills.crm_agent.agents.opportunity_mover.on_opportunity_update"
    },
    "Communication": {
        "after_insert": "raven_ai_agent.skills.crm_agent.agents.meeting_capturer.on_communication_after_insert"
    },
}

# App lifecycle hooks
# TASKS-501 A5: one install hook, named as a string. Frappe's hook loader
# skips functions defined here (``_load_app_hooks._is_valid_hook``), so the
# old ``after_install``, ``post_install``, ``app_install`` and
# ``app_uninstall`` functions never ran; they are removed (the PO and
# pedimento Custom Fields they would have made are not created by install).
after_install = ["raven_ai_agent.install.after_install"]

# Scheduler
scheduler_events = {
    "daily": [
        "raven_ai_agent.utils.memory.generate_daily_summaries",
        # crm_agent: daily pipeline digest into Raven channel
        "raven_ai_agent.skills.crm_agent.agents.pipeline_summarizer.run_daily_digest",
    ],
    "hourly": [
        # crm_agent: stage-advance scan for open opportunities
        "raven_ai_agent.skills.crm_agent.agents.opportunity_mover.scan_stalled_opportunities",
    ],
}

# Website
website_route_rules = []

# Fixtures (disabled temporarily)
# fixtures = ["AI Agent Settings"]
# TASKS-475b ruling 1: the AI Agent User role, the only Role this app ships
# (fixtures/role.json, imported by install and migrate).
fixtures = [
    "IoT Ollama Settings",
    {"dt": "Role", "filters": [["name", "in", ["AI Agent User"]]]},
]

# Commands (Phase 10.3 - Bulk Import)
# Note: Commands are registered via the commands directory in the app
# bench command is auto-discovered from app/commands folder
