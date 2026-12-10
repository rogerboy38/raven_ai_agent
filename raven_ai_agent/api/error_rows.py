"""Every Error Log row this app writes goes through ``log_error`` (TASKS-475 G.2).

Frappe's ``frappe.log_error`` (``frappe/utils/error.py``, Frappe 16.17.5)
fills an Error Log ``metadata`` column from the context it runs in:

- in an RQ worker, the job's keyword arguments (Pipeline V2 passes the
  user's query there, and nothing in them is sanitized below the top level);
- in an HTTP request, ``frappe.form_dict`` (a Raven message's text, a
  whitelisted API's ``query``), the referrer and the user.

With no message it also stores ``frappe.get_traceback(with_context=True)``,
which prints the locals of every frame, and with telemetry on it hands the
request body to Sentry.

``log_error`` here takes the same arguments as ``frappe.log_error`` and keeps
its behaviour for the rest: the title/message swap, ``trace_id``, a read-only
site or ``defer_insert`` going to ``deferred_insert``, otherwise
``insert(ignore_permissions=True)``, and an exception when the row cannot be
written. It builds the Error Log document itself, so that:

- ``metadata`` holds ``type`` plus the job's method name (a worker), or the
  HTTP verb and the path of a ``/api/method/<dotted.name>`` route (a
  request). No job arguments, no form_dict, no referrer, no user;
- with no message, the trace is ``safe_trace()``: the exception's class and
  its frames (file, line, function). No message, no locals, no source line;
- nothing is sent to Sentry.

What a caller passes as ``title`` and ``message`` stays the caller's: in this
app they are labels, document names, refs and exception classes only.
"""

import json
import re
import sys
import traceback

ERROR_LOG = "Error Log"
_DOTTED = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")
_METHOD_ROUTE = re.compile(r"^/api/(v[0-9]+/)?method/[A-Za-z_][A-Za-z0-9_.]*$")


def _frappe():
    # Looked up at call time: the module every caller of this helper imported.
    import frappe

    return frappe


def _job_name(job) -> str:
    try:
        method = (job.kwargs or {}).get("method")
    except Exception:
        return ""
    if callable(method):
        method = (
            f"{getattr(method, '__module__', '')}.{getattr(method, '__qualname__', '')}"
        )
    method = method if isinstance(method, str) else ""
    return method if _DOTTED.match(method) else ""


def row_metadata() -> str:
    """The ``metadata`` of a row: where it was written, never what was asked."""
    meta = {}
    try:
        try:
            import rq

            job = rq.get_current_job()
        except Exception:
            job = None
        if job is not None:
            meta["type"] = "background_job"
            meta["job_name"] = _job_name(job)
        else:
            request = getattr(getattr(_frappe(), "local", None), "request", None)
            if request is None:
                meta["type"] = "other"
            else:
                meta["type"] = "http_request"
                verb = getattr(request, "method", None)
                if isinstance(verb, str) and verb.isalpha():
                    meta["method"] = verb
                path = getattr(request, "path", None)
                if isinstance(path, str) and _METHOD_ROUTE.match(path):
                    meta["path"] = path
    except Exception:
        meta = {"type": meta.get("type", "other")}
    return json.dumps(meta, sort_keys=True)


def safe_trace(exc: BaseException = None) -> str:
    """The exception's class and frames: no message, no locals, no source."""
    if exc is None:
        exc = sys.exc_info()[1]
    if exc is None:
        return "no exception"
    lines = ["Traceback (frames only; no message, no locals):"]
    for frame in traceback.extract_tb(exc.__traceback__):
        lines.append(f'  File "{frame.filename}", line {frame.lineno}, in {frame.name}')
    cls = type(exc)
    lines.append(f"{cls.__module__}.{cls.__qualname__}")
    return "\n".join(lines)


def _trace_id():
    try:
        from frappe.monitor import get_trace_id

        return get_trace_id()
    except Exception:
        return None


def _insert_row(row: dict, defer: bool):
    """Write the finished row, as ``frappe.log_error`` does."""
    frappe = _frappe()
    doc = frappe.get_doc(row)
    if getattr(frappe.flags, "read_only", False) or defer:
        doc.deferred_insert()
        return None
    return doc.insert(ignore_permissions=True)


def log_error(
    title=None,
    message=None,
    reference_doctype=None,
    reference_name=None,
    *,
    defer_insert=False,
):
    """``frappe.log_error`` with ``metadata`` reduced and no with-context trace."""
    # Frappe's own swap: a multi-line title with a message is a traceback
    # sent first (frappe/utils/error.py); kept so old positional calls land
    # in the same columns.
    trace = None
    if message:
        if title and "\n" in str(title):
            trace, title = title, message
        else:
            trace = message
    title = str(title or "Error")
    trace = str(trace or safe_trace())

    frappe = _frappe()
    if not getattr(frappe, "db", None):
        print(f"Failed to log error in db: no database ({len(title)} chars title)")
        return None

    row = {
        "doctype": ERROR_LOG,
        "error": trace,
        "method": title,
        "reference_doctype": reference_doctype,
        "reference_name": reference_name,
        "trace_id": _trace_id(),
        "metadata": row_metadata(),
    }
    return _insert_row(row, defer_insert)
