"""Run unmodified exported pages in disposable, offline Chromium profiles.

Custom servers can only start in a disposable offline container. The browser
cannot contact a server directly.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
from contextlib import closing, contextmanager
from http.server import HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from . import isolated, workflow
from .preview import app_document
from .studio import END, START

_WIDTHS = (1280, 390, 320)
_DEADLINE = 45
_LOCKDOWN = """
for (const key of ['RTCPeerConnection', 'webkitRTCPeerConnection', 'RTCDataChannel', 'WebTransport']) {
  Object.defineProperty(globalThis, key, {value:undefined, configurable:false});
}
"""
_ROUTE = re.compile(r"/api/records(?:/[1-9][0-9]{0,17})?")
_FLAGS = [
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-sync",
    "--disable-extensions",
    "--no-first-run",
    "--disable-breakpad",
    "--disable-domain-reliability",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--host-resolver-rules=MAP * ~NOTFOUND",
]


# The launcher can succeed even when Chromium cannot paint a single frame.
# On a Windows laptop recovering from GPU loss the first frame took five
# seconds, followed by normal 60 Hz paints. Give startup its own allowance
# before opening project files. Keep the actual app interaction timeouts.
_FRAME_CHECK = """() => new Promise(resolve => {
  const timer = setTimeout(() => resolve(false), 8500)
  requestAnimationFrame(() => requestAnimationFrame(() => {
    clearTimeout(timer)
    resolve(true)
  }))
})"""
_SOFTWARE = ["--disable-gpu", "--disable-features=CalculateNativeWinOcclusion"]
_RENDERERS = [(None, [])]
if sys.platform == "win32":
    _RENDERERS.extend([("msedge", _SOFTWARE), ("chrome", _SOFTWARE), (None, _SOFTWARE)])


class _Unavailable(Exception):
    """The installation does not have a usable local browser runner."""


@contextmanager
def _records_page(document, folder):
    # Load a fresh copy per check, so parallel runs cannot share ROOT or SQLite.
    spec = importlib.util.spec_from_file_location(
        "_mate_test_records", Path(__file__).with_name("records.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.ROOT = folder
    (folder / "index.html").write_text(document, encoding="utf-8", newline="")

    class LocalHandler(module.Handler):
        timeout = 3

        def log_message(self, *_args):
            pass

    with HTTPServer(("127.0.0.1", 0), LocalHandler) as server:
        thread = threading.Thread(
            target=server.serve_forever, args=(0.05,), daemon=True
        )
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join(timeout=1)


def _database(folder):
    """Check independently of the page and any edits to its fetch or storage."""
    uri = (folder / "records.sqlite3").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
        return [
            (key, json.loads(data))
            for key, data in db.execute(
                "SELECT id, data FROM records ORDER BY id LIMIT 3"
            )
        ]


async def _launch(pw):
    from playwright.async_api import Error

    keep = {
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "PATH",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "LOCALAPPDATA",
        "HOME",
        "USERPROFILE",
        "LANG",
        "DISPLAY",
        "LD_LIBRARY_PATH",
    }
    env = {key: value for key, value in os.environ.items() if key.upper() in keep}
    stalled = False
    for channel, extra in _RENDERERS:
        try:
            browser = await pw.chromium.launch(
                headless=True,
                channel=channel,
                chromium_sandbox=True,
                args=[*_FLAGS, *extra],
                env=env,
                timeout=9000,
            )
        except Error:
            continue
        ready = False
        try:
            async with asyncio.timeout(12):
                page = await browser.new_page()
                try:
                    frames = await page.evaluate(_FRAME_CHECK)
                finally:
                    await page.close()
                if frames:
                    ready = True
                    return browser
        except (Error, TimeoutError):
            pass
        finally:
            if not ready:
                stalled = True
                await browser.close()
    if stalled:
        raise RuntimeError("Browser opened without rendering frames.")
    raise _Unavailable


class _Check:
    def __init__(self, mode, folder):
        self.mode, self.folder = mode, folder
        self.checks, self.issues, self.widths, self.writes = [], [], [], []
        self.reads = 0
        self.step = "Launch isolated browser"
        self.partial = False
        self.studio = False
        self.survivor = None
        self.runner = self.probe = None
        self.requested = False

    def issue(self, text):
        if text not in self.issues:
            self.issues.append(text)

    def check_action(self, method, path, body):
        """Describe payload mismatches using fixed text. Never echo private values."""
        if (
            not self.probe
            or method != "POST"
            or path not in {self.probe.transition, self.probe.delete}
        ):
            return
        try:
            payload = json.loads(body)
        except (ValueError, RecursionError):
            payload = None
        if (
            not isinstance(payload, dict)
            or set(payload) != {"id"}
            or type(payload["id"]) is not int
        ):
            self.issue(
                "Row actions require only a numeric id. DOM dataset values are text. Use the original integer from the fetched row."
            )

    def report(self, status=None):
        if status is None:
            status = (
                "failed" if self.issues else "partial" if self.partial else "passed"
            )
        return {
            "status": status,
            "checks": self.checks,
            "issues": self.issues,
            "widths": self.widths,
            **({"isolated": self.runner is not None} if self.requested else {}),
        }

    async def inspect(self, browser, origin, client, *, source=None):
        # Every request is intercepted in offline mode. Recreate only narrowly
        # scoped requests to the temporary server, with no forwarded credentials.
        context = await browser.new_context(
            accept_downloads=False,
            offline=True,
            service_workers="block",
            permissions=[],
            reduced_motion="reduce",
            viewport={"width": _WIDTHS[0], "height": 850},
        )
        page = await context.new_page()
        page.set_default_timeout(3500)
        page.set_default_navigation_timeout(6500)
        page.on("pageerror", lambda _: self.issue("Uncaught JavaScript error."))
        page.on("crash", lambda _: self.issue("Browser tab crashed."))
        page.on("download", lambda _: self.issue("Unexpected file download."))
        page.on("popup", lambda _: self.issue("Unexpected popup."))

        async def block_socket(ws):
            self.issue("Blocked a WebSocket request.")
            await ws.close()

        async def intercept(route):
            req = route.request
            path = req.url.removeprefix(origin)
            method = req.method
            if source is not None:
                if not req.url.startswith(origin + "/"):
                    self.issue("Blocked a request outside the test app.")
                    return await route.abort()
                asset = method == "GET" and path in ("/", "/index.html", "/app.js")
                if self.runner:
                    try:
                        if not asset and not path.startswith("/api/"):
                            raise isolated.InvalidBackend()
                        self.check_action(method, path, req.post_data_buffer or b"")
                        code, mime, body = await self.runner.request(
                            method, path, req.post_data_buffer or b""
                        )
                        if not asset:
                            if not 200 <= code < 300 or (
                                body and mime != "application/json"
                            ):
                                self.issue(
                                    "The generated API returned an unexpected status or content type."
                                )
                            return await route.fulfill(
                                status=code,
                                body=body,
                                content_type="application/json",
                                headers={"X-Content-Type-Options": "nosniff"},
                            )
                        name = "app.js" if path == "/app.js" else "index.html"
                        types = (
                            ("application/javascript", "text/javascript")
                            if name == "app.js"
                            else ("text/html",)
                        )
                        if (
                            code != 200
                            or mime not in types
                            or body != source[name].encode()
                        ):
                            raise isolated.InvalidBackend()
                    except Exception:  # noqa: BLE001 - report constant text for all guest failures
                        self.issue(
                            "The generated server could not serve the requested content."
                        )
                        return await route.abort()
                if asset:
                    script = path == "/app.js"
                    return await route.fulfill(
                        body=source["app.js" if script else "index.html"],
                        content_type="text/javascript; charset=utf-8"
                        if script
                        else "text/html; charset=utf-8",
                        headers={
                            "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; "
                            "img-src data:; connect-src 'self'; base-uri 'none'; form-action 'none'; "
                            "sandbox allow-scripts allow-same-origin"
                            + (" allow-forms" if self.runner else "")
                        },
                    )
                return await route.fulfill(
                    status=503, body="", content_type="text/plain"
                )
            allowed = req.url.startswith(origin + "/") and (
                (method == "GET" and path in ("/", "/index.html"))
                or (
                    self.mode == "app"
                    and _ROUTE.fullmatch(path)
                    and method in {"GET", "POST", "PATCH", "DELETE"}
                )
            )
            if not allowed or len(req.post_data_buffer or b"") > 65536:
                self.issue("Blocked a request outside the test app.")
                await route.abort()
                return
            if method != "GET" and req.headers.get("origin") != origin:
                self.issue("Blocked an unexpected request origin.")
                await route.abort()
                return
            response = await client.request(
                method,
                origin + path,
                content=req.post_data_buffer,
                headers={
                    "Origin": origin,
                    "Content-Type": req.headers.get("content-type", ""),
                },
            )
            if not response.is_success:
                self.issue("A test server request failed.")
            elif method != "GET":
                self.writes.append(method)
            elif path == "/api/records":
                self.reads += 1
            headers = {
                key: response.headers[key]
                for key in (
                    "content-type",
                    "content-security-policy",
                    "cache-control",
                    "x-content-type-options",
                )
            }
            if path in ("/", "/index.html"):
                headers["content-security-policy"] += (
                    "; sandbox allow-scripts allow-same-origin allow-forms; worker-src 'none'"
                )
            await route.fulfill(
                status=response.status_code, headers=headers, body=response.content
            )

        await context.add_init_script(script=_LOCKDOWN)
        await context.route("**/*", intercept)
        await context.route_web_socket("**/*", block_socket)
        self.step = "Render the page"
        await page.goto(origin + "/", wait_until="networkidle")
        await page.locator("body").wait_for(state="visible")
        if self.runner:
            if self.probe:
                await workflow.exercise(self, page, self.runner, self.probe)
            else:
                self.partial = True
                self.issue(
                    "The server started. This app has no supported data test plan."
                )
        for width in _WIDTHS:
            self.step = f"Render at {width}px"
            await page.set_viewport_size({"width": width, "height": 850})
            rendered, overflow = await page.evaluate("""async () => {
                await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
                return [
                  Boolean(document.body.innerText.trim() || document.querySelector('svg,canvas,img,input,button')),
                  document.documentElement.scrollWidth > innerWidth + 1
                ]
            }""")
            self.widths.append(width)
            if not rendered:
                self.issue(f"Blank page at {width}px.")
            elif overflow:
                self.issue(f"Horizontal scrolling at {width}px.")
            else:
                self.checks.append(f"Rendered without overflow at {width}px")

        if self.mode == "custom" and not self.runner:
            self.partial = True
            self.issue(
                "Docker Desktop or its test image is unavailable. Only the page was tested."
                if self.requested
                else "Offline page only. The custom server was not started. API calls received no data. Database actions were not tested."
            )
        if self.mode == "app":
            if await page.locator("form[data-mate-form]").count() == 1:
                await self.crud(page)
            else:
                self.partial = True
                self.issue("Custom form. Save, edit and delete were not tested.")
        if page.url != origin + "/":
            self.issue("Unexpected navigation during the test.")
        if "Uncaught JavaScript error." not in self.issues:
            self.checks.append("No uncaught JavaScript errors observed")
        self.step = "Close the temporary browser profile"
        await context.close()

    async def extra_fields(self, form, token, second=False):
        """Exercise the structured app's optional fields with synthetic values."""
        controls = form.locator("#fields [name^=field_]")
        values = {}
        for control in await controls.all():
            name = await control.get_attribute("name")
            kind = await control.evaluate("(node) => node.type")
            if kind == "select-one":
                count = await control.locator("option").count()
                selected = await control.select_option(index=int(second and count > 1))
                values[name] = selected[0]
            elif kind == "checkbox":
                await control.set_checked(not second)
                values[name] = not second
            else:
                value = {"number": 42, "date": "2026-03-20"}.get(
                    kind, f"Studio {token}"
                )
                await control.fill(str(value))
                values[name] = value
        return values

    async def collection(self, page, form, saved, token):
        from playwright.async_api import expect

        self.step = "Create a second record"
        other = secrets.token_hex(5)
        extra = await self.extra_fields(form, other, second=True)
        title = f"Other {other}"
        await form.locator("input[name=title]").fill(title)
        await form.locator("button[type=submit]").click()
        rows = page.locator("[data-mate-row]")
        await expect(rows).to_have_count(2, timeout=3500)
        stored = await asyncio.to_thread(_database, self.folder)
        if (
            len(stored) != 2
            or stored[:1] != saved
            or stored[1][1] != {"title": title, **extra}
            or self.writes != ["POST", "PATCH", "POST"]
        ):
            raise ValueError
        if await page.evaluate("document.documentElement.scrollWidth > innerWidth + 1"):
            self.issue("Horizontal scrolling with saved records at 320px.")

        self.step = "Search stored records"
        search = page.locator("#search")
        await search.fill(f"DATED {token}")
        await expect(rows).to_have_count(1, timeout=2000)
        await expect(rows).to_contain_text(saved[0][1]["title"], timeout=2000)
        if f"Studio {other}" in extra.values():
            await search.fill(f"Studio {other}")
            await expect(rows).to_contain_text(title, timeout=2000)
        await search.clear()
        await expect(rows).to_have_count(2, timeout=2000)
        self.checks.append("Found a record by partial title and cleared the search")

        choices = form.locator("#fields select")
        if await choices.count():
            self.step = "Filter choices with and without a search"
            control = choices.first
            key = await control.get_attribute("name")
            selector = page.locator("#filter")
            await expect(selector).to_be_visible(timeout=2000)
            await selector.select_option(value=extra[key])
            if extra[key] != saved[0][1][key]:
                await expect(rows).to_have_count(1, timeout=2000)
                await expect(rows).to_contain_text(title, timeout=2000)
                await search.fill(f"Updated {token}")
                await expect(rows).to_have_count(0, timeout=2000)
                await selector.select_option(value=saved[0][1][key])
                await expect(rows).to_contain_text(saved[0][1]["title"], timeout=2000)
                self.checks.append(
                    "Filtered two choices alone and combined with search"
                )
                await search.clear()
            else:
                await expect(rows).to_have_count(2, timeout=2000)
                self.checks.append("Selected the only available filter choice")
            await selector.select_option(value="")
            await expect(rows).to_have_count(2, timeout=2000)

        self.step = "Delete only the second record"
        await rows.filter(has_text=title).locator("[data-mate-delete]").click()
        await expect(rows).to_have_count(1, timeout=3500)
        await page.reload(wait_until="networkidle")
        await expect(rows).to_contain_text(saved[0][1]["title"], timeout=3500)
        if await asyncio.to_thread(_database, self.folder) != saved or self.writes != [
            "POST",
            "PATCH",
            "POST",
            "DELETE",
        ]:
            raise ValueError
        self.survivor = dict(saved[0][1], id=saved[0][0])
        self.checks.append("Deleted one record and reloaded the other unchanged")

    async def verify_restart(self, html, client):
        self.step = "Reopen saved records after restarting the local test server"
        with _records_page(html, self.folder) as fresh:
            response = await client.get(fresh + "/api/records")
            if response.status_code != 200 or response.json() != [self.survivor]:
                raise ValueError
        self.checks.append(
            "Restarted the test server and verified the edit and deletion via the API"
        )

    async def crud(self, page):
        from playwright.async_api import expect

        token = secrets.token_hex(5)
        initial, changed = f"First {token}", f"Updated {token}"
        form = page.locator("form[data-mate-form]")
        field = form.locator("input[name=title]")
        submit = form.locator("button[type=submit]")
        row = page.locator("[data-mate-row]").filter(has_text=token)
        edit = row.locator("[data-mate-edit]")
        self.step = "Create a record"
        extra = await self.extra_fields(form, token) if self.studio else {}
        await field.fill(initial)
        await submit.click()
        await expect(row).to_contain_text(initial, timeout=3500)
        stored = await asyncio.to_thread(_database, self.folder)
        if (
            len(stored) != 1
            or stored[0][1].get("title") != initial
            or (self.studio and stored[0][1] != {"title": initial, **extra})
            or self.writes != ["POST"]
        ):
            raise ValueError
        record_id = stored[0][0]
        self.checks.append("Created one SQLite record")
        self.step = "Reload saved data"
        reads = self.reads
        await page.reload(wait_until="networkidle")
        await expect(row).to_contain_text(initial, timeout=3500)
        if self.reads <= reads:
            raise ValueError
        self.checks.append("Reloaded the stored record")
        self.step = "Cancel an edit"
        await edit.click()
        await expect(field).to_have_value(initial, timeout=2500)
        await field.fill(f"Discard {token}")
        await form.locator("button[data-mate-cancel]").click()
        await expect(field).not_to_have_value(f"Discard {token}", timeout=2500)
        await expect(row).to_contain_text(initial, timeout=2500)
        if await asyncio.to_thread(_database, self.folder) != stored or self.writes != [
            "POST"
        ]:
            raise ValueError
        self.checks.append("Cancelled an edit without writing")
        self.step = "Edit the original record"
        await edit.click()
        await field.fill(changed)
        await submit.click()
        await expect(row).to_contain_text(changed, timeout=3500)
        data = await asyncio.to_thread(_database, self.folder)
        if (
            len(data) != 1
            or data[0][0] != record_id
            or data[0][1].get("title") != changed
            or (self.studio and data[0][1] != {"title": changed, **extra})
            or self.writes != ["POST", "PATCH"]
        ):
            raise ValueError
        self.checks.append("Updated the same SQLite record")
        if self.studio:
            await self.collection(page, form, data, token)
            return
        self.step = "Delete the record"
        await row.locator("[data-mate-delete]").click()
        await expect(row).to_have_count(0, timeout=3500)
        await page.reload(wait_until="networkidle")
        await expect(row).to_have_count(0, timeout=3500)
        if await asyncio.to_thread(_database, self.folder) or self.writes != [
            "POST",
            "PATCH",
            "DELETE",
        ]:
            raise ValueError
        self.checks.append("Deleted and reloaded the empty list")


def summary(result):
    state = {
        "passed": "passed",
        "partial": "partially tested",
        "failed": "failed",
        "unavailable": "not run",
    }[result["status"]]
    return f"Browser checks · {state}\n" + "\n".join(
        [*result["checks"], *result["issues"]]
    )


async def ready_for_testing():
    """No model requests, downloads, project code or network probes."""
    try:
        from playwright.async_api import async_playwright

        await isolated.Runner().preflight()
        async with asyncio.timeout(35), async_playwright() as driver:
            browser = await _launch(driver)
            await browser.close()
        return True
    except Exception:  # noqa: BLE001 - provider work must not start if preflight fails
        return False


def infrastructure_failure(report):
    issues = report.get("issues", [])
    return (
        report["status"] == "failed"
        and len(issues) == 1
        and issues[0]
        in {
            f"{step} did not complete."
            for step in (
                "Launch isolated browser",
                "Close the temporary browser profile",
                "Close the isolated test browser",
                "Close the test driver",
            )
        }
    )


async def check_browser(files, mode, *, isolated_test=False, probe=None):
    """A browser lifecycle timeout warrants one fresh profile, never new code."""
    result = await _attempt(files, mode, isolated_test=isolated_test, probe=probe)
    if infrastructure_failure(result):
        result = await _attempt(files, mode, isolated_test=isolated_test, probe=probe)
        if result["status"] == "passed":
            result["checks"].append(
                "Retested unchanged files after a browser startup or shutdown failure"
            )
    return result


async def _attempt(files, mode, *, isolated_test=False, probe=None):
    """Return bounded test evidence only. Never expose browser errors or user text."""
    with TemporaryDirectory(
        prefix="mate-browser-", ignore_cleanup_errors=True
    ) as folder:
        check = _Check(mode, Path(folder))
        check.requested = isolated_test and mode == "custom"
        if (
            mode not in ("build", "app", "custom")
            or not files.get("index.html")
            or (mode == "custom" and not files.get("app.js"))
        ):
            check.issue("This project has no supported browser entry point.")
            return check.report("unavailable")
        try:
            from playwright.async_api import async_playwright

            html = files["index.html"]
            if mode == "app":
                check.studio = START in html and END in html
                html = app_document(html)
            async with asyncio.timeout(_DEADLINE), async_playwright() as driver:
                browser = await _launch(driver)
                try:
                    if mode == "custom":
                        if check.requested:
                            check.step = "Start the generated server in Docker"
                            try:
                                async with isolated.Runner(files) as runner:
                                    check.runner, check.probe = runner, probe
                                    check.checks.append(
                                        "Started the generated server in an offline container"
                                    )
                                    await check.inspect(
                                        browser,
                                        "http://mate.invalid",
                                        None,
                                        source=files,
                                    )
                            except isolated.Unavailable:
                                pass
                        if check.runner is None:
                            await check.inspect(
                                browser, "http://mate.invalid", None, source=files
                            )
                    else:
                        async with httpx.AsyncClient(
                            trust_env=False, timeout=4
                        ) as client:
                            with _records_page(html, check.folder) as origin:
                                await check.inspect(browser, origin, client)
                            if check.survivor is not None:
                                await check.verify_restart(html, client)
                    check.step = "Close the isolated test browser"
                finally:
                    # The enclosing deadline covers normal browser shutdown too.
                    # Avoid a competing timeout while Windows releases the profile.
                    if asyncio.current_task().cancelling():
                        await asyncio.wait_for(browser.close(), timeout=5)
                    else:
                        await browser.close()
                check.step = "Close the test driver"
        except (ImportError, _Unavailable, NotImplementedError, FileNotFoundError):
            check.issue(
                "Browser unavailable. Install Chromium, Microsoft Edge or Chrome."
            )
            return check.report("unavailable")
        except Exception:  # noqa: BLE001 - never share generated browser errors
            check.issue(check.step + " did not complete.")
            return check.report("failed")
        return check.report(
            "partial" if check.partial and len(check.issues) == 1 else None
        )
