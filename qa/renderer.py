"""Start an isolated browser that can render before testing the UI."""

from playwright.sync_api import Error

from mate.browsercheck import _FRAME_CHECK, _RENDERERS


def launch_browser(pw):
    for channel, flags in _RENDERERS:
        try:
            browser = pw.chromium.launch(
                headless=True, channel=channel, args=flags, timeout=9000
            )
        except Error:
            continue
        ready = False
        try:
            page = browser.new_page()
            frames = page.evaluate(_FRAME_CHECK)
            page.close()
            if frames:
                ready = True
                return browser
        except Error:
            pass
        finally:
            if not ready:
                browser.close()
    raise RuntimeError("No responsive Chromium browser available.")
