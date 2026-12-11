"""TASKS-493 A1: the allowlist detector for every route to a log (helper of
``test_t493_a1_log_allowlist.py``).

A "log call" is any of:

- a level method (debug, info, warning, warn, error, critical, log,
  exception) on the app logger (``app_logger()``), on ``logging`` itself, on
  ``logging.getLogger(...)``, or on a name/attribute bound to a logger
  (``logger``, ``log``, ``_log``, ``LOG`` ...);
- ``print(...)``;
- ``sys.stderr.write`` / ``sys.stdout.write``;
- ``warnings.warn(...)``;
- ``traceback.print_exc`` / ``print_exception`` / ``print_stack`` /
  ``print_tb`` / ``print_last`` (always a finding: a traceback's last line is
  the exception's text);
- a level method called with ``exc_info=`` / ``stack_info=`` set to anything
  but ``False``/``None``, and any ``.exception(`` call on a logger (both
  attach a traceback): always a finding;
- TASKS-501 A6 (VM3 minor 1): an Error Log row: ``log_error(...)``,
  ``error_rows.log_error(...)``, ``frappe.log_error(...)`` (any
  ``.log_error(`` call). Every positional argument and the ``title=``,
  ``message=``, ``reference_doctype=`` and ``reference_name=`` values must be
  SAFE; ``safe_trace()`` (the class and frames only) is SAFE, and a
  ``frappe.get_traceback()`` is not (it carries the exception's text).

Every positional argument of a log call, and ``extra=``, must be SAFE. An
expression is SAFE when it is built only from:

1. literals (str, bytes, numbers, True/False/None);
2. ``len(x)``, ``bool(x)``, ``isinstance(...)``, ``callable(x)``,
   ``hasattr(...)``, ``id(x)``, ``int(x)``, ``float(x)``, ``round(x)``,
   ``abs(x)``: their value is a number or a flag whatever ``x`` is (or they
   raise);
3. the class name of anything: ``type(x).__name__``, ``x.__class__.__name__``,
   ``<anything>.__name__``, ``__name__``;
4. comparisons, ``not``, ``in``/``is`` tests (a flag), and ``/``, ``//``,
   ``**``, ``<<``, ``>>``, unary minus whatever the operands (those raise on
   text and on collections); ``-``, ``|``, ``&``, ``^`` only when BOTH
   operands are SAFE (TASKS-493 R5: on sets they keep the elements);
5. a name, an attribute, a ``.get("key")``/``["key"]`` or a
   ``getattr(x, "key", <SAFE default>)`` whose final
   identifier is in ``SAFE_IDS`` or ends with one of ``SAFE_SUFFIXES``:
   ids and document names, the user id, route and status words, counts,
   durations, the ref, provider and model labels, fieldnames, currency
   codes, weights, dates, ports, server file paths (``_path``: made by code or
   the site's config, never a request), code labels (``_prefix``,
   ``_strategy``); plus names starting ``is_``/``has_``/``should_``/
   ``needs_``/``use_`` (flags) or ``n_``/``num_``/``len_``/``total_`` (counts).
   TASKS-493 R5: an identifier containing one of ``DENY_PARTS`` (secrets,
   source code, free text) is safe only by ``SAFE_IDS``, a count suffix
   (``COUNT_SUFFIXES``) or a prefix rule, never by another suffix; the generic
   count and status-of-value words (failed, missing, expected, actual,
   created, updated, fixed, skipped, deleted, processed, ...) and ``sender``
   are not in ``SAFE_IDS``: such values are logged only through ``len()`` or
   a count.
   KNOWN LIMIT (TASKS-493 R10): the route and status words (``intent``,
   ``action``, ``event``, ``state``, ``kind``, ``handler``, ``field`` and
   the ``_field`` suffix; values from a closed set in code) and the
   count-suffix names (``supplier_len``) are trusted BY NAME. The detector
   reads no data flow: ``intent = request_value`` or
   ``supplier_len = supplier_name`` followed by a log of that name passes.
   ``test_the_known_limits_pass`` pins both, so a change to that is seen;
5b. an ALL_CAPS NAME (not an attribute) only when every binding of it in the
   module is a module-level assignment of a literal (``ast.literal_eval``
   accepts it): a constant set in code. A local or an attribute is not;
6. calls to ``time.time()``, ``time.monotonic()``, ``time.perf_counter()``,
   ``frappe.utils.now()``/``now_datetime()``;
7. compositions of SAFE parts: f-strings (and their format specs), ``+``,
   ``%`` (left and right), ``"...".format(...)``, ``"sep".join(<SAFE
   iterable>)``, tuples/lists/sets/dicts, comprehensions with a SAFE
   element, ``x if c else y`` with SAFE branches, ``a or b``/``a and b``
   with SAFE operands, ``str``/``repr``/``sorted``/``list``/``tuple``/
   ``set``/``min``/``max``/``sum``
   of SAFE arguments, ``.lower()``/``.upper()``/``.strip()``/``.title()``/
   ``.keys()`` on a SAFE receiver, slicing of a SAFE value.

The ``extra=`` and ``msg=`` keyword values of a logger call (and ``sep=`` of
``print``) are checked as arguments are.

``sources`` walks every ``.py`` file of the package except the declared test
files: anything under a ``tests`` directory, and files named ``test_*.py``
or ``tests.py``.

Anything else is a finding. ``WAIVED`` holds the explicit per-line waivers
(``"path:line": reason``); it is empty.
"""

import ast
import os

LEVELS = {"debug", "info", "warning", "warn", "error", "critical", "log", "exception", "fatal"}
LOGGER_NAMES = {"logger", "log", "LOG", "LOGGER", "_logger", "_log", "_LOG", "logging"}

SAFE_IDS = {
    # ids and document names
    "name", "names", "docname", "doctype", "doctypes", "ref_doctype", "reference_doctype",
    "reference_name", "parent", "parenttype", "idx", "id", "ids", "uuid",
    "message_name", "channel_id", "channel", "request_id", "job_id", "ref", "refs",
    "error_ref", "trace_id", "folio", "so_name", "si_name", "dn_name", "qtn_name",
    "bom_name", "wo_name", "po_name", "pe_name", "doc_name", "item_code",
    "batch_no", "batch_id", "serial_no", "fieldname", "fieldnames", "field",
    "quotation_name", "golden_number", "room", "year", "dt", "event_name",
    "source_name", "job_name", "script_name",
    # the user id
    "user", "owner", "session_user", "modified_by",
    # route, status and label words
    "status", "status_code", "http_status", "docstatus", "route", "intent",
    "action", "stage", "state", "mode", "level", "kind", "method", "method_name",
    "event", "event_type", "message_type", "source_agent", "target_agent",
    "agent", "agent_name", "skill", "skill_name", "skill_id", "handler",
    "bot", "bot_name", "provider", "provider_name", "model", "model_name",
    "cause", "success", "ok", "enabled", "confidence", "tier", "phase",
    "module", "job_name", "queue", "lang", "language", "fmt", "scheme",
    # TASKS-501 A6: a field location set in code (AISettingsUnavailable.where),
    # the bug fingerprint (a hash) and its severity word
    "where", "fp", "fingerprint", "severity",
    # counts, sizes, durations
    "count", "total", "attempt", "attempts", "retries", "max_retries", "size",
    "length", "duration", "elapsed", "latency", "latency_ms", "timeout",
    "budget", "deadline", "delay", "seconds", "ms", "i", "n", "k",
    "page", "limit", "offset", "port", "pid", "remaining", "score",
    "similarity", "threshold",
    "iterations", "max_iterations", "autonomy", "autonomy_level",
    "suggested_autonomy", "currency",
}
# TASKS-493 R5: no identifier holding one of these is safe, whatever rule
# would pass it (``source_code``, ``auth_code``, ``session_id``, ...).
DENY_PARTS = (
    "secret", "token", "password", "passwd", "api_key", "apikey", "auth", "otp",
    "verification", "session", "cookie", "csrf", "signature",
    "source_code", "html", "body", "text", "content", "query", "prompt",
    "message", "description", "address", "email", "phone",
)
SAFE_SUFFIXES = (
    "_id", "_ids", "_count", "_len", "_length", "_ms", "_s", "_sec", "_secs",
    "_seconds", "_status", "_code", "_doctype", "_idx", "_ref", "_total",
    "_size", "_num", "_n", "_attempts", "_retries", "_elapsed", "_latency",
    "_flag", "_enabled", "_ok", "_mode", "_field", "_currency", "_weight",
    "_time", "_serial", "_path", "_prefix",
    "_minutes", "_port", "_strategy", "_provider", "_model", "_date",
    "_class",  # TASKS-501 A6: a class name (``cause_class``)
)
# Suffixes of a number (a count, a size, a duration): safe whatever the stem
# (``query_len``, ``body_size``); the other SAFE_SUFFIXES only without a
# DENY_PARTS stem (``source_code``, ``auth_code``, ``session_id`` are not).
COUNT_SUFFIXES = (
    "_count", "_len", "_length", "_ms", "_s", "_sec", "_secs", "_seconds", "_idx",
    "_total", "_size", "_num", "_n", "_attempts", "_retries", "_elapsed", "_latency",
    "_minutes",
)
SAFE_FUNCS = {"len", "bool", "isinstance", "callable", "hasattr", "id", "int", "float", "round", "abs"}
WRAP_FUNCS = {"str", "repr", "sorted", "list", "tuple",
              "set", "min", "max", "sum", "frozenset"}
SAFE_METHODS = {"lower", "upper", "strip", "title", "keys", "rstrip", "lstrip", "isoformat"}
TIME_CALLS = {"time.time", "time.monotonic", "time.perf_counter", "now", "now_datetime",
              "frappe.utils.now", "frappe.utils.now_datetime", "datetime.now",
              "datetime.datetime.now"}
# TASKS-501 A6: the keyword values of an Error Log row that are checked.
ERROR_ROW_KEYWORDS = ("title", "message", "reference_doctype", "reference_name")
# TASKS-501 A6: the class and frames of the exception, never its text.
SAFE_TRACE_CALLS = {"safe_trace", "error_rows.safe_trace",
                    # a word of the closed list ``retry.CAUSES``
                    "classify_cause", "retry.classify_cause",
                    # a document name cut to its series and numbers
                    "log_id", "app_log.log_id"}
TRACEBACK_PRINTS = {"print_exc", "print_exception", "print_stack", "print_tb", "print_last"}

# TASKS-501 A6: the Error Log rows of the bug reporter. Their title and body
# are built in a local from the bug row's own labels (bot and intent labels
# set in code, the fingerprint hash, the severity word, the environment
# label) and, for an alarm, the ticket and issue links the bug row holds;
# no request text and no exception text reaches them (TASKS-475 G.2). The
# detector reads no data flow, so these three calls are waived by line.
WAIVED = {
    "bug_reporter/collector.py:194": "labels, fingerprint, severity, class (TASKS-475 G.2)",
    "bug_reporter/tasks.py:340": "alarm subject and body from the bug row's labels and links",
}

# Operator tools: run by hand in a terminal (``bench execute`` or ``python``),
# printing to that terminal and to no log file. Not whitelisted, not in
# hooks.py, not enqueued. TASKS-501 A6 (VM3 note 2): three of them ARE
# imported by another module: ``cli/__init__.py`` re-exports
# ``so_lifecycle_scenario``, ``load_test_multi_agent`` and
# ``capture_golden_transcripts``; no module outside ``cli`` imports the
# ``cli`` package or any of the six, so the reach is the same
# (``test_operator_tools_are_unreachable`` checks all of this). Their output
# (a scenario's replies, a check's error) is what they are for.
OPERATOR_TOOLS = {
    "bug90_test.py",
    "cli/batch_pipeline_validation.py",
    "cli/capture_golden_transcripts.py",
    "cli/load_test_multi_agent.py",
    "cli/so_lifecycle_scenario.py",
    "scripts/verify_components.py",
}


SAFE_PREFIXES = ("n_", "num_", "len_", "total_", "use_", "is_", "has_", "should_", "needs_")


def safe_id(ident):
    """An id, a flag or a count, by name (no ALL_CAPS rule: see
    ``module_constants``)."""
    if ident in SAFE_IDS or ident.endswith(COUNT_SUFFIXES) or ident.startswith(SAFE_PREFIXES):
        return True
    low = ident.lower()
    if any(part in low for part in DENY_PARTS):
        return False
    return ident.endswith(SAFE_SUFFIXES)


def _is_literal(value):
    try:
        ast.literal_eval(value)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return False
    return True


def module_constants(tree):
    """TASKS-493 R5: the ALL_CAPS names every binding of which, in this
    module, is a module-level assignment of a literal."""
    literal = {}
    for node in getattr(tree, "body", []):
        if isinstance(node, ast.Assign) and _is_literal(node.value):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    literal[t.id] = literal.get(t.id, 0) + 1
        elif isinstance(node, ast.AnnAssign) and node.value is not None and _is_literal(node.value):
            if isinstance(node.target, ast.Name):
                literal[node.target.id] = literal.get(node.target.id, 0) + 1
    bindings = {}
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            names = [node.id]
        elif isinstance(node, ast.arg):
            names = [node.arg]
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [(a.asname or a.name).split(".")[0] for a in node.names]
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names = [node.name]
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names = [node.name]
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            names = [n for n in node.names]  # counted: a function rebinding it
        for n in names:
            bindings[n] = bindings.get(n, 0) + 1
    return frozenset(
        n for n, k in literal.items()
        if n.isupper() and not n.startswith("_") and len(n) > 1 and bindings.get(n) == k
    )


_CONSTS = frozenset()  # the module constants of the tree ``findings`` scans


def is_safe(e):
    if e is None:
        return True
    if isinstance(e, ast.Constant):
        return True
    if isinstance(e, ast.JoinedStr):
        return all(is_safe(v) for v in e.values)
    if isinstance(e, ast.FormattedValue):
        return is_safe(e.value) and is_safe(e.format_spec)
    if isinstance(e, (ast.Tuple, ast.List, ast.Set)):
        return all(is_safe(x) for x in e.elts)
    if isinstance(e, ast.Dict):
        return all(is_safe(k) for k in e.keys) and all(is_safe(v) for v in e.values)
    if isinstance(e, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
        return is_safe(e.elt)
    if isinstance(e, ast.DictComp):
        return is_safe(e.key) and is_safe(e.value)
    if isinstance(e, ast.Starred):
        return is_safe(e.value)
    if isinstance(e, (ast.Compare,)):
        return True
    if isinstance(e, ast.UnaryOp):
        return isinstance(e.op, (ast.Not, ast.USub, ast.UAdd)) or is_safe(e.operand)
    if isinstance(e, ast.BinOp):
        if isinstance(e.op, (ast.Add, ast.Mod, ast.Mult, ast.Sub, ast.BitOr, ast.BitAnd, ast.BitXor)):
            return is_safe(e.left) and is_safe(e.right)  # R5: set - set keeps the elements
        return True  # /, //, **, <<, >> raise on text and on collections
    if isinstance(e, ast.BoolOp):
        return all(is_safe(v) for v in e.values)
    if isinstance(e, ast.IfExp):
        return is_safe(e.body) and is_safe(e.orelse)
    if isinstance(e, ast.Name):
        return e.id == "__name__" or safe_id(e.id) or e.id in _CONSTS
    if isinstance(e, ast.Attribute):
        return e.attr == "__name__" or safe_id(e.attr)
    if isinstance(e, ast.Subscript):
        key = e.slice
        if isinstance(key, ast.Slice):
            return is_safe(e.value)
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            return safe_id(key.value)
        if isinstance(key, ast.Constant) and isinstance(key.value, int):
            return is_safe(e.value)
        return False
    if isinstance(e, ast.Call):
        f = e.func
        dotted = ast.unparse(f)
        if isinstance(f, ast.Name) and f.id in SAFE_FUNCS:
            return True
        if dotted in TIME_CALLS or dotted in SAFE_TRACE_CALLS:
            return True
        if isinstance(f, ast.Name) and f.id == "getattr" and len(e.args) >= 2:
            key = e.args[1]
            return (isinstance(key, ast.Constant) and isinstance(key.value, str)
                    and safe_id(key.value) and all(is_safe(a) for a in e.args[2:]))
        if isinstance(f, ast.Name) and f.id == "_" and not e.keywords:
            return all(is_safe(a) for a in e.args)  # TASKS-501 A6: a translated SAFE text
        if isinstance(f, ast.Name) and f.id in WRAP_FUNCS:
            return all(is_safe(a) for a in e.args) and all(is_safe(k.value) for k in e.keywords)
        if isinstance(f, ast.Attribute):
            if f.attr == "get" and e.args:
                key = e.args[0]
                return (isinstance(key, ast.Constant) and isinstance(key.value, str)
                        and safe_id(key.value) and all(is_safe(a) for a in e.args[1:]))
            if f.attr in SAFE_METHODS and not e.args:
                return is_safe(f.value)
            if f.attr == "join" and isinstance(f.value, ast.Constant):
                return all(is_safe(a) for a in e.args)
            if f.attr == "format" and isinstance(f.value, ast.Constant):
                return all(is_safe(a) for a in e.args) and all(is_safe(k.value) for k in e.keywords)
        return False
    return False


def _is_logger(value):
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == "app_logger":
        return True
    if isinstance(value, ast.Name) and value.id in LOGGER_NAMES:
        return True
    if isinstance(value, ast.Call) and ast.unparse(value.func) in ("logging.getLogger", "frappe.logger"):
        return True
    return isinstance(value, ast.Attribute) and value.attr in LOGGER_NAMES


def classify(node):
    """None, or the kind of log call this node is."""
    if not isinstance(node, ast.Call):
        return None
    f = node.func
    if isinstance(f, ast.Name) and f.id == "print":
        return "print"
    if isinstance(f, ast.Name) and f.id == "log_error":
        return "error_row"  # TASKS-501 A6
    if not isinstance(f, ast.Attribute):
        return None
    if f.attr == "log_error":
        return "error_row"  # TASKS-501 A6: error_rows.log_error, frappe.log_error
    dotted = ast.unparse(f)
    if dotted in ("sys.stderr.write", "sys.stdout.write"):
        return "stream"
    if dotted == "warnings.warn":
        return "warn"
    if isinstance(f.value, ast.Name) and f.value.id == "traceback" and f.attr in TRACEBACK_PRINTS:
        return "traceback"
    if f.attr in LEVELS and _is_logger(f.value):
        return "logger"
    return None


def findings(rel, tree):
    global _CONSTS
    _CONSTS = module_constants(tree)
    out = []
    for node in ast.walk(tree):
        kind = classify(node)
        if not kind:
            continue
        where = f"{rel}:{node.lineno}"
        if where in WAIVED:
            continue
        if kind == "traceback":
            out.append(f"{where} traceback print")
            continue
        if kind == "logger":
            if node.func.attr == "exception":
                out.append(f"{where} .exception() attaches a traceback")
            for kw in node.keywords:
                if kw.arg in ("exc_info", "stack_info") and not (
                    isinstance(kw.value, ast.Constant) and kw.value.value in (False, None)
                ):
                    out.append(f"{where} {kw.arg}= attaches a traceback")
        args = list(node.args)
        if kind == "print":
            args += [kw.value for kw in node.keywords if kw.arg == "sep"]
        if kind == "logger":
            args += [kw.value for kw in node.keywords if kw.arg in ("extra", "msg")]
        if kind == "error_row":
            args += [kw.value for kw in node.keywords if kw.arg in ERROR_ROW_KEYWORDS]
        for a in args:
            if not is_safe(a):
                out.append(f"{where} {{{ast.unparse(a)[:80]}}}")
    return out


def is_test_file(name):
    """The declared exemption by file name: ``test_*.py`` and ``tests.py``."""
    return name.startswith("test_") or name == "tests.py"


def sources(pkg):
    for dp, dn, fn in os.walk(pkg):
        dn[:] = sorted(d for d in dn if d not in ("tests", "__pycache__"))
        for f in sorted(fn):
            if f.endswith(".py") and not is_test_file(f):
                p = os.path.join(dp, f)
                with open(p, encoding="utf-8") as fh:
                    yield os.path.relpath(p, pkg), ast.parse(fh.read(), p)


def scan_package(pkg):
    out = []
    for rel, tree in sources(pkg):
        if rel not in OPERATOR_TOOLS:
            out += findings(rel, tree)
    return out
