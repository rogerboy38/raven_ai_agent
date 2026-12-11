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

import logging
import re

import frappe

LOGGER_NAME = "raven_ai_agent"


def app_logger(frappe_module=None):
    """``frappe.logger("raven_ai_agent", with_more_info=False)``, no form filter.

    TASKS-490 A1: every log line of the app goes through here (a static test,
    ``tests/test_t490_a1_app_log.py``, fails on any other ``frappe.logger``
    call in the package). ``frappe_module`` is for code that is handed its
    ``frappe`` (the migration fixer's executor); default: the real one.
    """
    try:
        log = (frappe_module or frappe).logger(LOGGER_NAME, with_more_info=False)
    except Exception:
        # Logging never stops the caller (a ``frappe`` without a logger, a
        # logger that cannot open its file): the standard library's logger
        # of the same name, which has no request-form filter either.
        return logging.getLogger(LOGGER_NAME)
    try:
        for owner in [log, *list(getattr(log, "handlers", None) or [])]:
            for f in list(getattr(owner, "filters", None) or []):
                if type(f).__name__ == "SiteContextFilter":
                    owner.removeFilter(f)
    except Exception:
        pass
    return log


# TASKS-501 A6 (VM3 minor 1): the real shape of a document name the app logs
# (a series prefix and its numbers: ``SO-00752``, ``SAL-QTN-2024-00783``,
# ``MFG-WO-00012``). A Sales Order name carries a customer suffix after its
# number, and a name taken from a message by a loose pattern can carry any
# words the user joined with hyphens: neither reaches a log line.
_LOG_ID = re.compile(r"[A-Za-z]{2,}(?:-[A-Za-z]{2,})*-\d+(?:-\d+)*")


def log_id(name) -> str:
    """The series prefix and numbers of ``name`` (upper case), or "-" when
    it has none: what a log line may carry of a document name."""
    if not isinstance(name, str):
        return "-"
    m = _LOG_ID.match(name.strip())
    return m.group(0).upper() if m else "-"
