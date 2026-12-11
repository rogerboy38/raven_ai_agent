"""TASKS-493 A1 (VM3 major 1): every route to a log is built from an
allowlist of safe forms, not checked against a list of variable names.

The detector is ``tests/t493_log_allowlist.py`` (its docstring states the
allowlist). It walks the whole package (tests excluded) and fails on:

- any call on the app logger, a stdlib logger or ``logging`` itself, any
  ``print``, ``sys.stderr.write``/``sys.stdout.write`` and
  ``warnings.warn`` whose message or arguments use anything outside the
  allowlist;
- any traceback attached to a log line (``exc_info``, ``stack_info``,
  ``.exception``) or printed (``traceback.print_*``).

The per-line waiver list holds the bug reporter's two Error Log rows
(TASKS-501 A6). Six operator tools (run by hand in a
terminal, never by the web or a worker) are outside the walk; the last test
proves they are unreachable from the app: not whitelisted, not named in
hooks.py, not enqueued, not imported by any other module (the ``cli``
package's ``__init__`` re-exports them, and nothing outside ``cli`` imports
that package).

Other routes checked here: no module lowers a library logger below WARNING,
calls ``logging.basicConfig`` or adds a handler.
"""

import ast
import os
import re

import pytest

import t493_log_allowlist as allow

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "raven_ai_agent")


def test_every_log_route_of_the_package_is_built_from_safe_forms():
    assert allow.scan_package(PKG) == []


def test_no_waiver():
    # TASKS-501 A6: Error Log rows are now a route; the bug reporter's two
    # rows are the only waivers (tests/test_t501_a6_minors.py pins them)
    assert set(allow.WAIVED) == {"bug_reporter/collector.py:194", "bug_reporter/tasks.py:340"}


POSITIVES = [
    'app_logger().info(f"Web search for: {search_terms}")',
    'app_logger().info(f"Searching address for: {supplier_name}")',
    'app_logger().info(f"Update: qtn_match={qtn_match}")',
    'app_logger().warning(f"Auto-submit failed for {dn.name}: {submit_err}")',
    'app_logger().warning(f"warnings: {fix_errors}")',
    'app_logger().error(f"Error: {traceback.format_exc()}")',
    'app_logger().error("failed: " + str(e))',
    'app_logger().error("failed: %s", exc)',
    'app_logger().info("x {}".format(query))',
    'logger.info(f"{query[:50]}")',
    'app_logger().info(f"row: {row[key]}")',  # a key that is not a constant
    'logging.getLogger(__name__).info(text)',
    'logging.info(msg)',
    'self.logger.debug(f"{doc.content}")',
    'log.info(f"{d[\'value\']}")',
    'log.info(f"{d.get(\'description\')}")',
    'log.info(", ".join(words))',
    'log.info(f"{sorted(result)}")',
    'log.info(f"{getattr(doc, \'customer\', None)}")',
    'log.info(f"{x.customer_address}")',
    'log.info(f"{a if c else b}")',
    'log.info(f"{s * 2}")',
    'print(f"result: {result}")',
    'print(response)',
    'print("a", sep=text)',
    'sys.stderr.write(f"{e}")',
    'sys.stdout.write(body)',
    'warnings.warn(f"bad {value}")',
    'log.info(f"{repr(e)}")',
    'log.info(f"{original_so_name}")',
    'app_logger().info(f"[x] {name.lower() if 0 else payload}")',
    # TASKS-493 R5 (the second reader's survivors and the tighter rules)
    'def f(supplier_name):\n    SUPPLIER = supplier_name\n    app_logger().info(f"{SUPPLIER}")',
    'SUPPLIER = supplier_name\napp_logger().info(f"{SUPPLIER}")',
    'TAG = "x"\ndef f(v):\n    global TAG\n    TAG = v\napp_logger().info(f"{TAG}")',
    'app_logger().info(f"{self.SUPPLIER} {cfg.DEFAULT}")',
    'app_logger().info(f"warnings: {set(errs) - set()}")',
    'app_logger().info(f"{a | b}")',
    'app_logger().info(f"{a & b}")',
    'app_logger().info(f"{a ^ b}")',
    'app_logger().info(f"{failed}") if (failed := str(err)) else None',
    'app_logger().info(f"{query.lower()}")',
    'app_logger().info(f"{text.strip()} {payload.keys()}")',
    'app_logger().info("x", extra={"q": query})',
    'app_logger().info(msg=query)',
]


# TASKS-493 R5: each generic word alone (a name, an attribute, a key), and
# each suffix-matched identifier with a secret or free-text stem.
GENERIC = ["failed", "missing", "expected", "actual", "created", "updated", "fixed",
           "skipped", "deleted", "processed", "inserted", "usage", "tokens", "sender", "waited"]
POSITIVES += [f'app_logger().info(f"{{{w}}}")' for w in GENERIC]
POSITIVES += [f'app_logger().info(f"{{x.{w}}}")' for w in GENERIC]
POSITIVES += [f'app_logger().info(d["{w}"])' for w in GENERIC]
POSITIVES += [f'app_logger().info(r.get("{w}"))' for w in GENERIC]
POSITIVES += [f'app_logger().info(f"{{{w}}}")' for w in
              ("source_code", "auth_code", "session_id", "api_key_id", "body_status",
               "query_ref", "text_ref", "message_id_secret_code", "verification_code")]


def test_the_detector_flags_every_positive():
    for src in POSITIVES:
        tree = ast.parse(src)
        assert allow.findings("x.py", tree), src


NEGATIVES = [
    'app_logger().info("plain")',
    'app_logger().info(f"[x] {len(query)} chars, {type(e).__name__}, {e.__class__.__name__}")',
    'app_logger().info(f"{doc.name} {doc.doctype} {frappe.session.user} {ref} {request_id}")',
    'app_logger().info(f"{so_name} {qtn_name} {item_code} {channel_id} {message_name}")',
    'app_logger().info(f"{status} {route} {provider} {model} {bot_name}")',
    'app_logger().info(f"{attempts} {count} {latency_ms} {elapsed:.2f} {round(time.monotonic() - t0, 2)}")',
    'app_logger().info(f"{n_rows} {total_items} {is_confirm} {has_issues} {fix_mode}")',
    'app_logger().info("%s %d", doc.name, len(rows))',
    'app_logger().info("a {} b".format(doc.name))',
    'app_logger().info(f"{d.get(\'success\')} {d[\'status\']} {getattr(doc, \'name\', \'-\')}")',
    'app_logger().info(", ".join(r.name for r in rows))',
    'TAG = "[x]"\napp_logger().info(f"{TAG}: {int(value)} {bool(result)} {x in y} {not z}")',
    'app_logger().info(f"{len(x) if x else 0} {so.name or \'-\'}")',
    'app_logger().info(f"{e.status_code} {resp.status_code}")',
    'TAG = "[x]"\nprint(f"{TAG}: total {len(SCRIPT_NAMES)}")',
    'LIMITS: tuple = (1, 2)\napp_logger().info(f"{LIMITS} {n_rows - len(x)} {count | 1}")',
    'app_logger().info(f"{query_len} {text_length} {body_size} {len(failed)}")',
    'app_logger().info("x", extra={"ref": ref})',
    'app_logger().warning("x", exc_info=False)',
]


def test_the_detector_passes_the_safe_forms():
    for src in NEGATIVES:
        tree = ast.parse(src)
        assert allow.findings("x.py", tree) == [], src


def test_sources_cover_every_file_but_the_declared_test_files():
    """TASKS-493 R5: the walk misses no production file. Compared with a
    plain filesystem walk minus the declared exemptions (any ``tests``
    directory, ``test_*.py``, ``tests.py``)."""
    walked = set()
    for dp, dn, fn in os.walk(PKG):
        for f in fn:
            if not f.endswith(".py"):
                continue
            rel = os.path.relpath(os.path.join(dp, f), PKG)
            parts = rel.split(os.sep)
            if "tests" in parts[:-1] or f.startswith("test_") or f == "tests.py":
                continue
            walked.add(rel)
    scanned = [rel for rel, _ in allow.sources(PKG)]
    assert len(scanned) == len(set(scanned))
    assert set(scanned) == walked
    assert any(r.startswith("agents" + os.sep) for r in scanned)


# TASKS-493 R10: route and status words (a closed set in code) are trusted
# by name, as are count-suffix names; the detector reads no data flow.
ROUTE_WORDS = ["intent", "action", "event", "state", "kind", "handler", "field", "addr_field", "so_field"]
KNOWN_LIMITS = [
    'def f(request):\n    intent = request.get("q")\n    app_logger().info(f"{intent}")',
    'def f(supplier_name):\n    supplier_len = supplier_name\n    app_logger().info(f"{supplier_len}")',
]


def test_route_and_status_words_are_trusted_by_name():
    for w in ROUTE_WORDS:
        for src in (f'app_logger().info(f"{{{w}}}")', f'app_logger().info(f"{{x.{w}}}")',
                    f'app_logger().info(d["{w}"])'):
            assert allow.findings("x.py", ast.parse(src)) == [], src


def test_the_known_limits_pass():
    """Documented, not wanted: a request value bound to a trusted name."""
    for src in KNOWN_LIMITS:
        assert allow.findings("x.py", ast.parse(src)) == [], src


@pytest.mark.parametrize("name,exempt", [
    ("test_x.py", True), ("tests.py", True), ("testing_tools.py", False),
    ("tests_util.py", False), ("test.py", False), ("tasks.py", False), ("latest.py", False),
])
def test_only_the_declared_test_file_names_are_exempt(name, exempt):
    assert allow.is_test_file(name) is exempt


def test_a_testing_module_is_scanned(tmp_path):
    """TASKS-493 R10 (the reader's S19): a production module whose name only
    starts with "test" is walked and its log lines are checked."""
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "testing_tools.py").write_text('app_logger().info(f"{query}")\n', encoding="utf-8")
    (pkg / "test_x.py").write_text('app_logger().info(f"{query}")\n', encoding="utf-8")
    assert [rel for rel, _ in allow.sources(str(pkg))] == ["testing_tools.py"]
    assert len(allow.scan_package(str(pkg))) == 1


def test_operator_tools_exist():
    for rel in allow.OPERATOR_TOOLS:
        assert os.path.isfile(os.path.join(PKG, rel)), rel


def _module_of(rel):
    return "raven_ai_agent." + rel[: -len(".py")].replace("/", ".")


def test_operator_tools_are_unreachable():
    hooks = open(os.path.join(PKG, "hooks.py"), encoding="utf-8").read()
    mods = {_module_of(rel): rel for rel in allow.OPERATOR_TOOLS}
    leaves = {m.rsplit(".", 1)[-1] for m in mods}
    for mod, rel in mods.items():
        src = open(os.path.join(PKG, rel), encoding="utf-8").read()
        assert "frappe.whitelist" not in src, rel
        assert mod not in hooks, rel
    for dp, dn, fn in os.walk(PKG):
        dn[:] = [d for d in dn if d not in ("tests", "__pycache__")]
        for f in fn:
            if not f.endswith(".py"):
                continue
            p = os.path.join(dp, f)
            rel = os.path.relpath(p, PKG)
            if rel in allow.OPERATOR_TOOLS or rel == os.path.join("cli", "__init__.py"):
                continue  # the cli package's own re-exports (checked below)
            src = open(p, encoding="utf-8").read()
            assert not re.search(r"raven_ai_agent\.cli\b|from raven_ai_agent import cli", src), rel
            for mod in mods:
                assert mod not in src, (rel, mod)  # an enqueue string or an import
            tree = ast.parse(src, p)
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    names = {a.name for a in node.names}
                    assert not (names & leaves and node.module.endswith(("cli", "scripts"))), (
                        rel,
                        node.lineno,
                    )


def test_no_module_lowers_a_logger_or_adds_a_handler():
    found = []
    for rel, tree in allow.sources(PKG):
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = ast.unparse(node.func)
            if name.endswith(("basicConfig", "addHandler", "dictConfig", "fileConfig")):
                found.append(f"{rel}:{node.lineno} {name}")
            if name.endswith("setLevel"):
                arg = ast.unparse(node.args[0]) if node.args else ""
                if not re.search(r"WARNING|ERROR|CRITICAL", arg):
                    found.append(f"{rel}:{node.lineno} setLevel({arg})")
    assert found == []
