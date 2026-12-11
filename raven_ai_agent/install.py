"""The app's install hook (TASKS-501 A5; the owner's ruling on REPLY-493
point 2: option (a), a real string ``after_install`` hook).

``hooks.py`` names it as a string, ``after_install =
["raven_ai_agent.install.after_install"]``: Frappe's hook loader keeps only
hooks that are not functions, modules or classes (Frappe 16.17.5,
``frappe/__init__.py`` ``_load_app_hooks._is_valid_hook``), so the
functions ``hooks.py`` used to define (``after_install``, ``post_install``,
``app_install``, ``app_uninstall``) never ran; they are removed.

On a first install, ``install_app`` marks every line of ``patches.txt`` as
done and runs none (``set_all_patches_as_completed``, which commits), then
calls this. It calls the same two idempotent functions the patches use:

1. ``patches.v13_7.disable_six_server_scripts.execute``: the six Server
   Scripts named there, and no other, get ``disabled`` = 1 by
   ``frappe.db.set_value`` when they are enabled (and the Scheduled Job
   Types of a Scheduler Event script among them ``stopped`` = 1); the
   cached server-script map is cleared when one changed;
2. ``patches.v13_7.stop_six_script_jobs.execute(job_lines=False)``: every
   Scheduled Job Type of those six scripts that is not stopped gets
   ``stopped`` = 1 by ``frappe.db.set_value``; only the total is printed.

VM3's must-nots (REPLY-TASKS-498, H) hold:

- it never raises: each step catches any exception, prints its class and
  the next step runs;
- it depends on no role, fixture, setting or hook job (none exists yet when
  it runs: fixtures, jobs and customisations are synced after it);
- it enables, deletes or resets nothing, and touches no script outside the
  six; it writes only ``disabled`` and ``stopped``, by set-value;
- it creates no Custom Field;
- it does not commit (``install_app``'s caller does);
- it is not wired to migrate (a migrate runs the patches, once each);
- it prints only fixed words (the six script names are constants of the
  patch) and counts.

A restored site never runs it: ``bench restore`` imports the database,
whose installed-apps list already holds this app, and ``install_app``
returns at once for an installed app.
"""

TAG = "[raven_ai_agent] install"


def _disable_six_scripts():
    from raven_ai_agent.patches.v13_7 import disable_six_server_scripts

    disable_six_server_scripts.execute()


def _stop_six_script_jobs():
    from raven_ai_agent.patches.v13_7 import stop_six_script_jobs

    stop_six_script_jobs.execute(job_lines=False)


STEPS = (
    ("server scripts", _disable_six_scripts),
    ("script jobs", _stop_six_script_jobs),
)


def after_install():
    """Disable the six Server Scripts and stop their jobs; never raises."""
    print(f"{TAG}: start")
    # ``where``: the step's label, a word set in STEPS (the log detector of
    # tests/t493_log_allowlist.py trusts that name)
    for where, step in STEPS:
        try:
            step()
        except Exception as exc:  # noqa: BLE001 -- never stop the install
            print(f"{TAG}: {where}: failed ({type(exc).__name__})")
    print(f"{TAG}: done")
