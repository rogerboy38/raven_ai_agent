"""The app's named logger, without the request form (TASKS-475e ruling 6).

``frappe.logger()`` with no module (Frappe 16.17.5,
``frappe/utils/logger.py`` ``get_logger``) sets ``module = "frappe"`` and
``with_more_info = True``, which adds ``SiteContextFilter`` to its file
handler: every record then gets "Site: ... Form Dict: {...}" appended, and
the form dict of a chat request holds the user's message. A named logger
asked with ``with_more_info=False`` gets no such filter. It writes
``logs/raven_ai_agent.log`` in the bench and ``<site>/logs/raven_ai_agent.log``
(``create_handler``: ``<module>.log``).

``get_logger`` caches loggers by ``"<module>-<site>"`` and adds the filter
only when it creates one, so a cached logger keeps what its first caller
asked (the app's other callers of this name ask the default, False).
``app_logger`` also takes any ``SiteContextFilter`` off the logger and its
handlers, so the rule holds whoever created it first.
"""

import frappe

LOGGER_NAME = "raven_ai_agent"


def app_logger():
    """``frappe.logger("raven_ai_agent", with_more_info=False)``, no form filter."""
    log = frappe.logger(LOGGER_NAME, with_more_info=False)
    try:
        for owner in [log, *list(getattr(log, "handlers", None) or [])]:
            for f in list(getattr(owner, "filters", None) or []):
                if type(f).__name__ == "SiteContextFilter":
                    owner.removeFilter(f)
    except Exception:
        pass
    return log
