"""TASKS-490 (site run on t47): store provider_retries = 3 on a site that
has never stored it.

After a migrate, AI Agent Settings has no tabSingles row for the new
``provider_retries`` field; the next server-side save of the settings that
does not touch it would store 0 (Frappe saves an unset Int as 0), and 0
means "never retry". The controller now saves an unset value as 3; this
patch stores 3 once on a site with no stored value, so no save is needed.

- no row (or a row with no value): the row is written as "3" and
  ``set to 3`` is printed;
- a stored value (0 included: it may be deliberate): kept, never
  overwritten; ``kept <n>`` is printed.

``patches.txt`` has no sections, so this runs before the model sync: the
field may not be in the DocType's meta yet. Nothing here reads the meta or
loads the document: the row is read from tabSingles and written with
``frappe.db.set_single_value`` (Frappe 16.17.5 ``database.set_single_value``
deletes and inserts the Singles row and clears the document cache; it does
not consult the meta), with ``update_modified=False`` so the settings'
``modified`` is not touched. A second run prints ``kept 3``.
"""

import frappe

DOCTYPE = "AI Agent Settings"
FIELD = "provider_retries"
DEFAULT = 3
TAG = "[raven_ai_agent] provider_retries"


def _stored():
    """The stored value, or None when there is no row or no value."""
    rows = frappe.db.sql(
        "select value from `tabSingles` where doctype=%s and field=%s",
        (DOCTYPE, FIELD),
    )
    if not rows:
        return None
    value = rows[0][0]
    if value is None or str(value).strip() == "":
        return None
    return value


def execute():
    value = _stored()
    if value is None:
        frappe.db.set_single_value(DOCTYPE, FIELD, DEFAULT, update_modified=False)
        print(f"{TAG}: set to {DEFAULT}")
    else:
        try:
            kept_n = int(float(value))
        except (TypeError, ValueError):
            kept_n = "a value that is not a number"
        print(f"{TAG}: kept {kept_n}")
