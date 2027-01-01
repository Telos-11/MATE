"""Validate generated custom source before a user chooses whether to run it."""

import asyncio
import json
import subprocess

import pytest

from mate import isolated, source_checks, sql_runner
from mate.domain import BadOutput


@pytest.mark.parametrize(
    "attrs,css,expected",
    [
        ("", "#notice { color: red; display: none; }", ["display:none"]),
        ("hidden", "", ["hidden attribute"]),
        ('style="visibility:hidden"', "", ["visibility:hidden"]),
        ('class="hint"', ".different, .hint { opacity:0!important; }", ["opacity:0"]),
        ("", "/* #notice {display:none} */ #notice-extra {display:none}", []),
        ("", "#notice {background:url(test);color:blue}", []),
    ],
)
def test_script_handoff_only_includes_visibility_facts(attrs, css, expected):
    html = f'<style>{css}</style><p id="notice" {attrs}>Ready</p>'
    assert source_checks.visibility_hints(html, "notice") == expected
    assert source_checks.visibility_hints(html, "absent") == []


def test_declarations_include_real_methods_but_exclude_comments_and_strings():
    names = source_checks.declarations(
        {
            "server.py": "class Handler:\n    def _get_db_connection(self): pass\n# def absent(): pass",
            "app.js": "// function imaginary() {}\n async function deleteLoan(id) {} const refresh=()=>{}; const s='function fake() {}';",
        }
    )
    assert names == {
        "server.py": ["_get_db_connection"],
        "app.js": ["deleteLoan", "refresh"],
    }


def test_same_origin_request_needs_explicit_header_handling(files):
    source = files["server.py"] + "\n# host and origin are checked\n"
    with pytest.raises(BadOutput, match="Host and Origin"):
        source_checks.check_backend(source, require_origin=True)
    source_checks.check_backend(
        source
        + "def local(req): return req.headers.get('Host'),req.headers.get('Origin')\n",
        require_origin=True,
    )


def test_handler_version_delegating_to_super_is_not_db_initialization(files):
    source = files["server.py"].replace(
        "    def do_GET",
        '    def __init__(self,*args,**kwargs):\n        self.server_version="Books"\n        super().__init__(*args,**kwargs)\n    def do_GET',
    )
    source_checks.check_backend(source)
    with pytest.raises(BadOutput, match="constructor"):
        source_checks.check_backend(
            source.replace(
                'self.server_version="Books"', 'self.db=sqlite3.connect("file.db")'
            )
        )


@pytest.fixture
def files():
    return {
        "server.py": """
import sqlite3
from pathlib import Path
from http.server import HTTPServer, BaseHTTPRequestHandler

db = sqlite3.connect('books.db')
db.executescript(Path(__file__).with_name('schema.sql').read_text())
raise AssertionError('The source checker must not run server.py')
class Handler(BaseHTTPRequestHandler):
    def do_GET(self): pass
HOST = '127.0.0.1'
HTTPServer((HOST, 8765), Handler).serve_forever()
""",
        "schema.sql": """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS books(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL UNIQUE CHECK(length(trim(title)) > 0),
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS loans(id INTEGER PRIMARY KEY, book_id INTEGER REFERENCES books(id));
CREATE INDEX IF NOT EXISTS loan_books ON loans(book_id);
""",
        "index.html": """<!doctype html><html><head>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{margin:0}</style>
<script defer src="app.js"></script></head>
<body><h1>Book loans</h1></body></html>""",
        "app.js": "throw new Error('The source checker must not run app.js'); fetch('/books');",
    }


def test_checks_static_sources_and_loads_real_schema(files, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    original = files.copy()
    checks = source_checks.check(files)
    assert "JavaScript syntax" in checks
    assert (
        "SQLite schema applied twice to the same in-memory database (2 tables)"
        in checks
    )
    assert not list(tmp_path.iterdir()) and files == original


@pytest.mark.parametrize("path", ["/app.js", "./app.js", "app.js?version=3"])
def test_relative_script_and_schema_paths(files, path):
    files["index.html"] = files["index.html"].replace("app.js", path)
    files["server.py"] = (
        files["server.py"]
        .replace("schema.sql", "./schema.sql")
        .replace("import sqlite3", "from sqlite3 import connect as open_db")
        .replace("sqlite3.connect", "open_db")
    )
    files["schema.sql"] = (
        "BEGIN; CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY); COMMIT;"
    )
    assert (
        "SQLite schema applied twice to the same in-memory database (1 table)"
        in source_checks.check(files)
    )


@pytest.mark.parametrize("statement", ["TABLE", "INDEX"])
def test_schema_must_reapply_successfully_for_tables_and_indexes(files, statement):
    files["schema.sql"] = files["schema.sql"].replace(
        f"CREATE {statement} IF NOT EXISTS", f"CREATE {statement}", 1
    )
    with pytest.raises(BadOutput, match="second startup"):
        source_checks.check(files)


@pytest.mark.parametrize("verb", ["INSERT", "INSERT OR IGNORE", "REPLACE"])
def test_schema_cannot_insert_seed_rows(files, verb):
    files["schema.sql"] += f"{verb} INTO books(title) VALUES('Example');"
    with pytest.raises(BadOutput, match="without inserting data"):
        source_checks.check(files)


def test_schema_must_commit_explicit_transaction(files):
    files["schema.sql"] = "BEGIN; CREATE TABLE IF NOT EXISTS items(id);"
    with pytest.raises(BadOutput, match="COMMIT"):
        source_checks.check(files)


@pytest.mark.parametrize(
    "name,old,new,match",
    [
        ("index.html", "viewport", "description", "viewport"),
        ("index.html", "body{margin:0}", "  ", "CSS"),
        ("index.html", "app.js", "another.js", "app.js"),
        ("index.html", "app.js", "https://example.org/app.js", "app.js"),
        ("index.html", "<h1>", "<script></script><h1>", "app.js"),
        ("index.html", "</html>", "", "complete"),
        ("index.html", "Book loans", "@@MATE_SPEC@@", "built-in"),
        ("server.py", "import sqlite3", "# import sqlite3", "import sqlite3"),
        ("server.py", "schema.sql", "missing.sql", "schema.sql"),
        ("server.py", "import sqlite3", "import sqlite3, mate.records", "independent"),
        ("server.py", "import sqlite3", "if ):", "Python syntax"),
        ("server.py", "127.0.0.1", "0.0.0.0", "loopback"),
        ("server.py", "127.0.0.1", "", "loopback"),
        ("server.py", "executescript", "unused", "executescript"),
        ("server.py", "do_GET", "unused", "HTTP service"),
        (
            "server.py",
            "sqlite3.connect('books.db')",
            "Path('books.db').open('w')",
            "sqlite3.connect",
        ),
        (
            "server.py",
            "def do_GET",
            "def __init__(self): pass\n    def do_GET",
            "constructor",
        ),
        (
            "server.py",
            "BaseHTTPRequestHandler",
            "SimpleHTTPRequestHandler",
            "named files",
        ),
        ("app.js", "fetch('/books')", "// fetch('/books')", "fetch"),
    ],
)
def test_rejects_incomplete_integration(files, name, old, new, match):
    files[name] = files[name].replace(old, new)
    with pytest.raises(BadOutput, match=match):
        source_checks.check(files)


@pytest.mark.parametrize(
    "source", ["", "// waiting", "function broken( {", "const mateSpec = {};"]
)
def test_script_must_be_complete_and_custom(files, source):
    files["app.js"] = source
    with pytest.raises(BadOutput):
        source_checks.check(files)


def test_project_ownership_is_exact(files):
    del files["app.js"]
    with pytest.raises(BadOutput, match="exactly"):
        source_checks.check(files)
    files["app.js"] = "load();"
    files["extra.py"] = "print('unexpected')"
    with pytest.raises(BadOutput, match="exactly"):
        source_checks.check(files)


@pytest.mark.parametrize("host, valid", [("127.0.0.1", True), ("", False)])
def test_custom_http_server_subclass(files, host, valid):
    source = files["server.py"].replace(
        "HTTPServer((HOST, 8765)",
        f"class ClubServer(HTTPServer): pass\nClubServer(('{host}', 8765)",
    )
    if valid:
        source_checks.check_backend(source)
    else:
        with pytest.raises(BadOutput, match="loopback"):
            source_checks.check_backend(source)


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TABLE unfinished(",
        "PRAGMA foreign_keys=ON;",
        "-- no table",
        "CREATE TABLE first(id); CREATE INDEX missing ON first(other);",
        "CREATE TABLE test(id); DROP TABLE test;",
        "CREATE TABLE test(id); PRAGMA temp_store=FILE;",
        "CREATE TABLE test(id); PRAGMA writable_schema=ON;",
        "CREATE TABLE test(id); CREATE TEMP TABLE scratch(x);",
        "CREATE TABLE test(id); INSERT INTO test VALUES(zeroblob(100));",
        "CREATE TABLE test(id); INSERT INTO test VALUES(load_extension('unused'));",
        "CREATE TABLE test(id); CREATE VIRTUAL TABLE more USING fts5(content);",
    ],
)
def test_rejects_invalid_or_unapproved_sql(files, sql):
    files["schema.sql"] = sql
    with pytest.raises(BadOutput, match="schema.sql"):
        source_checks.check(files)


@pytest.mark.parametrize(
    "operation", ["ATTACH DATABASE 'x.db' AS extra", "VACUUM INTO 'x.db'"]
)
def test_sql_cannot_write_other_databases(files, operation, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    files["schema.sql"] += operation + ";"
    with pytest.raises(BadOutput, match="schema.sql"):
        source_checks.check(files)
    assert not list(tmp_path.iterdir())


def test_schema_time_budget(files, monkeypatch):
    # Shorten only the clock budget in the guest. The host never parses SQL.
    monkeypatch.setattr(
        sql_runner._Schema,
        "driver",
        sql_runner._DRIVER.replace("time.monotonic() + 1.0", "time.monotonic() - 1.0"),
    )
    with pytest.raises(BadOutput, match="schema.sql.*time limit"):
        source_checks.check(files)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure", [isolated.Unavailable, TimeoutError, isolated.InvalidBackend]
)
async def test_missing_sql_runner_cannot_fall_back_to_desktop(monkeypatch, failure):
    import sqlite3

    async def unavailable(self):
        raise failure()

    monkeypatch.setattr(isolated.Runner, "preflight", unavailable)
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: pytest.fail("Host SQLite"))
    result = await sql_runner.evidence("CREATE TABLE x(id);")
    assert result["status"] == "UNVERIFIED" and "Docker" in result["reason"]


@pytest.mark.asyncio
async def test_real_guest_checks_sql_without_desktop_sqlite(monkeypatch):
    import sqlite3

    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: pytest.fail("Host SQLite"))
    result = await sql_runner.evidence("CREATE TABLE IF NOT EXISTS sample(id INTEGER);")
    assert result == {"status": "PASSED", "tables": 1}


@pytest.mark.asyncio
async def test_live_schema_process_is_offline_nonroot_and_removed():
    """Inspect the production guest while its real SQL driver waits for a request."""
    # Read the actual driver's credentials, not just the configured Docker user.
    # UDP connect performs a route lookup without transmitting any payload.
    probe = """
import errno, json, os, socket
from pathlib import Path
drivers = []
for proc in Path('/proc').glob('[0-9]*'):
    if int(proc.name) == os.getpid() or not (proc/'comm').read_text().startswith('python'):
        continue
    if b'check_schema(source)' not in (proc/'cmdline').read_bytes():
        continue
    status = dict(line.split(':',1) for line in (proc/'status').read_text().splitlines())
    drivers.append([int(status[key].split()[1]) for key in ('Uid','Gid')])
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
    route = sock.connect_ex(('192.0.2.1', 9))
print(json.dumps({'ids':drivers, 'interfaces':[name for _,name in socket.if_nameindex()],
                  'route':errno.errorcode.get(route, str(route))}))
"""
    async with sql_runner._Schema(
        "CREATE TABLE IF NOT EXISTS item(id INTEGER);"
    ) as guest:

        async def docker(*args):
            result = await asyncio.to_thread(
                subprocess.run,
                [*guest.cli, *args],
                check=True,
                capture_output=True,
                timeout=12,
                creationflags=isolated.HIDDEN,
            )
            return result.stdout.decode().strip()

        (container,) = json.loads(await docker("inspect", guest.name))
        cid = container["Id"]
        host = container["HostConfig"]
        assert container["State"]["Running"]
        assert container["Config"]["Image"] == isolated.IMAGE
        assert host["NetworkMode"] == "none" and host["AutoRemove"]
        assert host["ReadonlyRootfs"] and host["CapDrop"] == ["ALL"]
        assert 0 < host["Memory"] <= 160 * 1024**2
        assert 0 < host["PidsLimit"] <= 24
        assert 0 < host["NanoCpus"] <= 10**9
        observed = json.loads(
            await docker("exec", cid, "/usr/local/bin/python", "-I", "-B", "-c", probe)
        )
        assert observed == {
            "ids": [[65534, 65534]],
            "interfaces": ["lo"],
            "route": "ENETUNREACH",
        }
        status, mime, payload = await guest.request("POST", "/validate")
        assert (status, mime, json.loads(payload)) == (
            200,
            "application/json",
            {"tables": 1},
        )
    # A failed Docker command is a test failure. Check stopped containers too.
    assert not await docker(
        "ps", "--all", "--no-trunc", "--filter", "id=" + cid, "--format", "{{.ID}}"
    )
    print(
        json.dumps(
            {
                "container": cid,
                "image": isolated.IMAGE,
                **observed,
                "network": host["NetworkMode"],
                "memory": host["Memory"],
                "nano_cpus": host["NanoCpus"],
                "pids": host["PidsLimit"],
                "read_only": host["ReadonlyRootfs"],
                "schema": json.loads(payload),
                "removed": True,
            }
        )
    )


def test_sqlite_errors_do_not_replay_generated_content(files):
    files["schema.sql"] += "INSERT INTO private_name VALUES(1);"
    with pytest.raises(BadOutput) as exc:
        source_checks.check(files)
    assert "private_name" not in str(exc.value)


@pytest.mark.parametrize("tail", ["\n```", "\nGenerated successfully.", "<p>extra</p>"])
def test_extra_output_after_html_is_rejected(files, tail):
    with pytest.raises(BadOutput, match="closing"):
        source_checks.check_html(files["index.html"] + tail)
    source_checks.check_html(files["index.html"] + "\n<!-- exported -->")


@pytest.mark.parametrize(
    "control",
    [
        '<input id="name" placeholder="Name">',
        '<label for="other">Name</label><input id="name">',
        '<input id="name" aria-label="Name">',
    ],
)
def test_contract_field_needs_stable_label(files, control):
    page = files["index.html"].replace("</body>", control + "</body>")
    with pytest.raises(BadOutput, match="label"):
        source_checks.check_html(page, ["name"], ["name"])


@pytest.mark.parametrize(
    "control",
    [
        '<label>Name<input id="name"></label>',
        '<label for="name">Name</label><input id="name">',
        '<span id="caption">Name</span><input id="name" aria-labelledby="caption">',
    ],
)
def test_label_association_supported(files, control):
    page = files["index.html"].replace("</body>", control + "</body>")
    source_checks.check_html(page, ["name"], ["name"])
