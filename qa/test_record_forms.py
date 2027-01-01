"""Exercise the default form behavior with both the preview and the exported app."""

import io
import threading
import zipfile
from http.server import ThreadingHTTPServer

import pytest
from playwright.sync_api import expect, sync_playwright

from mate import preview, records
from mate.artifact import bundle
from qa.renderer import launch_browser

PAGE = """<!DOCTYPE html><html><body>
<form><input required aria-label="Title"><button>Add</button></form><output></output>
<script>
document.querySelector('button').addEventListener('click', async () => {
  const title = document.querySelector('input').value;
  const result = await fetch('/api/records', {method:'POST',
    headers:{'Content-Type':'application/json'},body:JSON.stringify({title})});
  document.querySelector('output').textContent = (await result.json()).title;
});
</script></body></html>"""


@pytest.mark.parametrize("mode", ["export", "preview"])
def test_form_saves_once_without_navigation(mode, tmp_path, monkeypatch):
    monkeypatch.setattr(records, "ROOT", tmp_path)
    files = {"index.html": PAGE}
    if mode == "export":
        with zipfile.ZipFile(io.BytesIO(bundle("app", files))) as archive:
            page_source = archive.read("index.html").decode()
    else:
        page_source = preview.render("app", files)
    (tmp_path / "index.html").write_text(page_source, encoding="utf-8")
    with (
        ThreadingHTTPServer(("127.0.0.1", 0), records.Handler) as server,
        sync_playwright() as pw,
        launch_browser(pw) as browser,
    ):
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            page = browser.new_page()
            failures = []
            page.on(
                "console",
                lambda msg: failures.append(msg.text) if msg.type == "error" else None,
            )
            page.on("pageerror", lambda err: failures.append(str(err)))
            url = f"http://127.0.0.1:{server.server_port}/"
            page.goto(url)
            box = page.get_by_role("textbox")
            box.fill("First")
            page.get_by_role("button").click(timeout=3000)
            expect(page.locator("output")).to_have_text("First")
            box.fill("Second")
            box.press("Enter")
            expect(page.locator("output")).to_have_text("Second")
            assert page.url == url
            assert page.evaluate("fetch('/api/records').then(r => r.json())") == [
                {"title": "First", "id": 1},
                {"title": "Second", "id": 2},
            ]
            assert not failures
        finally:
            server.shutdown()
            thread.join(timeout=3)
