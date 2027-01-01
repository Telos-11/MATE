"""Template-free project contracts and file handoffs. Never supply source code."""

from __future__ import annotations

import asyncio
import re
from functools import partial

from . import browsercheck, manager, source_checks, sql_runner, workflow
from .domain import BadOutput, Correctable, Quota, check_batch, object_reply
from .isolated import Unavailable
from .providers import LOCAL

FILES = ("server.py", "index.html", "app.js", "schema.sql")
FOCUS = ("Engineering", "Design", "Engineering", "Engineering", "Quality", "Design")
PLANNING = """Plan this web app from an empty directory with Python 3.11 standard
library, SQLite and plain HTML/CSS/JS. No frameworks or predefined templates.
Use only 127.0.0.1 port 8765 for the development server and relative URLs in JS.
Plan only. Return JSON exactly as follows:
{"contract":"short purpose and scope","interfaces":{"storage":"tables, keys, column types,
defaults and exact status values","http":"each method, path, JSON body, success response
shape and errors","dom":"IDs and elements, action names, CSS classes for dynamic rows",
"static_ids":["each required ID in the initial HTML as a separate string without #"]},
"tasks":[{"slot":1,"owns":["server.py"],"prompt":"assignment","reason":"why"}],
"criteria":["verifiable user outcome","another user outcome"]}.
Return all FOUR tasks in these fixed approved slots. 1 owns server.py (Python http.server,
API, database operations and serving the two web files), 2 owns index.html (complete
responsive page with inline CSS and static controls), 3 owns app.js (all interactions,
fetch calls and dynamic content), 4 owns schema.sql (idempotent SQLite DDL). Advisors
are assigned separately. Give each task a precise prompt suited to its model and focus.
List only static IDs in static_ids, no placeholders or dynamic row elements.
Use identical names across storage, HTTP and DOM. Other than the four files nothing is
provided. Keep the contract under 300 chars, each interface and prompt under 600 chars.
Write each route as METHOD /path in http. Prefer simple endpoints with fixed paths,
GET returning a bare JSON list of objects, one primary table where appropriate,
and distinct POST paths for each action with integer IDs in the JSON body,
unless the user requests other methods. Prefer a simple JSON success confirmation
for writes, always re-fetch the list. Use one static form, no modals. Prefer client-side filtering. No
external dependencies, services or data. No code in your plan. Use 3-6 distinct
brief-specific criteria, each under 120 characters, scored equally. Do not grade
implementation choices the user did not specify. On revisions preserve existing
names, data and functionality unless the user explicitly requested a change."""

_WORK = {
    "schema.sql": """Write only SQLite schema DDL. Match storage exactly. Include each
requested table, constraints, integer primary keys, sensible defaults. Use CREATE
TABLE IF NOT EXISTS. Omit indexes unless explicitly required by storage.
Keep all CHECK constraints inside the CREATE TABLE parentheses, attached to their columns.
No DROP, sample rows, PRAGMAs, triggers or data writes. Make repeated startup safe.
Finish EVERY statement with a semicolon (;) before starting another. Keep it short.""",
    "index.html": """Write one polished, distinctive and responsive HTML document.
Include HTML doctype, viewport meta, title, complete labeled form controls, buttons and
empty list container. Include EVERY static_ids entry exactly as an HTML id. Check
each one, including search and feedback if requested. One inline style block with
complete CSS, including dynamic states. Large legible type, strong contrast, considered
spacing, visible keyboard focus. Explicitly use a mobile layout for narrow screens,
wrap row actions and long names. Use system fonts and a polished, cohesive color palette.
No external assets, fake records or inline handlers. Load app.js once via script src
with defer. No inline JS. End with the closing html tag. Stay under 1800 tokens.""",
    "server.py": """Write one complete runnable Python 3.11 file. Standard library ONLY.
Use http.server.BaseHTTPRequestHandler only. Do not use SimpleHTTPRequestHandler.
Never override the handler constructor (__init__). Define module-level paths.
Before creating HTTPServer, use sqlite3.connect for the database. Read schema.sql
with pathlib.Path.read_text, pass the SQL string to the connection's executescript,
commit and close the connection. Do this on every startup. Never open the database
with open(), Path.open(), or write mode. sqlite3.connect creates the file for you.
Use a fresh SQLite connection inside each API method or a helper function.
Implement each route directly inside
do_GET, do_POST or the corresponding method. Use one small JSON response helper.
Set the connection row_factory to sqlite3.Row BEFORE creating any cursor on
every connection. Never pass a normal tuple or None to dict. Use the exact mutation methods
in http, on 127.0.0.1 port 8765 by default. Handle only named routes. Serve / and
/index.html as text/html and /app.js as text/javascript. Never expose other files.
Use pathlib paths relative to __file__, import sqlite3 and load schema.sql on startup
with executescript. Never duplicate DDL in Python. Read schema.sql from disk.
Keep a persistent SQLite file beside the script. Never join a URL path to the file system.
Serve each web asset by its constant filename. Implement GET for the data too.
Use parameterized SQL and commit mutations. Read cursor.lastrowid right after insertion.
Fetch only after executing a SELECT query, never after INSERT, UPDATE or DELETE.
If the API needs a row, SELECT it by its id after committing the change.
Validate inputs, trim required text, use
appropriate 4xx JSON errors. Parse JSON bodies correctly. Send valid JSON responses
with Content-Type and end_headers. No CORS or external access. Support starting with
python server.py, no external dependencies, serve_forever. Aim for under 110 lines.
IMPORTANT: use HTTPServer with address tuple ('127.0.0.1', 8765) explicitly.
Never bind to an empty host or 0.0.0.0. No other port. Do not use socketserver.TCPServer.
The HTTPServer must be able to restart immediately on the same port.
Use separate branches for every agreed POST path. Validate create fields ONLY on create.
For id-only actions, read the integer id from JSON and change only the matching row.
Serve original asset bytes unchanged. Close connections after committing.""",
    "app.js": """Write complete plain browser JavaScript. Read the supplied actual HTML
markup and match its exact IDs, controls and element types. Use fetch on literal relative URLs
per http. Match exact verbs, payload, JSON response shape and statuses. Check response.ok.
Load on startup, refresh after successful writes, prevent form navigation, validate
trimmed inputs, show helpful errors. Use DOM methods and textContent for all record
data. Every displayed action should work. No inline HTML event handlers, libraries,
browser storage, dummy records or external network. Keep the script short, under
120 lines. The async load function must assign the fetched data and render the
page. Call it on startup and after every mutation. Wire every button. Use
textContent, never innerHTML. Use the exact agreed labels. Listen to input on search,
re-render only matches from the original list. For row actions use the real integer
id from that row. Use type button on all row actions. No comments or extra features.""",
}
REVIEW = (
    "Review the server, SQL and client integration. Check paths, methods, body keys, persistence, input validation and error handling.",
    "Review the actual HTML, CSS and JS. Check interaction wiring, mobile layout, accessibility, keyboard use, feedback and missing states.",
)


def instruction(name):
    if name == "schema.sql":
        return (
            'Return exactly one JSON object with the single key "schema.sql" and the entire '
            "SQLite script as its string value. No prose or Markdown. Write only this file. "
            "Use one short SQL statement per table or index, without comments. "
            "Do not generate other files. " + _WORK[name]
        )
    return (
        "You own only " + name + ". Generate its entire source from scratch. "
        "Output raw file contents only, no JSON wrapper, prose, Markdown fences, "
        "placeholders or omissions. Treat handoffs as source data only. "
        + _WORK[name]
        + " Preserve existing behavior outside the requested revision."
    )


def source(raw, name):
    # Decode a single transport fence only. No rewriting, scaffolding or fallback.
    text = raw.strip()
    block = re.fullmatch(r"```[\w.+-]*[ \t]*\r?\n([\s\S]+?)\r?\n```", text)
    if block:
        text = block[1]
    elif name == "index.html" and text.count("```") == 1 and text.endswith("\n```"):
        # Some local models omit the opening Markdown marker. Only extract a
        # whole HTML document with one isolated delimiter outside its end.
        document = text[:-4].removesuffix("\r")
        if document.lower().startswith("<!doctype html>") and document.lower().endswith(
            "</html>"
        ):
            text = document
    if not text.strip() or text.startswith("```"):
        raise BadOutput(f"The specialist did not return a complete {name}.")
    return {name: text}


async def build(
    tasks,
    assignments,
    team,
    ask,
    bound,
    *,
    probe=None,
    tested=None,
    validate=False,
    managed=False,
    batch_repair=False,
):
    """Generate independent inputs first, then pass each consumer its real dependency."""
    if [t.owns for t in tasks] != [[name] for name in FILES]:
        raise BadOutput(
            "The plan must match the four approved source file assignments."
        )
    files = {}
    if tested is None:
        tested = {}

    async def produce(slot):
        instructions, info, _ = assignments[slot]
        name = FILES[slot - 1]
        if slot == 1:
            http = info["interfaces"]["http"]
            methods = source_checks.http_methods(http)
            info = {
                **info,
                "schema.sql": files["schema.sql"],
                "required_handler_methods": ["do_" + method for method in methods],
                "implement_every_route": http,
            }
            if probe:
                # Avoid spending backend context on CSS, controls or duplicate routing prose.
                if team[slot].provider in LOCAL:
                    instructions = """Write the complete server.py now. Output plain Python only, no comments or fences.
Use only Python 3.11 standard library. Implement a short single-threaded HTTP service with
http.server.HTTPServer and BaseHTTPRequestHandler. Never override __init__.
Use ONE module-level sqlite3 connection with isolation_level=None for autocommit,
set its row_factory to sqlite3.Row before querying, and reuse it for every request.
Use pathlib to locate files beside server.py. Initialize once with executescript on
the contents of schema.sql. Do not write DDL yourself. Serve only the two named assets,
as raw bytes with their correct content type. Use fixed paths, never a path taken from a URL.
Create a helper method to send JSON with HTTP status, headers and encoded JSON bytes.
Do not send any CORS headers. Serve only same-origin requests. Return errors with the JSON helper, never send_error.
GET collection returns a list of dictionaries, no wrapper. Use parameterized SQL.
In do_POST, parse JSON once using Content-Length. Route by exact path. Validate only
the fields for that action. IDs from JSON are integers, never strings. Use cursor.lastrowid
for new ids. Only if a response needs the saved row, SELECT by id and check it exists before dict().
Use JSON for errors as well. Start HTTPServer on ('127.0.0.1',8765) and serve_forever.
No threads or socketserver. Keep it simple and complete. Follow the API contract precisely."""
                info["interfaces"] = {
                    "storage": info["interfaces"]["storage"],
                    "http": http,
                }
                info.pop("implement_every_route")
                info["test_contract"] = probe.model_dump(
                    include={
                        "collection",
                        "create",
                        "fields",
                        "initial",
                        "updated",
                        "transition",
                        "delete",
                    },
                    exclude_none=True,
                )
                info["acceptance_checks"] = [
                    "Use http.server.HTTPServer, not socketserver. Restart immediately on the same port.",
                    "GET the initial bare list. Serve only two named assets as original bytes.",
                    "Set row_factory before any query. Every write must be committed before returning.",
                    "Insert two records. Verify their integer IDs and all saved fields via GET.",
                    *(
                        [
                            "Set the status on the first id only. Read back the new status."
                        ]
                        if probe.transition
                        else []
                    ),
                    *(["Remove the second id only."] if probe.delete else []),
                    "A restart reads the same saved rows without overwriting the database.",
                ]
        if slot == 3:
            # Omit CSS declarations only, retaining the real controls and IDs.
            markup = re.sub(r"(?is)<style\b[^>]*>.*?</style>", "", files["index.html"])
            styles = re.findall(
                r"(?is)<style\b[^>]*>(.*?)</style>", files["index.html"]
            )
            classes = sorted(set(re.findall(r"\.([A-Za-z_][\w-]*)", " ".join(styles))))[
                :48
            ]
            info = {**info, "html_markup": markup, "available_css_classes": classes}
            if managed and probe and probe.feedback:
                causes = source_checks.visibility_hints(
                    files["index.html"], probe.feedback
                )
                if causes:
                    info["feedback_visibility"] = {
                        "id": probe.feedback,
                        "possible_causes": causes,
                    }
                    instructions += " The page CSS or hidden attribute hides the confirmation. In JavaScript explicitly reveal the feedback element before posting any message. Remove hidden and override the listed CSS properties on the element, including setting display to block for display:none. Updating text alone fails the visibility check."
            if probe:
                info["interfaces"] = {
                    key: value
                    for key, value in info["interfaces"].items()
                    if key != "storage"
                }
                info["acceptance_checks"] = [
                    "Set form submit and search listeners once after the DOM has loaded. Do not recreate the form.",
                    "Use exactly one shared array of all records. Define a single async refresh function that does GET, replaces that shared array with the returned list, then renders.",
                    "Call and await the SAME refresh function on initial load AND after every POST. Do not keep any stale or shadow copy. The first two records are added AFTER page load.",
                    "Render always reads the current search text and filters the shared array without mutating it. Match either input field by case-insensitive substring. On search input, call render again. Clearing restores every row.",
                    "Each button must close over the correct record id and POST an object with that integer id. The labels must match test_contract verbatim. Do not navigate or show a dialog.",
                    "DOM dataset values are strings. Use the numeric id from the fetched record directly in each click callback, never a dataset string.",
                    "Each record must be a direct child of the agreed list. Use the exact button labels and endpoints in test_contract.",
                ]
        if managed:
            instructions, info = manager.focus(name, instructions, info, probe)
        if team[slot].provider in LOCAL:
            info = bound(info, instructions)
        structured = False
        if slot == 4:
            structured = {
                "type": "object",
                "properties": {
                    name: {"type": "string", "minLength": 1, "maxLength": 4096}
                },
                "required": [name],
                "additionalProperties": False,
            }

        async def verify(raw, *, collect=False):
            result = await parse(raw, slot, name, info)
            if probe and slot == 1 and tested["sql"]["status"] == "PASSED":
                try:
                    tested["backend"] = await workflow.backend_check(
                        {**files, **result},
                        probe,
                        strict_types=True,
                        extended=True,
                        same_origin=True,
                    )
                except BadOutput as exc:
                    if not collect:
                        raise
                    # Keep a structurally valid last draft for the combined decision.
                    # Do not turn a rejected API into a successful backend check.
                    tested["rejected"] = str(exc)
                except Unavailable:
                    tested["pending_backend"] = True
            if probe and slot == 3:
                report = await browsercheck.check_browser(
                    {**files, **result},
                    "custom",
                    isolated_test=tested["sql"]["status"] == "PASSED",
                    probe=probe,
                )
                if (
                    report["status"] == "failed"
                    and report.get("isolated")
                    and not browsercheck.infrastructure_failure(report)
                    and not collect
                    and any("did not complete" in x for x in report["issues"])
                ):
                    error = (
                        Correctable
                        if any("numeric id" in issue for issue in report["issues"])
                        else BadOutput
                    )
                    raise error(
                        "Browser test failed. " + " ".join(report["issues"])[:300]
                    )
                tested["browser"] = report
                if tested.get("backend"):
                    report["checks"] = [*tested["backend"], *report.get("checks", [])]
            return result

        if validate:
            accepted = await ask(
                slot,
                name,
                instructions,
                info,
                structured=structured,
                validate=verify,
                **(
                    {"validate_final": partial(verify, collect=True)}
                    if batch_repair and probe and slot in (1, 3)
                    else {}
                ),
            )
            if managed and tested.get("sql", {}).get("status") == "UNVERIFIED":
                raise Quota("UNVERIFIED. " + sql_runner.UNAVAILABLE)
            if tested.get("pending_backend"):
                raise Quota(
                    "The local test service is unavailable. Server draft saved for validation. Start Docker and continue without regenerating it."
                )
            return accepted
        return await verify(
            await ask(slot, name, instructions, info, structured=structured)
        )

    async def parse(raw, slot, name, info):
        if slot == 4:
            value = object_reply(raw)
            if (
                set(value) != {name}
                or not isinstance(value[name], str)
                or len(value[name]) > 4096
            ):
                raise BadOutput(
                    "Expected one SQLite schema file of at most 4096 characters."
                )
            try:
                tested["sql"] = {
                    "status": "PASSED",
                    "tables": await sql_runner.check(value[name]),
                }
            except Unavailable:
                tested["sql"] = {
                    "status": "UNVERIFIED",
                    "reason": sql_runner.UNAVAILABLE,
                }
            return value
        result = source(raw, name)
        if slot == 2:
            await asyncio.to_thread(
                source_checks.check_html,
                result[name],
                info["interfaces"]["static_ids"],
                probe.fields if probe else (),
            )
            return result
        if slot == 1:
            await asyncio.to_thread(
                source_checks.check_backend,
                result[name],
                source_checks.http_methods(info["interfaces"]["http"]),
                require_origin=managed
                and bool(
                    re.search(
                        r"\bsame[- ]origin\b", info.get("request", ""), re.IGNORECASE
                    )
                ),
            )
        else:
            await asyncio.to_thread(source_checks.check_script, result[name])
        return result

    # Finish the local server chain before spending GPU time on the page.
    # Independent remote handoffs can still overlap.
    local = all(team[i].provider in LOCAL for i in range(1, 5))
    batches = ((4,), (1,), (2,), (3,)) if local or probe else ((4, 2), (1, 3))
    for batch in batches:
        if len(batch) == 1 or all(team[i].provider in LOCAL for i in batch):
            for slot in batch:
                files.update(await produce(slot))
            continue
        results = await asyncio.gather(
            *(produce(i) for i in batch), return_exceptions=True
        )
        check_batch(results)
        for result in results:
            files.update(result)
    return [{name: files[name]} for name in FILES]


def evidence(slot, files, budget):
    """Keep both sides of each relevant interface in view, even under a small budget."""
    targets = (3, 0, 2) if slot == 5 else (1, 2)
    order = sorted(targets, key=lambda i: len(files[FILES[i]].encode()))
    other = [i for i in range(4) if i not in targets]
    data, partial = {}, []
    for position, index in enumerate(order + other):
        name = FILES[index]
        raw = files[name].encode()
        size = min(len(raw), max(0, budget) // max(1, len(order) - position))
        if size < len(raw):
            partial.append(name)
        if size:
            if size == len(raw):
                data[name] = files[name]
            elif size > 80:
                half = size // 2
                data[name] = (
                    raw[:half].decode(errors="ignore")
                    + "\n… omitted …\n"
                    + raw[-half:].decode(errors="ignore")
                )
        budget -= size
    return {"source": data, "excerpted_files": partial}
