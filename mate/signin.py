"""Short-lived, in-memory authorization sessions for the installed provider CLIs."""

from __future__ import annotations

import asyncio
import contextlib
import re
import tempfile
import time
from urllib.parse import parse_qs, urlsplit

from .domain import Member, Problem
from .providers import HIDDEN, environment

LOGIN = {
    "claude": ("auth", "login", "--claudeai"),
    "copilot": ("login", "--device-code"),
}
MODELS = {"claude": "sonnet", "copilot": "auto"}
DEVICE = "https://github.com/login/device"
LIFETIME = 900
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
CODE = re.compile(
    r"(?i:\b(?:enter|use|your)(?: the)?(?: one-time| device| user)? code(?: is)?\s*:?\s*)([A-Z0-9]{4}-[A-Z0-9]{4})(?![\w-])"
)


def _claude_url(text):
    """Expose only an OAuth request for a local CLI callback, never a callback itself."""
    for candidate in re.findall(r"https://[^\s<>\"']{1,4096}(?=\s|$)", text):
        try:
            url = urlsplit(candidate)
            if (
                url.netloc
                not in ("claude.ai", "console.anthropic.com", "platform.claude.com")
                or url.path != "/oauth/authorize"
                or url.fragment
            ):
                continue
            params = parse_qs(url.query, keep_blank_values=True, max_num_fields=25)
            if any(
                len(values) != 1
                or re.search(r"token|secret|password|verifier", key, re.IGNORECASE)
                for key, values in params.items()
            ):
                continue
            if params.get("response_type") != ["code"] or params.get(
                "code", ["true"]
            ) != ["true"]:
                continue
            redirect = params.get("redirect_uri", [""])[0]
            if re.fullmatch(
                r"http://(?:localhost|127\.0\.0\.1):\d{1,5}/callback", redirect
            ):
                return candidate
        except ValueError:
            continue
    return ""


def _failure(text):
    # Never forward vendor output to the browser. It can contain credentials.
    if re.search("expired|timed out|timeout", text, re.IGNORECASE):
        return "Authorization expired. Start again to get a new sign-in request."
    if re.search("denied|declined|cancelled|canceled", text, re.IGNORECASE):
        return "Authorization was declined or cancelled. Start again when ready."
    if re.search("subscription|upgrade|plan required", text, re.IGNORECASE):
        return "Check that the selected account includes access to this tool."
    if re.search("credential store|plaintext|keychain", text, re.IGNORECASE):
        return "The tool could not save your login. Check Windows Credential Manager."
    return "The provider did not complete sign-in. Retry and finish authorization in the same browser."


def _status(state="idle", message="", *, code="", url="", expires_at=0):
    return {
        "state": state,
        "message": message,
        "code": code,
        "url": url,
        "expires_at": expires_at,
    }


class SignIns:
    def __init__(self, providers):
        self.providers = providers
        self._states = {}
        self._tasks = {}

    def snapshot(self, provider):
        return self._states.get(provider, _status()).copy()

    async def start(self, provider):
        if provider not in LOGIN:
            raise Problem("This connection does not support guided sign-in.")
        binary = self.providers.binaries.get(provider)
        if not binary:
            raise Problem("Install the provider's command-line tool first.")
        task = self._tasks.get(provider)
        if task is None or task.done():
            self._states[provider] = _status(
                "starting", "Starting the provider's sign-in process."
            )
            self._tasks[provider] = asyncio.create_task(self._run(provider, binary))
        return self.snapshot(provider)

    async def cancel(self, provider):
        task = self._tasks.get(provider)
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if self._tasks.get(provider) is task:
                self._states[provider] = _status(
                    "cancelled", "Sign-in stopped. You can start again."
                )
        return self.snapshot(provider)

    async def shutdown(self):
        await asyncio.gather(*(self.cancel(p) for p in list(self._tasks)))
        self._tasks.clear()
        self._states.clear()

    async def _run(self, p, binary):
        try:
            async with asyncio.timeout(LIFETIME):
                with tempfile.TemporaryDirectory(
                    dir=self.providers.work, ignore_cleanup_errors=True
                ) as cwd:
                    error = await self._authorize(p, binary, cwd)
            if error:
                self._states[p] = _status("failed", error)
                return
            self._states[p] = _status(
                "verifying", "Authorization finished. Checking for a live model reply."
            )
            async with asyncio.timeout(120):
                await self.providers.discover(p)
                if p == "claude" and self.providers.states.get(p) == "Sign in":
                    await asyncio.sleep(1)
                    await self.providers.discover(p)
                    if self.providers.states.get(p) == "Sign in":
                        self._states[p] = _status(
                            "failed",
                            "Claude Code did not save a sign-in. Check the account and try again.",
                        )
                        return
                reply = await self.providers.call(
                    Member(provider=p, model=MODELS[p]),
                    "Do not use tools. Reply only OK to confirm connection.",
                    short=True,
                )
                if not reply.strip():
                    raise Problem("Empty reply")
            self._states[p] = _status(
                "verified", "Connected. A model replied through MATE."
            )
        except TimeoutError:
            checking = self._states[p]["state"] == "verifying"
            self._states[p] = _status(
                "failed",
                "Verification timed out. Use Test to check the connection."
                if checking
                else _failure("expired"),
            )
        except Exception:  # noqa: BLE001 - redact all errors at the authorization boundary
            checking = self._states[p]["state"] == "verifying"
            self._states[p] = _status(
                "failed",
                "The model did not reply. Check account access and usage limits, then use Test."
                if checking
                else "Could not start sign-in. Check the installed command-line tool and retry.",
            )

    async def _authorize(self, p, binary, cwd):
        expiry = int(time.time()) + LIFETIME
        proc = await asyncio.create_subprocess_exec(
            binary,
            *LOGIN[p],
            cwd=cwd,
            env=environment(),
            creationflags=HIDDEN,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            message = (
                "Finish authorizing Claude Code in your browser."
                if p == "claude"
                else "Waiting for GitHub to issue a device code."
            )
            self._states[p] = _status("waiting", message, expires_at=expiry)
            tail = ""
            while True:
                # A newly opened browser can keep an inherited pipe alive after CLI exit.
                try:
                    async with asyncio.timeout(2):
                        chunk = await proc.stdout.read(4096)
                except TimeoutError:
                    if proc.returncode is not None:
                        break
                    continue
                if not chunk:
                    break
                tail = ANSI.sub("", tail + chunk.decode("utf8", "replace"))[-16384:]
                if p == "copilot":
                    match = CODE.search(tail)
                    if match and DEVICE in tail:
                        self._states[p] = _status(
                            "waiting",
                            "Enter this code on GitHub, then authorize GitHub Copilot CLI.",
                            code=match[1],
                            url=DEVICE,
                            expires_at=expiry,
                        )
                elif url := _claude_url(tail):
                    self._states[p] = _status(
                        "waiting", message, url=url, expires_at=expiry
                    )
            return _failure(tail) if await proc.wait() else ""
        finally:
            if proc.returncode is None:
                # Never kill a browser the CLI may have opened.
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(3):
                        await proc.wait()
