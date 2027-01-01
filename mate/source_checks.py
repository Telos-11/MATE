"""Check a custom app's source files without running generated Python or JavaScript."""

from __future__ import annotations

import ast
import re
import sqlite3
import time
from contextlib import closing
from html.parser import HTMLParser

from tree_sitter import Parser

from .domain import BadOutput, Correctable
from .record_views import JAVASCRIPT

_FILES = {"server.py", "schema.sql", "index.html", "app.js"}


class _Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.viewport = False
        self.styles = []
        self.in_style = False
        self.scripts = []
        self.body = False
        self.closed = False
        self.ids = set()
        self.elements = {}
        self.trailing = False
        self.label = None
        self.labels = set()
        self.fields = {}
        self.duplicate = False

    def handle_starttag(self, tag, attrs):
        self.trailing |= self.closed
        attrs = {k: (v or "").strip() for k, v in attrs}
        if attrs.get("id"):
            self.duplicate |= attrs["id"] in self.ids
            self.ids.add(attrs["id"])
            self.elements[attrs["id"]] = attrs
        if tag == "label":
            self.label = attrs.get("for", "")
            if self.label:
                self.labels.add(self.label)
        if tag in {"input", "textarea", "select"} and attrs.get("id"):
            if self.label == "":
                self.labels.add(attrs["id"])
            self.fields[attrs["id"]] = attrs.get("aria-labelledby", "").split()
        if tag == "meta" and attrs.get("name", "").lower() == "viewport":
            self.viewport |= bool(attrs.get("content"))
        elif tag == "script":
            src = attrs.get("src", "").split("?", 1)[0].split("#", 1)[0]
            self.scripts.append(src)
        elif tag == "style":
            self.in_style = True
        elif tag == "body":
            self.body = True

    def handle_data(self, data):
        if self.closed and data.strip():
            self.trailing = True
        if self.in_style:
            self.styles.append(data)

    def handle_endtag(self, tag):
        if tag == "label":
            self.label = None
        if tag == "style":
            self.in_style = False
        elif tag == "html":
            self.closed = True


def visibility_hints(html, control):
    """Carry only known hiding declarations across the CSS-free script handoff.

    This is a hint for the builder. Chromium still decides whether the
    message is actually visible after a write, including the full cascade.
    """
    page = _Page()
    page.feed(html)
    page.close()
    if control not in page.elements:
        return []
    attrs = page.elements[control]
    selectors = {"#" + control, *("." + c for c in attrs.get("class", "").split())}
    flags = {"hidden attribute"} if "hidden" in attrs else set()
    declarations = [attrs.get("style", "")]
    for css in page.styles:
        css = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)
        for rule in css.split("}"):
            names, _, body = rule.rpartition("{")
            if any(n.strip() in selectors for n in names.split(",")):
                declarations.append(body)
    for block in declarations:
        for item in block.lower().split(";"):
            prop, _, value = item.partition(":")
            flag = prop.strip() + ":" + value.split("!")[0].strip()
            if flag in {"display:none", "visibility:hidden", "opacity:0"}:
                flags.add(flag)
    return sorted(flags)


def check_html(html, required_ids=(), field_ids=()):
    page = _Page()
    try:
        page.feed(html)
        page.close()
    except (ValueError, AssertionError):
        raise BadOutput("Could not parse index.html.") from None
    if not page.body or not page.closed or not page.viewport:
        raise BadOutput(
            "Return a complete index.html with a body and viewport meta tag."
        )
    issues = []
    if page.trailing:
        issues.append(
            "End the document at the closing html tag. Omit Markdown fences and trailing prose."
        )
    if page.duplicate:
        issues.append("Use each static id exactly once.")
    if any(
        field not in page.fields
        or (
            field not in page.labels
            and not any(ref in page.ids and ref != field for ref in page.fields[field])
        )
        for field in field_ids
    ):
        issues.append(
            "Give each form input a persistent label linked to its id. Placeholders disappear while typing."
        )
    if issues:
        raise Correctable(" ".join(issues))
    if not any("{" in css and "}" in css for css in page.styles):
        raise BadOutput("Include CSS rules in a style block in index.html.")
    if len(page.scripts) != 1 or page.scripts[0] not in (
        "app.js",
        "./app.js",
        "/app.js",
    ):
        raise BadOutput("Load app.js once as the only script in index.html.")
    if "@@MATE_SPEC@@" in html or "const mateSpec =" in html:
        raise BadOutput("Create a custom interface without MATE's built-in app shell.")
    if set(required_ids) - page.ids:
        raise BadOutput(
            "index.html is missing controls from the approved interface plan."
        )


def check_script(script):
    if "const mateSpec =" in script:
        raise BadOutput("Create a custom interface without MATE's built-in app shell.")
    tree = Parser(JAVASCRIPT).parse(script.encode())
    if tree.root_node.has_error or not any(
        node.type != "comment" for node in tree.root_node.named_children
    ):
        raise BadOutput("app.js is empty or has a JavaScript syntax error.")
    pending = [tree.root_node]
    while pending:
        node = pending.pop()
        if node.type == "call_expression":
            fn = node.child_by_field_name("function")
            if fn and fn.text in (b"fetch", b"window.fetch", b"globalThis.fetch"):
                return
        pending.extend(node.named_children)
    raise BadOutput("app.js must call fetch to connect to the custom backend.")


def declarations(files):
    """Provide bounded source facts even when the middle of a file is omitted."""
    python = ast.parse(files["server.py"])
    py_names = [
        n.name
        for n in ast.walk(python)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    script = Parser(JAVASCRIPT).parse(files["app.js"].encode())
    nodes = [script.root_node]
    js_names = []
    while nodes:
        node = nodes.pop()
        if (
            node.type
            in {
                "function_declaration",
                "method_definition",
                "generator_function_declaration",
            }
            or node.type == "variable_declarator"
            and getattr(node.child_by_field_name("value"), "type", None)
            in {"arrow_function", "function_expression"}
        ):
            name = node.child_by_field_name("name")
        else:
            name = None
        if name and name.type in {"identifier", "property_identifier"}:
            js_names.append(name.text.decode())
        nodes.extend(reversed(node.named_children))

    def compact(names):
        result = []
        remaining = 370
        for name in dict.fromkeys(names):
            cost = len(name.encode()) + 4
            if cost <= remaining:
                remaining -= cost
                result.append(name)
        return result

    return {"server.py": compact(py_names), "app.js": compact(js_names)}


def http_methods(contract):
    return sorted(
        {
            "GET",
            *re.findall(r"\b(GET|HEAD|POST|PUT|PATCH|DELETE)\s+/", contract.upper()),
        }
    )


def _metadata_only(method):
    """Allow a handler to set a version label and delegate initialization."""
    if not method.body:
        return False
    *before, last = method.body
    return (
        all(
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Attribute)
            and isinstance(stmt.targets[0].value, ast.Name)
            and stmt.targets[0].value.id == "self"
            and stmt.targets[0].attr in {"server_version", "sys_version"}
            and isinstance(stmt.value, ast.Constant)
            and isinstance(stmt.value.value, str)
            for stmt in before
        )
        and isinstance(last, ast.Expr)
        and isinstance(last.value, ast.Call)
        and ast.unparse(last.value.func) == "super().__init__"
    )


def check_backend(source, required_methods=(), *, require_origin=False):
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        raise BadOutput("Python syntax failed in server.py.") from None
    if require_origin:
        # A structural safeguard only. Seeing both names is not proof of enforcement.
        literals = {
            n.value.lower()
            for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)
        }
        if not {"host", "origin"} <= literals:
            raise BadOutput(
                "No explicit Host and Origin checks found. Validate both for same-origin access before processing requests."
            )
    imports = set()
    paths = set()
    calls = set()
    methods = set()
    addresses = []
    constants = {}
    servers = {"HTTPServer", "ThreadingHTTPServer", "TCPServer", "ThreadingTCPServer"}
    for definition in tree.body:
        if (
            isinstance(definition, ast.ClassDef)
            and any(
                getattr(base, "attr", getattr(base, "id", None))
                == "BaseHTTPRequestHandler"
                for base in definition.bases
            )
            and any(
                isinstance(method, ast.FunctionDef)
                and method.name == "__init__"
                and not _metadata_only(method)
                for method in definition.body
            )
        ):
            raise BadOutput(
                "Initialize SQLite before the server starts, outside the request handler constructor."
            )
        if isinstance(definition, ast.ClassDef) and any(
            getattr(base, "attr", getattr(base, "id", None)) in servers
            for base in definition.bases
        ):
            servers.add(definition.name)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.add(node.module)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            paths.add(node.value.replace("\\", "/").rsplit("/", 1)[-1])
        elif isinstance(node, ast.FunctionDef):
            methods.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    constants[target.id] = node.value
        elif isinstance(node, ast.Call):
            name = getattr(node.func, "attr", getattr(node.func, "id", None))
            calls.add(name)
            if (
                name == "send_header"
                and len(node.args) >= 2
                and all(isinstance(arg, ast.Constant) for arg in node.args[:2])
                and str(node.args[0].value).lower() == "access-control-allow-origin"
                and str(node.args[1].value).strip() == "*"
            ):
                raise BadOutput(
                    "The local API allows every origin. Remove the wildcard CORS header. Only the local page needs access."
                )
            if name == "open":
                args = node.args[1:] if isinstance(node.func, ast.Name) else node.args
                modes = [
                    *args[:1],
                    *(k.value for k in node.keywords if k.arg == "mode"),
                ]
                if any(
                    isinstance(m, ast.Constant)
                    and isinstance(m.value, str)
                    and set(m.value) & set("wax+")
                    for m in modes
                ):
                    raise BadOutput(
                        "Open the SQLite file with sqlite3.connect. Only read static files in server.py."
                    )
            if name in servers:
                addresses.extend(
                    node.args[:1]
                    or [k.value for k in node.keywords if k.arg == "server_address"]
                )
    if (
        any(name == "mate" or name.startswith("mate.") for name in imports)
        or "app_shell.html" in paths
    ):
        raise BadOutput("The custom backend must be independent of MATE.")
    if "sqlite3" not in imports or "schema.sql" not in paths:
        raise BadOutput("server.py must import sqlite3 and reference schema.sql.")
    missing = [m for m in required_methods if "do_" + m not in methods]
    if missing:
        raise BadOutput(
            "server.py is missing a method from the API plan. Required "
            + ", ".join(missing)
            + "."
        )
    if "SimpleHTTPRequestHandler" in calls or any(
        isinstance(node, ast.ClassDef)
        and any(
            getattr(base, "attr", getattr(base, "id", None))
            == "SimpleHTTPRequestHandler"
            for base in node.bases
        )
        for node in ast.walk(tree)
    ):
        raise BadOutput(
            "Use BaseHTTPRequestHandler in server.py and serve only named files."
        )
    if (
        "executescript" not in calls
        or "serve_forever" not in calls
        or "do_GET" not in methods
    ):
        raise BadOutput(
            "server.py must load the schema with executescript and implement a running HTTP service."
        )

    # This is a consistency check on conventional server constructors, not isolation.
    def resolve(expr):
        return constants.get(expr.id) if isinstance(expr, ast.Name) else expr

    if not addresses:
        raise BadOutput("Use a standard Python HTTPServer in server.py.")
    for address in addresses:
        pair = resolve(address)
        if isinstance(pair, ast.Tuple) and len(pair.elts) == 2:
            host = resolve(pair.elts[0])
            if isinstance(host, ast.Constant) and host.value in {
                "127.0.0.1",
                "localhost",
                "::1",
            }:
                continue
        raise BadOutput(
            "Use an explicit loopback address such as 127.0.0.1 in server.py."
        )


# This is deliberately a schema loader, not a general SQL runner. SQLite writes
# sqlite_master and reindexes as part of ordinary CREATE TABLE and CREATE INDEX.
_DDL = {
    sqlite3.SQLITE_CREATE_TABLE,
    sqlite3.SQLITE_CREATE_INDEX,
    sqlite3.SQLITE_REINDEX,
    sqlite3.SQLITE_READ,
    sqlite3.SQLITE_TRANSACTION,
}
_FUNCTIONS = {
    "abs",
    "coalesce",
    "current_date",
    "current_time",
    "current_timestamp",
    "date",
    "datetime",
    "ifnull",
    "instr",
    "json_valid",
    "length",
    "lower",
    "ltrim",
    "max",
    "min",
    "nullif",
    "round",
    "rtrim",
    "strftime",
    "substr",
    "time",
    "trim",
    "typeof",
    "unixepoch",
    "upper",
}


def _authorize(action, arg1, arg2, database, _trigger):
    if database not in (None, "main"):
        return sqlite3.SQLITE_DENY
    allowed = (
        action in _DDL
        or (
            action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE)
            and arg1 == "sqlite_master"
        )
        or (
            action == sqlite3.SQLITE_PRAGMA
            and arg1.lower() == "foreign_keys"
            and (arg2 or "").lower() in {"1", "on", "true", "yes"}
        )
        or (action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() in _FUNCTIONS)
    )
    return sqlite3.SQLITE_OK if allowed else sqlite3.SQLITE_DENY


def check_schema(source):
    deadline = time.monotonic() + 1.0
    ticks = 0

    def interrupted():
        nonlocal ticks
        ticks += 1
        return ticks > 5000 or time.monotonic() >= deadline

    try:
        with closing(sqlite3.connect(":memory:")) as db:
            db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 512_000)
            db.setlimit(sqlite3.SQLITE_LIMIT_VDBE_OP, 20_000)
            db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 128)
            db.setlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 64)
            db.executescript(
                "PRAGMA temp_store=MEMORY; PRAGMA trusted_schema=OFF;"
                "PRAGMA foreign_keys=ON; PRAGMA max_page_count=1024;"
            )
            db.set_progress_handler(interrupted, 100)
            db.set_authorizer(_authorize)
            db.executescript(source)
            if db.in_transaction:
                raise BadOutput("Finish the transaction in schema.sql with COMMIT.")
            # Startup loads the schema on the existing database. Reapply it under
            # the same restrictions and shared execution budget, without a reset.
            try:
                db.executescript(source)
            except sqlite3.Error:
                raise BadOutput(
                    "schema.sql failed on the second startup. Use IF NOT EXISTS for every table and index."
                ) from None
            db.set_authorizer(None)
            count = db.execute(
                "SELECT count(*) FROM sqlite_schema WHERE type='table' "
                "AND name NOT GLOB 'sqlite_*'"
            ).fetchone()[0]
            if interrupted():
                raise BadOutput("schema.sql exceeded the schema check time limit.")
            if not count:
                raise BadOutput(
                    "schema.sql must create at least one application table."
                )
            return count
    except sqlite3.OperationalError as exc:
        if "check" in str(exc).lower() and "syntax" in str(exc).lower():
            raise Correctable(
                "SQLite rejected a CHECK constraint. Put each CHECK inside the table definition next to its column, before the closing parenthesis."
            ) from None
        raise BadOutput(
            "schema.sql failed the in-memory SQLite check. Define only tables and indexes without inserting data."
        ) from None
    except (sqlite3.Error, MemoryError, ValueError):
        raise BadOutput(
            "schema.sql failed the in-memory SQLite check. Define only tables and indexes without inserting data."
        ) from None


def recheck(files, probe):
    """Independently surface current checks on old exports without editing them."""
    if set(files) != _FILES:
        return ["This version is missing a required project file."]
    warnings = []
    for validator, key, args in (
        (check_backend, "server.py", ()),
        (check_html, "index.html", ((), probe.fields if probe else ())),
        (check_schema, "schema.sql", ()),
        (check_script, "app.js", ()),
    ):
        try:
            validator(files[key], *args)
        except BadOutput as exc:
            warnings.append(key + " · " + str(exc))
    return warnings


def check(files: dict[str, str]) -> list[str]:
    """Run after artifact.check has validated paths, total size and Python syntax."""
    if set(files) != _FILES:
        raise BadOutput("Return exactly server.py, schema.sql, index.html and app.js.")
    check_backend(files["server.py"])
    check_html(files["index.html"])
    check_script(files["app.js"])
    count = check_schema(files["schema.sql"])
    return [
        "SQLite schema loader and loopback HTTP server structure",
        "Browser fetch call in app.js",
        "Viewport, inline CSS and app.js link",
        "JavaScript syntax",
        f"SQLite schema applied twice to the same in-memory database ({count} {'table' if count == 1 else 'tables'})",
    ]
