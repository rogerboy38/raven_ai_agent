"""TASKS-502 A7.2: the stock ledger read by chat answers what was asked, or
says which filter it cannot honour and lists nothing in its place."""

import datetime as _dt
import re
from typing import Dict, List, Optional

import frappe

from raven_ai_agent.api import chat_guard

ROW_CAP = 50
_FIELDS = ["item_code", "warehouse", "posting_date", "actual_qty", "qty_after_transaction",
           "voucher_type", "voucher_no"]

TRIGGER = ("stock ledger", "stock balance", "kardex", "movimientos de inventario", "libro de inventario")

NO_ITEM = (
    "Name the item: `stock ledger item <code> [this month | today | this week | from <date> to "
    "<date>] [warehouse <name>]`. Nothing is listed without one. / Indique el artículo: "
    "`stock ledger item <código> [este mes | hoy | esta semana | desde <fecha> hasta <fecha>] "
    "[almacén <nombre>]`. Sin artículo no se lista nada."
)
BAD_PERIOD = (
    "I cannot read that period ({period}); nothing is listed. Use this month, today, this week, "
    "last month, yesterday or from YYYY-MM-DD to YYYY-MM-DD. / No puedo leer ese periodo "
    "({period}); no se lista nada. Use este mes, hoy, esta semana, mes pasado, ayer o desde "
    "AAAA-MM-DD hasta AAAA-MM-DD."
)
NO_VARIANTS = (
    "{item} is a template with no variants you may read; nothing is listed. / {item} es una "
    "plantilla sin variantes que usted pueda leer; no se lista nada."
)

_DATE = r"(\d{4}-\d{2}-\d{2})"
# words that name a period; when one is present and no period below matched,
# the period cannot be honoured
_PERIOD_CUE = re.compile(
    r"(?<![\w-])(?:month|mes|week|semana|year|año|ano|day|d[ií]a|today|hoy|yesterday|ayer|last|pasad[oa]|"
    r"since|desde|until|hasta|between|entre|from|q[1-4]|january|february|march|april|may|june|july|"
    r"august|september|october|november|december|enero|febrero|marzo|abril|mayo|junio|julio|agosto|"
    r"septiembre|octubre|noviembre|diciembre|\d{1,2}/\d{1,2}(?:/\d{2,4})?|\d{4}-\d{2}(?:-\d{2})?)(?![\w-])",
    re.IGNORECASE,
)


def is_ledger_request(text: str) -> bool:
    return chat_guard.word(text, *TRIGGER)


def parse_period(text: str, today: Optional[_dt.date] = None):
    """(from, to, label) for the period the text names; (None, None, None)
    when it names none; raises ValueError(label) when it names one it cannot
    read."""
    today = today or _dt.date.today()
    low = re.sub(r"\s+", " ", text.lower())
    m = re.search(r"(?:from|desde|between|entre) " + _DATE + r" (?:to|hasta|and|y|-) " + _DATE, low)
    if m:
        a, b = (_dt.date.fromisoformat(x) for x in m.groups())
        if a > b:
            raise ValueError(m.group(0))
        return a, b, f"{a} → {b}"
    m = re.search(r"(?:on|el|del?) " + _DATE + r"(?![\w-])", low)
    if m:
        d = _dt.date.fromisoformat(m.group(1))
        return d, d, str(d)
    if chat_guard.word(low, "this month", "este mes"):
        a = today.replace(day=1)
        return a, today, f"this month / este mes ({a} → {today})"
    if chat_guard.word(low, "last month", "mes pasado", "el mes pasado"):
        last = today.replace(day=1) - _dt.timedelta(days=1)
        a = last.replace(day=1)
        return a, last, f"last month / mes pasado ({a} → {last})"
    if chat_guard.word(low, "this week", "esta semana"):
        a = today - _dt.timedelta(days=today.weekday())
        return a, today, f"this week / esta semana ({a} → {today})"
    if chat_guard.word(low, "today", "hoy"):
        return today, today, f"today / hoy ({today})"
    if chat_guard.word(low, "yesterday", "ayer"):
        d = today - _dt.timedelta(days=1)
        return d, d, f"yesterday / ayer ({d})"
    cue = _PERIOD_CUE.search(_strip_names(low))
    if cue:
        raise ValueError(cue.group(0))
    return None, None, None


def _strip_names(low: str) -> str:
    """The text without the item and warehouse names (a code like 0302-2025
    must not read as a period)."""
    low = re.sub(r"(?:item|art[ií]culo)\s+\S+", " ", low)
    low = re.sub(r"(?:for|para|of|de)\s+[a-z0-9][\w.-]*\d[\w.-]*", " ", low)
    low = re.sub(r"(?:warehouse|almac[eé]n)[:\s]+.+$", " ", low)
    return low


def parse_item(text: str) -> Optional[str]:
    m = re.search(r"(?:item|art[ií]culo)\s+([^\s,;]+)", text, re.IGNORECASE)
    if m:
        return m.group(1)
    m = re.search(r"(?:for|para|of|de)\s+(?!\d{4}-\d{2})([A-Za-z0-9][\w.-]*\d[\w.-]*)", text, re.IGNORECASE)
    return m.group(1) if m else None


def parse_warehouse(text: str) -> Optional[str]:
    m = re.search(
        r"(?:warehouse|almac[eé]n)[:\s]+(.+?)(?=\s+(?:this|este|esta|today|hoy|yesterday|ayer|last|from|desde|"
        r"between|entre|on|item|art[ií]culo|for|para)\b|$)",
        text, re.IGNORECASE)
    return m.group(1).strip() if m else None


def _variants(item: str) -> List[str]:
    rows = frappe.get_list("Item", filters={"variant_of": item, "disabled": 0}, fields=["name"],
                           order_by="name asc", limit_page_length=200)
    return [r.get("name") if isinstance(r, dict) else getattr(r, "name", None) for r in rows or []]


def stock_ledger(text: str, today: Optional[_dt.date] = None) -> Dict:
    """The reply dict for a ledger request: ``exact`` is True only when the
    item, the period and the warehouse the message named were all applied."""
    chat_guard.require("Stock Ledger Entry", "read")
    item = parse_item(text)
    if not item:
        return {"success": False, "error": NO_ITEM, "exact": False}
    try:
        date_from, date_to, period_label = parse_period(text, today)
    except ValueError as bad:
        return {"success": False, "error": BAD_PERIOD.format(period=str(bad)), "exact": False}
    chat_guard.require("Item", "read", item)
    warehouse = parse_warehouse(text)
    if warehouse:
        chat_guard.require("Warehouse", "read", warehouse)

    notes = []
    codes = [item]
    if frappe.db.get_value("Item", item, "has_variants"):
        codes = [c for c in _variants(item) if c]
        if not codes:
            return {"success": False, "error": NO_VARIANTS.format(item=item), "exact": False}
        notes.append(f"{item} is a template: its {len(codes)} variant(s) are listed. / {item} es una "
                     f"plantilla: se listan sus {len(codes)} variante(s).")

    filters = [["item_code", "in", codes], ["is_cancelled", "=", 0]]
    if date_from:
        filters.append(["posting_date", "between", [str(date_from), str(date_to)]])
    if warehouse:
        filters.append(["warehouse", "=", warehouse])
    rows = frappe.get_list(
        "Stock Ledger Entry",
        filters=filters,
        fields=_FIELDS,
        order_by="posting_date desc, posting_time desc, creation desc",
        limit_page_length=ROW_CAP + 1,
    ) or []
    more = len(rows) > ROW_CAP
    rows = rows[:ROW_CAP]

    head = [
        "📈 **STOCK LEDGER / KARDEX**",
        f"Item / Artículo: {item}",
        f"Period / Periodo: {period_label or 'all dates (none named) / todas las fechas (no se indicó)'}",
        f"Warehouse / Almacén: {warehouse or 'every warehouse you may read / todos los almacenes que puede leer'}",
    ] + notes
    if not rows:
        return {"success": True, "exact": True,
                "message": "\n".join(head + ["", "No entries. / Sin movimientos."])}
    by_wh: Dict[str, list] = {}
    for r in rows:
        row = r if isinstance(r, dict) else {k: getattr(r, k, None) for k in _FIELDS}
        by_wh.setdefault(row.get("warehouse") or "-", []).append(row.get)
    body = []
    for wh in sorted(by_wh):
        body.append(f"\n**{wh}**")
        for g in by_wh[wh]:
            body.append(f"• {g('posting_date')} · {g('item_code')} · {float(g('actual_qty') or 0):+g} → "
                        f"{float(g('qty_after_transaction') or 0):g} · {g('voucher_type') or ''} {g('voucher_no') or ''}")
    if more:
        body.append(f"\nFirst {ROW_CAP} entries, newest first; there are more: narrow the period. / "
                    f"Primeros {ROW_CAP} movimientos, del más reciente; hay más: acote el periodo.")
    return {"success": True, "exact": True, "message": "\n".join(head + body)}
