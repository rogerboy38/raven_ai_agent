"""TASKS-493 A9 (VM3 minor 2): stop the Scheduled Job Types of the six
Server Scripts of ``disable_six_server_scripts``.

That patch stopped a script's jobs only when it disabled the script itself;
a script that was already disabled (by hand, or by an earlier run) kept any
job still running: Frappe's scheduler runs a script job without looking at
the script's ``disabled`` (``ScheduledJobType.execute``).

Here, for each of the same six names, whether the script is enabled,
disabled or missing: every Scheduled Job Type whose ``server_script`` is that
name and whose ``stopped`` is 0 gets ``stopped`` = 1 with
``frappe.db.set_value`` (the job document is not loaded or saved). One line
per job stopped, then one total line. Nothing is deleted; a second run
stops nothing and prints ``total 0``.

TASKS-501 A5: the install hook (``raven_ai_agent/install.py``) calls this
with ``job_lines=False``: the job lines carry job names (data, not fixed
words), so it prints the total only. The patch prints as before.
"""

import frappe

from raven_ai_agent.patches.v13_7.disable_six_server_scripts import SCRIPT_NAMES

JOB_DOCTYPE = "Scheduled Job Type"
TAG = "[raven_ai_agent] script jobs"


def execute(job_lines=True):
    stopped_n = 0
    for script_name in SCRIPT_NAMES:
        for job_name in frappe.get_all(
            JOB_DOCTYPE,
            filters={"server_script": script_name, "stopped": 0},
            pluck="name",
        ):
            frappe.db.set_value(JOB_DOCTYPE, job_name, "stopped", 1)
            stopped_n += 1
            if job_lines:
                print(f"{TAG}: {job_name} ({script_name}): stopped")
    print(f"{TAG}: total {stopped_n} stopped")
    return stopped_n
