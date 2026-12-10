# Copyright (c) 2026, Raven AI Agent and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document

# TASKS-490 A5: the bounds of ``provider_retries`` (api/retry.py).
RETRIES_MIN = 0
RETRIES_MAX = 5
# TASKS-490 (site run on t47): the value an unset field is saved as; the
# same default as api/retry.DEFAULT_RETRIES.
RETRIES_DEFAULT = 3
RETRIES_REFUSAL = (
    "Provider Retries must be a whole number from 0 to 5. / "
    "Los reintentos del proveedor deben ser un número entero de 0 a 5."
)


def provider_retries_ok(value) -> bool:
    """True for an int (or an int-valued string) in RETRIES_MIN..RETRIES_MAX,
    and for no value (a site that never saved the field: the default, 3)."""
    if value is None or value == "":
        return True
    if isinstance(value, bool):
        return False
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return False
    return RETRIES_MIN <= n <= RETRIES_MAX


class AIAgentSettings(Document):
    def validate(self):
        # TASKS-490 (site run on t47): Frappe saves an unset Int as 0, which
        # would read as "never retry" and could not be told from a
        # deliberate 0. An unset value is stored as the default, 3; a
        # deliberate 0 stays 0.
        if self.get("provider_retries") in (None, ""):
            self.provider_retries = RETRIES_DEFAULT
        # TASKS-490 A5: refused on the server, whatever the form sent.
        if not provider_retries_ok(self.get("provider_retries")):
            frappe.throw(
                RETRIES_REFUSAL, title="Provider Retries / Reintentos del proveedor"
            )
