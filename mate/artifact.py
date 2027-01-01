import ast
import io
import os
import stat
import subprocess
import zipfile
from html.parser import HTMLParser
from pathlib import Path

from tree_sitter import Parser, Query, QueryCursor

from . import source_checks
from .domain import BadOutput, valid_path, validate_files
from .preview import app_document
from .providers import HIDDEN, executable
from .record_views import JAVASCRIPT, check_record_views

RECORD_DOM = (
    "Build the record list entirely with DOM methods. No HTML strings in JavaScript. "
    "Use this pattern with the actual fields and controls requested: "
    "list.replaceChildren(); for (const record of records) { "
    "const row = document.createElement('li'); "
    "const label = document.createElement('span'); label.textContent = record.title; "
    "row.append(label); list.append(row); } "
    "Use createElement for controls in dynamic rows too. Set their properties directly. "
    "Attach addEventListener handlers using record.id."
)


APP_CONTRACT = """A local Python and SQLite server is included automatically. Write a single self-contained index.html only.
Use fetch('/api/records') GET -> array of flat objects with numeric id, POST JSON object -> saved object with id.
PATCH /api/records/{id} with JSON fields -> updated object. DELETE /api/records/{id} -> {"id":number}.
Use Content-Type application/json for POST and PATCH, check failures, load data on start and update the UI after saves.
Build rows with document.createElement and assign record values to textContent. Clear lists with replaceChildren().
Keep a single source of truth. Reload the list from GET after each successful change instead of maintaining a second array.
Do not generate rows with innerHTML, outerHTML or insertAdjacentHTML. Give each input a visible label.
Implement all four operations even when the brief is short. Never persist records in browser storage. No other endpoints."""
SITE_CONTRACT = """Write a single self-contained index.html with inline style and JS. No external resources, navigation,
forms that submit off-page, iframes, popups, or browser dialogs. Preview has no access to localStorage.
Use semantic accessible controls, polished responsive layout, deliberate typography, visible states, and no inert buttons.
Never insert user text as raw HTML. No inline event attributes. Use event listeners and handle keyboard navigation."""


class Document(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = set()
        self.scripts = []
        self.inside = False
        self.html = False
        self.closed = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "html":
            self.html = True
        if tag in {"object", "embed", "iframe", "base", "link", "frame"} or (
            tag == "meta" and "http-equiv" in attrs
        ):
            raise BadOutput("Remove frames, external dependencies and HTTP directives.")
        if tag == "script":
            self.inside = True
            if "src" in attrs or attrs.get("type", "") not in ("", "text/javascript"):
                raise BadOutput("Use inline classic scripts.")
        if any(x.startswith("on") for x in attrs):
            raise BadOutput(
                "Use JS event listeners instead of inline event attributes."
            )
        if "id" in attrs:
            if attrs["id"] in self.ids:
                raise BadOutput("HTML identifiers must be unique.")
            self.ids.add(attrs["id"])

    def handle_data(self, data):
        if self.inside:
            self.scripts.append(data)

    def handle_endtag(self, tag):
        if tag == "html":
            self.closed = True
        if tag == "script":
            self.inside = False


def capture(folder):
    files = {}
    for base, dirs, names in os.walk(folder, followlinks=False):
        for item in dirs + names:
            path = Path(base) / item
            st = path.lstat()
            if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400:
                raise BadOutput("Linked files are not allowed.")
            if item in dirs:
                if item in {"__pycache__", ".pytest_cache"}:
                    dirs.remove(item)
                    continue
                valid_path(path.relative_to(folder).as_posix())
                continue
            if (
                st.st_nlink != 1
                or not stat.S_ISREG(st.st_mode)
                or st.st_size > 320000
                or len(files) >= 48
            ):
                raise BadOutput("Only regular text files up to 320 KB are supported.")
            name = valid_path(path.relative_to(folder).as_posix())
            try:
                files[name] = path.read_text(encoding="utf-8-sig")
            except UnicodeError:
                raise BadOutput("Return UTF-8 text files only.") from None
    return validate_files(files)


_REQUESTS = Query(
    JAVASCRIPT,
    """
    (call_expression function: [(identifier) (member_expression)] arguments: (arguments)) @call
    (variable_declarator name: (identifier) value: (_)) @binding
    """,
)


def missing_markup_ids(source):
    """Collect potential mismatches between separately authored JS and initial markup."""
    doc = Document()
    doc.feed(source)
    doc.close()
    parser = Parser(JAVASCRIPT)
    missing = set()
    for text in doc.scripts:
        root = parser.parse(text.encode()).root_node
        for call in QueryCursor(_REQUESTS).captures(root).get("call", ()):
            name = call.child_by_field_name("function").text
            if name not in (b"document.getElementById", b"document.querySelector"):
                continue
            args = call.child_by_field_name("arguments").named_children
            if not args or args[0].type != "string":
                continue
            value = args[0].text[1:-1].decode()
            if name == b"document.querySelector":
                if not value.startswith("#"):
                    continue
                value = value[1:]
            if (
                0 < len(value) <= 100
                and all(c.isalnum() or c in "_-" for c in value)
                and value not in doc.ids
            ):
                missing.add(value)
    return sorted(missing)[:24]


def _wrapper_name(call):
    node = call.parent
    while node is not None:
        if node.type in (
            "function_declaration",
            "function_expression",
            "arrow_function",
        ):
            if node.parent.type == "variable_declarator":
                node = node.parent
            name = node.child_by_field_name("name")
            return name.text if name else None
        node = node.parent
    return None


def _request_literals(nodes, bindings):
    # Follow simple aliases and conditional values without executing generated code.
    pending = list(nodes)
    seen = set()
    while pending:
        node = pending.pop()
        if node in seen:
            continue
        seen.add(node)
        if node.type == "string_fragment":
            yield node.text
        elif node.type in ("identifier", "shorthand_property_identifier"):
            if node.text in bindings:
                pending.append(bindings[node.text])
        elif node.type == "pair":
            if node.child_by_field_name("key").text.strip(b"'\"") == b"method":
                pending.append(node.child_by_field_name("value"))
        elif node.type not in (
            "call_expression",
            "arrow_function",
            "function_expression",
        ):
            pending.extend(node.named_children)


def _check_record_requests(scripts):
    """Check static fetch references including common one-level request helpers."""
    parser = Parser(JAVASCRIPT)
    calls, bindings, wrappers = [], {}, set()
    for script in scripts:
        root = parser.parse(script.encode()).root_node
        captures = QueryCursor(_REQUESTS).captures(root)
        for node in captures.get("binding", ()):
            bindings[node.child_by_field_name("name").text] = node.child_by_field_name(
                "value"
            )
        for node in captures.get("call", ()):
            name = node.child_by_field_name("function").text
            direct = name in (b"fetch", b"window.fetch", b"globalThis.fetch")
            if direct:
                wrappers.add(_wrapper_name(node))
            args = node.child_by_field_name("arguments").named_children
            calls.append((direct, name, [a for a in args if a.type != "comment"]))
    methods = set()
    endpoint = False
    for direct, name, args in calls:
        if not direct and name not in wrappers:
            continue
        literals = set(_request_literals(args, bindings))
        if any(
            value == b"/api/records" or value.startswith(b"/api/records/")
            for value in literals
        ):
            endpoint = True
        elif direct and args and args[0].type == "string":
            # A literal URL for another resource cannot establish records support.
            continue
        verbs = {value.upper() for value in literals} & {
            b"GET",
            b"POST",
            b"PATCH",
            b"DELETE",
        }
        if not verbs and (len(args) <= 1 or args[1].type == "object"):
            methods.add(b"GET")
        methods.update(verbs)
    if not endpoint or not {b"GET", b"POST", b"PATCH", b"DELETE"} <= methods:
        raise BadOutput(
            "Implement load, create, update and delete using the records API. "
            "Use fetch('/api/records') and explicit POST, PATCH and DELETE methods."
        )


def custom_retest_issues(files, probe):
    """Inspect saved source only. The build-time recheck also executes schema.sql."""
    try:
        validate_files(files)
    except BadOutput as exc:
        return [str(exc)]
    if set(files) != {"server.py", "schema.sql", "index.html", "app.js"}:
        return ["This version is missing a required project file."]
    issues = []
    for name, validator, args in (
        ("server.py", source_checks.check_backend, ()),
        ("index.html", source_checks.check_html, ((), probe.fields if probe else ())),
        ("app.js", source_checks.check_script, ()),
    ):
        try:
            validator(files[name], *args)
        except BadOutput as exc:
            issues.append(name + " · " + str(exc))
    return issues


def check(files, mode, tools):
    validate_files(files)
    checks = ["File paths and size"]
    js = []
    if mode in ("app", "build"):
        if set(files) != {"index.html"}:
            raise BadOutput(
                "Deliver only index.html with all styles and scripts inline."
            )
        doc = Document()
        try:
            doc.feed(files["index.html"])
            doc.close()
        except (ValueError, AssertionError):
            raise BadOutput("HTML parsing failed.") from None
        if not doc.html or not doc.closed or doc.inside:
            raise BadOutput("Return a complete HTML document including closing tags.")
        js = doc.scripts
        checks.append("HTML structure")
        if mode == "app":
            check_record_views(js)
            _check_record_requests(js)
            checks.append("Records API references")
            checks.append("Record display checks")
    for name, source in files.items():
        if name.endswith(".py"):
            try:
                ast.parse(source)
            except (SyntaxError, ValueError, RecursionError):
                raise BadOutput(f"Python syntax failed in {name}.") from None
            checks.append("Python syntax")
    node = executable("node", tools)
    if node and js:
        if len(js) > 20:
            raise BadOutput("Consolidate scripts into 20 or fewer blocks.")
        for script in js:
            result = subprocess.run(
                [node, "--check", "-"],
                check=False,
                input=script.encode(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=12,
                creationflags=HIDDEN,
                env={
                    k: v
                    for k, v in os.environ.items()
                    if k.upper() in {"SYSTEMROOT", "PATH", "WINDIR", "TEMP", "TMP"}
                },
            )
            if result.returncode:
                raise BadOutput("A JavaScript syntax check failed.")
        checks.append("JavaScript syntax")
    return list(dict.fromkeys(checks))


def bundle(mode, files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for name, content in validate_files(files).items():
            if mode == "app" and name == "index.html":
                content = app_document(content)
            z.writestr(name, content)
        if mode == "app":
            z.writestr("server.py", Path(__file__).with_name("records.py").read_bytes())
            z.writestr(
                "Start.cmd",
                '@echo off\r\ncd /d "%~dp0"\r\npython server.py\r\nif errorlevel 1 pause\r\n',
            )
            z.writestr(
                "MATE-README.txt",
                "Extract first. Run Start.cmd or python server.py with Python 3.11+. The local database records.sqlite3 is created here. Close the server to stop. Review generated code before use.",
            )
    return out.getvalue()
