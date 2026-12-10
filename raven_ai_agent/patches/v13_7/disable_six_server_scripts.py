"""TASKS-490 A2: disable (never delete) six Server Scripts whose logic now
lives in the app's code.

Replaces ``patches/v13_6/p3_kill_patches/kill_migrated_server_scripts.py``,
which was listed only in the repository-root ``patches.txt`` (Frappe reads
the package's own ``raven_ai_agent/patches.txt``) and would have deleted 14
scripts with no copy.

Exactly these six names and no other. For each one:

- missing: skipped, printed ``missing``;
- already disabled: skipped, printed ``already disabled``;
- enabled: ``disabled`` set to 1 with ``frappe.db.set_value`` (the script
  document is not loaded or saved, so none of its hooks run and its body is
  kept as it is), printed ``disabled``. A Scheduler Event script's own
  Scheduled Job Type rows are marked ``stopped`` the same way: Frappe's
  scheduler runs a script job without looking at ``disabled``
  (``ScheduledJobType.execute``), and only the script's save would have
  stopped them (``ServerScript.sync_scheduled_job_type``).

Then, if anything changed, Frappe's cached server-script map is cleared once
(``frappe.client_cache.delete_value("server_script_map")``, the key
``ServerScript.clear_cache`` and ``on_trash`` clear; read in Frappe 16.17.5
``core/doctype/server_script/server_script.py``), so API and document-event
dispatch stop using the scripts without a restart. One total line ends the
output. Nothing is ever deleted. A second run changes nothing (every name is
then ``already disabled`` or ``missing``).
"""

import frappe

DOCTYPE = "Server Script"
SCRIPT_NAMES = (
    "deploy_raven",
    "openai_webhook.handler",
    "sales_order_webhook.handler",
    "Sales Order Webhook Handler",
    "Raven Webhook Handler Script",
    "/api/method/raven_webhook_handler.handle",
)
SERVER_SCRIPT_MAP_KEY = "server_script_map"
TAG = "[raven_ai_agent] server scripts"


def _is_on(value) -> bool:
    try:
        return int(value or 0) == 1
    except (TypeError, ValueError):
        return False


def execute():
    counts = {"disabled": 0, "already disabled": 0, "missing": 0}
    for name in SCRIPT_NAMES:
        row = frappe.db.get_value(
            DOCTYPE, name, ["name", "disabled", "script_type"], as_dict=True
        )
        if not row:
            state = "missing"
        elif _is_on(row.get("disabled")):
            state = "already disabled"
        else:
            frappe.db.set_value(DOCTYPE, name, "disabled", 1)
            if row.get("script_type") == "Scheduler Event":
                for job in frappe.get_all(
                    "Scheduled Job Type",
                    filters={"server_script": name, "stopped": 0},
                    pluck="name",
                ):
                    frappe.db.set_value("Scheduled Job Type", job, "stopped", 1)
            state = "disabled"
        counts[state] += 1
        # TASKS-493 R5: the state word from literals only
        print(
            f"{TAG}: {name}: "
            + ("missing" if state == "missing" else "already disabled" if state == "already disabled" else "disabled")
        )
    if counts["disabled"]:
        frappe.client_cache.delete_value(SERVER_SCRIPT_MAP_KEY)
    print(
        f"{TAG}: total {len(SCRIPT_NAMES)}: disabled {int(counts['disabled'])}, "
        f"already disabled {int(counts['already disabled'])}, missing {int(counts['missing'])}"
    )
    return counts
