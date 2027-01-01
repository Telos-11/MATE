"""Installed, signed-in tools and direct HTTPS APIs. Each adapter returns a final message."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx
import psutil
from pydantic import ValidationError

from .domain import BadOutput, ConnectionFailed, Member, Problem, RateLimited
from .manager import CAP, measure

HEALTH_KEY = "model-health/ollama/v1"


class _InvalidModel(Problem):
    """A model-specific failure on a known-good probe, not a service outage."""


HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
LOCAL_CLIENTS = {"claude_local": "claude", "copilot_local": "copilot"}
LOCAL = {"ollama", *LOCAL_CLIENTS}
LABELS = {
    "codex": "Codex",
    "agy": "Antigravity",
    "claude": "Claude Code",
    "copilot": "GitHub Copilot",
    "ollama": "Ollama",
    "claude_local": "Claude Code · local",
    "copilot_local": "Copilot CLI · local",
    "openai": "OpenAI API",
    "anthropic": "Claude API",
    "gemini": "Gemini API",
    "zai": "GLM · Z.AI API",
    "deepseek": "DeepSeek API",
}
ENV = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "zai": "ZAI_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
}
CHAT_COMPLETIONS = {
    "zai": "https://api.z.ai/api/paas/v4/chat/completions",
    "deepseek": "https://api.deepseek.com/chat/completions",
}
DEFAULT_EFFORT_ONLY = LOCAL | {"anthropic", "gemini"} | CHAT_COMPLETIONS.keys()
KNOWN = {
    "codex": ["gpt-6-sol", "gpt-5.5"],
    "agy": ["gemini-4-hydrogen-low", "gemini-helium-high"],
    "claude": ["sonnet", "opus", "haiku"],
    "copilot": ["auto"],
    "ollama": [],
    "openai": ["gpt-5.5", "gpt-5.4-mini"],
    "anthropic": ["claude-sonnet-4-6", "claude-opus-4-7"],
    "gemini": ["gemini-3.5-flash", "gemini-3.1-pro-preview"],
    "zai": ["glm-5.3-flash", "glm-5.4", "glm-5.3", "glm-4.7"],
    "deepseek": ["deepseek-flash", "deepseek-v4-pro"],
}
EFFORTS = ["default", "low", "medium", "high", "xhigh", "max"]
CHAT_LEVELS = {
    provider: {model: ["default", "low", "high", "max"] for model in models}
    for provider, models in {
        "zai": ("glm-5.3-flash", "glm-5.4", "glm-5.3"),
        "deepseek": ("deepseek-flash", "deepseek-v4-pro"),
    }.items()
}
AUTH = {
    "codex": ["login"],
    "agy": ["login"],
    "claude": ["auth", "login"],
    "copilot": ["login"],
}


def executable(key, root):
    suffix = ".exe" if os.name == "nt" else ""
    paths = []
    if key == "codex" and os.getenv("APPDATA"):
        d = (
            Path(os.environ["APPDATA"])
            / "npm/node_modules/@openai/codex/node_modules/@openai"
        )
        paths.extend(d.glob("codex-win32-*/vendor/*-pc-windows-msvc/bin/codex.exe"))
    if key == "claude":
        paths.append(
            root / "node_modules/@anthropic-ai/claude-code-win32-x64/claude.exe"
        )
    if key == "copilot":
        paths.append(root / "node_modules/@github/copilot-win32-x64/copilot.exe")
    paths.extend([root / (key + suffix), Path.home() / ".local/bin" / (key + suffix)])
    paths.extend(
        Path(p) / (key + suffix) for p in os.get_exec_path() if os.path.isabs(p)
    )
    return next(
        (
            str(p)
            for p in paths
            if p.is_file() and os.access(p, os.X_OK) and p.stat().st_size
        ),
        None,
    )


def environment():
    keep = [
        "USER",
        "USERNAME",
        "HOME",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "APPDATA",
        "LOCALAPPDATA",
        "SYSTEMROOT",
        "WINDIR",
        "PROGRAMFILES",
        "PROGRAMDATA",
        "PATH",
        "COMSPEC",
        "PATHEXT",
        "TEMP",
        "TMP",
        "LANG",
        "XDG_CONFIG_HOME",
    ]
    return {k: v for k, v in os.environ.items() if k.upper() in keep}


def stop_tree(pid):
    try:
        p = psutil.Process(pid)
        children = p.children(recursive=True)
        for item in [p, *children]:
            try:
                item.kill()
            except psutil.Error:
                pass
    except psutil.Error:
        pass


async def process(args, cwd, payload="", seconds=230, *, env=None):
    proc = await asyncio.create_subprocess_exec(
        *args,
        cwd=cwd,
        env=environment() if env is None else env,
        creationflags=HIDDEN,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    async def read(stream):
        data = bytearray()
        while chunk := await stream.read(65536):
            if len(data) + len(chunk) > 4_000_000:
                raise Problem("The tool exceeded its response size limit.")
            data.extend(chunk)
        return data.decode("utf8", "replace")

    async def send():
        try:
            proc.stdin.write(payload.encode())
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            proc.stdin.close()

    try:
        async with asyncio.timeout(seconds):
            out, err, _, code = await asyncio.gather(
                read(proc.stdout), read(proc.stderr), send(), proc.wait()
            )
            return code, out.strip(), err
    finally:
        if proc.returncode is None:
            stop_tree(proc.pid)
            await proc.wait()


def usage_windows(result):
    """Keep only the Codex usage windows. Do not store account or billing data."""
    if not isinstance(result, dict):
        return []
    main = result.get("rateLimits")
    if not isinstance(main, dict) or main.get("limitId") not in (None, "codex"):
        return []
    windows = []
    for key in ("primary", "secondary"):
        item = main.get(key)
        if not isinstance(item, dict):
            continue
        used, reset = item.get("usedPercent"), item.get("resetsAt")
        if type(used) not in (int, float) or not 0 <= used <= 100:
            continue
        if reset is not None and (
            type(reset) is not int
            or not time.time() < reset < time.time() + 366 * 86400
        ):
            continue
        windows.append({"used": used, "reset": reset})
    return windows


async def codex_usage(binary, work):
    """Read-only app-server query. No thread, turn, prompt, login or credit changes."""
    if not binary:
        return None
    try:
        with tempfile.TemporaryDirectory(dir=work, ignore_cleanup_errors=True) as cwd:
            proc = await asyncio.create_subprocess_exec(
                binary,
                "app-server",
                "--listen",
                "stdio://",
                cwd=cwd,
                env=environment(),
                creationflags=HIDDEN,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:

                async def exchange(message):
                    proc.stdin.write((json.dumps(message) + "\n").encode())
                    await proc.stdin.drain()
                    while raw := await proc.stdout.readline():
                        reply = json.loads(raw)
                        if isinstance(reply, dict) and reply.get("id") == message["id"]:
                            return reply.get("result")
                    return None

                async with asyncio.timeout(9):
                    ready = await exchange(
                        {
                            "id": 1,
                            "method": "initialize",
                            "params": {
                                "clientInfo": {
                                    "name": "mate",
                                    "title": "MATE",
                                    "version": "1.9.0",
                                }
                            },
                        }
                    )
                    if ready is None:
                        return None
                    proc.stdin.write(b'{"method":"initialized","params":{}}\n')
                    return await exchange(
                        {"id": 2, "method": "account/rateLimits/read"}
                    )
            finally:
                proc.stdin.close()
                try:
                    await asyncio.wait_for(proc.wait(), 1.5)
                except TimeoutError:
                    stop_tree(proc.pid)
                    await proc.wait()
    except (OSError, TimeoutError, ValueError, RecursionError):
        return None


def cli_args(binary, member, prompt, native=False):
    p, model, effort = member.provider, member.model, member.effort
    extra = [] if effort == "default" else ["--effort", effort]
    if p == "codex":
        if native:
            raise Problem(
                "Codex coordinates and reviews only. Select a specialist to write files."
            )
        args = [
            "exec",
            "--ephemeral",
            "--ignore-user-config",
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
            "-c",
            'approval_policy="never"',
            "-c",
            'web_search="disabled"',
            "-c",
            "features.multi_agent=false",
            "-c",
            "features.shell_tool=false",
        ]
        if extra:
            args += ["-c", f'model_reasoning_effort="{effort}"']
        args += ["--model", model, "-"]
    elif p == "claude":
        args = [
            "-p",
            "--safe-mode",
            "--restricted",
            "--tools",
            "Read,Write,Edit,Glob,Grep" if native else "",
            "--strict-mcp-config",
            "--no-session-persistence",
            "--permission-mode",
            "acceptEdits" if native else "dontAsk",
            "--output-format",
            "json",
            "--model",
            model,
            *extra,
        ]
    elif p == "copilot":
        args = [
            "--silent",
            "--no-ask-user",
            "--no-auto-update",
            "--no-custom-instructions",
            "--disable-builtin-mcps",
            "--available-tools",
            "view,edit,create" if native else "mate_no_tools",
            "--model",
            model,
        ]
        if native:
            args += ["--sandbox", "--allow-tool", "write", "--allow-tool", "read"]
        if extra:
            args += ["--reasoning-effort", effort]
        args += [
            "-p",
            "Implement the task provided via stdin in the current folder."
            if native
            else "Answer the task provided via stdin. Use no tools. Return only the requested content.",
        ]
    elif p == "agy":
        blocked = ["command", "mcp", "read_url", "execute_url"]
        if not native:
            blocked += ["read_file", "write_file"]
        deny = [x + "(*)" for x in blocked]
        args = [
            "--no-server",
            "--disable-slash-commands",
            "--mode",
            "accept-edits" if native else "plan",
            "--settings",
            json.dumps({"permissions": {"deny": deny}}),
            "--model",
            model,
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            *extra,
        ]
        if native:
            args.append("--sandbox")
        prompt = json.dumps({"event": "user", "message": {"content": prompt}}) + "\n"
    else:
        raise Problem("Unknown command-line tool.")
    return [binary, *args], prompt


def local_command(binary, member, prompt, url, folder, short, structured=False):
    """Run a client with a disposable profile and only the selected Ollama endpoint."""
    if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}", url):
        raise Problem("A local Ollama address is required.")
    client = LOCAL_CLIENTS[member.provider]
    model = member.model
    args, data = cli_args(
        binary, member.model_copy(update={"provider": client}), prompt
    )
    env = environment()
    env.update(HOME=folder, USERPROFILE=folder)
    limit = "1800" if short else "4096"
    if client == "claude":
        env.update(
            CLAUDE_CONFIG_DIR=folder,
            ANTHROPIC_BASE_URL=url,
            ANTHROPIC_AUTH_TOKEN="ollama",
            ANTHROPIC_API_KEY="",
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
            ANTHROPIC_DEFAULT_HAIKU_MODEL=model,
            ANTHROPIC_DEFAULT_SONNET_MODEL=model,
            ANTHROPIC_DEFAULT_OPUS_MODEL=model,
            CLAUDE_CODE_MAX_OUTPUT_TOKENS=limit,
        )
        args.extend(
            [
                "--max-turns",
                "1",
                "--system-prompt",
                "You are a specialist. Give one short actionable recommendation in plain English without code or tools. Maximum 3 sentences."
                if short and not structured
                else "Answer the request directly. Do not use tools.",
            ]
        )
    else:
        env.update(
            COPILOT_OFFLINE="true",
            COPILOT_PROVIDER_BASE_URL=url + "/v1",
            COPILOT_PROVIDER_TYPE="openai",
            COPILOT_PROVIDER_WIRE_API="completions",
            COPILOT_MODEL=model,
            COPILOT_HOME=folder,
            COPILOT_CACHE_HOME=folder,
            COPILOT_PLUGIN_DIR_ONLY="true",
            COPILOT_PROVIDER_MAX_PROMPT_TOKENS="8192",
            COPILOT_PROVIDER_MAX_OUTPUT_TOKENS=limit,
        )
        # With -p, piped text becomes ancillary context. Use stdin as the prompt.
        args = args[:-2] + ["--sync-session=off", "--disable-client-telemetry"]
    return args, data, env


def cli_output(p, text):
    if p == "claude":
        row = json.loads(text)
        if row.get("is_error"):
            raise Problem("Claude Code stopped. Check your sign-in and account limits.")
        return row["result"]
    if p == "agy":
        for line in text.splitlines():
            if not line.startswith("{"):
                continue
            event = json.loads(line)
            if (
                event.get("event") == "result"
                and event["result"].get("status") == "SUCCESS"
            ):
                return event["result"]["response"]
        raise Problem(
            "Antigravity did not complete its turn. Check sign-in and model access."
        )
    return text


class Providers:
    def __init__(self, store, tools, local_url, work):
        self.store = store
        self.tools = tools
        self.url = local_url
        self.work = work
        self.binaries = {k: executable(k, tools) for k in AUTH}
        self.models = {k: list(v) for k, v in KNOWN.items()}
        self.levels = {}
        self.states = {}
        self.verified = {k: set() for k in LABELS}
        self.unavailable = {k: set() for k in LABELS}
        self.digests = {}
        self._probes = {}
        self.cooldowns = {}
        self.usage = []
        self.usage_lock = asyncio.Lock()
        self.gates = {k: asyncio.Semaphore(1 if k == "ollama" else 2) for k in LABELS}
        for client in LOCAL_CLIENTS:
            self.gates[client] = self.gates["ollama"]

    def set_key(self, p, value):
        if p not in ENV or sys.platform != "win32":
            raise Problem("Use an environment key for this connection.")
        if value and (
            len(value) < 12
            or len(value) > 4096
            or not re.fullmatch(r"[\x21-\x7e]+", value)
        ):
            raise Problem("Invalid API key.")
        import win32crypt

        blob = (
            win32crypt.CryptProtectData(
                value.encode(), "MATE " + p, None, None, None, 1
            )
            if value
            else None
        )
        self.store.save("key/" + p, blob)
        self.states.pop(p, None)
        self.verified[p].clear()

    def _local_inventory(self, tags):
        current = {
            m["name"]: m.get("digest") if isinstance(m.get("digest"), str) else None
            for m in tags
            if "cloud" not in m["name"].lower()
            and not m.get("remote_model")
            and not m.get("remote_host")
        }
        try:
            health = json.loads(self.store.setting(HEALTH_KEY) or "{}")
        except (ValueError, TypeError):
            health = {}
        if not isinstance(health, dict):
            health = {}
        for name in list(current):
            try:
                Member(provider="ollama", model=name)
            except ValidationError:
                current.pop(name)
        for group, flag in ((self.verified, True), (self.unavailable, False)):
            for p in LOCAL:
                group[p].intersection_update(
                    name
                    for name, digest in current.items()
                    if name in self.digests and self.digests[name] == digest
                )
            group["ollama"].update(
                name
                for name, digest in current.items()
                if digest and health.get(name) == [digest, flag]
            )
        self.models["ollama"] = sorted(current)
        self.digests = current

    def _health(self, name, digest, ok):
        if name not in self.digests or digest != self.digests[name]:
            return False
        yes, no = self.verified["ollama"], self.unavailable["ollama"]
        if name in (yes if ok else no):
            return True
        (yes if ok else no).add(name)
        (no if ok else yes).discard(name)
        if digest:
            saved = {
                m: [self.digests[m], m in yes] for m in yes | no if self.digests.get(m)
            }
            self.store.save(HEALTH_KEY, json.dumps(saved).encode())
        return True

    def needs_probe(self, name):
        return (
            name in self.models["ollama"]
            and name not in self.verified["ollama"]
            and name not in self.unavailable["ollama"]
        )

    async def probe_local(self, name):
        if name not in self.digests:
            return False
        digest = self.digests[name]
        key = (name, digest)
        if key in self._probes:
            return await asyncio.shield(self._probes[key])

        async def check():
            failures = 0
            for _ in range(2):
                if name not in self.digests or self.digests[name] != digest:
                    return False
                try:
                    await self.call(
                        Member(provider="ollama", model=name),
                        "Reply with OK.",
                        short=True,
                    )
                    return self._health(name, digest, True)
                except _InvalidModel:
                    failures += 1
                except Problem:
                    continue
            if failures == 2:
                self._health(name, digest, False)
            return False

        task = self._probes[key] = asyncio.create_task(check())
        try:
            return await task
        finally:
            self._probes.pop(key, None)

    def key(self, p):
        blob = self.store.setting("key/" + p)
        if blob:
            import win32crypt

            try:
                return win32crypt.CryptUnprotectData(blob, None, None, None, 1)[
                    1
                ].decode()
            except Exception:  # noqa: BLE001 - hide all native credential errors
                raise Problem("Re-enter the key under this Windows account.") from None
        if not os.getenv(ENV[p]):
            raise Problem("Add an API key first.")
        return os.environ[ENV[p]]

    async def refresh_usage(self):
        async with self.usage_lock:
            self.usage = usage_windows(
                await codex_usage(self.binaries.get("codex"), self.work)
            )
            return self.usage

    async def check_usage(self):
        windows = await self.refresh_usage()
        blocked = [w for w in windows if w["used"] >= 100]
        if blocked:
            wake = max(w["reset"] or time.time() + 900 for w in blocked) + 5
            raise RateLimited(
                "Codex usage is full. MATE will check the limit again before sending any work.",
                wake,
            )

    async def discover(self, key):
        if key == "codex":
            self.usage = []
        if key in AUTH:
            self.binaries[key] = executable(key, self.tools)
            if not self.binaries[key]:
                self.states.pop(key, None)
        try:
            if key == "ollama":
                async with httpx.AsyncClient(trust_env=False, timeout=4) as client:
                    resp = await client.get(self.url + "/api/tags")
                    resp.raise_for_status()
                    self._local_inventory(resp.json()["models"])
                return
            binary = self.binaries.get(key)
            if not binary:
                return
            with tempfile.TemporaryDirectory(dir=self.work) as cwd:

                async def query(*args):
                    return await process([binary, *args], cwd, seconds=25)

                if key == "codex":
                    code, _, _ = await query("login", "status")
                    if code:
                        self.states[key] = "Sign in"
                    elif self.states.get(key) != "Verified":
                        self.states[key] = "Signed in"
                    _, raw, _ = await query("debug", "models", "--bundled")
                    rows = json.loads(raw)
                    if isinstance(rows, dict):
                        rows = rows["models"]
                    for m in rows:
                        if m.get("visibility") == "list":
                            self.levels[m["slug"]] = ["default"] + [
                                e["effort"]
                                for e in m["supported_reasoning_levels"]
                                if e["effort"] in EFFORTS[1:]
                                or e["effort"] == "minimal"
                            ]
                    if self.levels:
                        self.models[key] = list(self.levels)
                    if not code:
                        await self.refresh_usage()
                elif key == "claude":
                    _, raw, _ = await query("auth", "status", "--json")
                    if not json.loads(raw).get("loggedIn"):
                        self.states[key] = "Sign in"
                    elif self.states.get(key) != "Verified":
                        self.states[key] = "Signed in"
                elif key == "agy":
                    code, raw, _ = await query("models")
                    ids = [
                        line.split()[0]
                        for line in raw.splitlines()
                        if re.match(r"^[a-z][\w.-]+[\t ]+", line)
                    ]
                    if not code and ids:
                        self.models[key] = ids
                        if self.states.get(key) != "Verified":
                            self.states[key] = "Models available"
        except (
            OSError,
            ValueError,
            httpx.HTTPError,
            KeyError,
            TypeError,
            AttributeError,
            Problem,
            TimeoutError,
        ):
            if key == "ollama":
                self.models[key] = []
            else:
                self.states.pop(key, None)

    def catalog(self):
        result = []
        for p, name in LABELS.items():
            state = self.states.get(p)
            if p in AUTH:
                state = state or ("Needs test" if self.binaries[p] else "Not installed")
            elif p in LOCAL:
                state = (state or "Local") if self.models["ollama"] else "Offline"
                if p in LOCAL_CLIENTS and not self.binaries.get(LOCAL_CLIENTS[p]):
                    state = "Not installed"
            else:
                state = state or (
                    "Key stored"
                    if self.store.setting("key/" + p)
                    else "Environment"
                    if os.getenv(ENV[p])
                    else "Add key"
                )
            efforts = ["default"] if p in DEFAULT_EFFORT_ONLY else EFFORTS
            result.append(
                {
                    "id": p,
                    "label": name,
                    "state": state,
                    "models": [
                        m
                        for m in self.models["ollama" if p in LOCAL else p]
                        if m not in self.unavailable["ollama" if p in LOCAL else p]
                    ],
                    "verified_models": sorted(self.verified[p]),
                    "unavailable_models": sorted(self.unavailable[p]),
                    "efforts": efforts,
                    "levels": self.levels if p == "codex" else CHAT_LEVELS.get(p, {}),
                    "login": bool(self.binaries.get(p)),
                    "native": p in AUTH and p != "codex",
                    "api": p in ENV,
                    "local": p in LOCAL,
                    "retry_at": self.cooldowns.get(p, 0),
                    **(
                        {
                            "usage": [
                                w
                                for w in self.usage
                                if not w["reset"] or w["reset"] > time.time()
                            ]
                        }
                        if p == "codex"
                        else {}
                    ),
                    "usable": state
                    not in (
                        "Sign in",
                        "Not installed",
                        "Offline",
                        "Add key",
                        "Key rejected",
                    ),
                }
            )
        return result

    def check(self, m):
        p = m.provider
        if p not in LABELS or (p in AUTH and not self.binaries.get(p)):
            raise Problem("Install the selected provider first.")
        if p in ENV:
            self.key(p)
        if self.states.get(p) == "Sign in" and p in ("codex", "claude"):
            raise Problem("Sign in using Connections and refresh before starting.")
        if p in LOCAL_CLIENTS and not self.binaries.get(LOCAL_CLIENTS[p]):
            raise Problem("Install the selected local client first.")
        if p in LOCAL and (
            m.model not in self.models["ollama"]
            or "cloud" in m.model.lower()
            or m.model == "auto"
        ):
            raise Problem("The selected local model is unavailable.")
        if (
            p == "codex"
            and m.model in self.levels
            and m.effort not in self.levels[m.model]
        ):
            raise Problem("Select an available Codex effort level.")
        if p in CHAT_LEVELS:
            if m.effort not in CHAT_LEVELS[p].get(m.model, ["default"]):
                raise Problem("Select an available effort for this model.")
        elif p in DEFAULT_EFFORT_ONLY and m.effort != "default":
            raise Problem("Use this provider’s model-specific defaults.")
        if time.time() < self.cooldowns.get(p, 0):
            raise RateLimited(
                LABELS[p] + " is cooling down after a rate limit.", self.cooldowns[p]
            )

    def limited(self, p, delay=3600):
        self.cooldowns[p] = time.time() + max(1, delay)
        raise RateLimited(
            LABELS[p] + " reported a rate or usage limit. No account switch was made.",
            self.cooldowns[p],
        )

    async def online(self, m, task):
        p = m.provider
        token = self.key(p)
        body = {"model": m.model}
        if p == "openai":
            url = "https://api.openai.com/v1/responses"
            headers = {"Authorization": "Bearer " + token}
            body.update(input=task, store=False)
            if m.effort != "default":
                body["reasoning"] = {"effort": m.effort}
        elif p == "anthropic":
            url = "https://api.anthropic.com/v1/messages"
            headers = {"x-api-key": token, "anthropic-version": "2023-06-01"}
            body.update(messages=[{"role": "user", "content": task}], max_tokens=16384)
        elif p in CHAT_COMPLETIONS:
            url = CHAT_COMPLETIONS[p]
            headers = {"Authorization": "Bearer " + token}
            body.update(messages=[{"role": "user", "content": task}], max_tokens=16384)
            if m.effort != "default":
                body["reasoning_effort"] = m.effort
        else:
            if not re.fullmatch(r"[\w.-]+", m.model):
                raise Problem("Enter a Gemini model ID.")
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{m.model}:generateContent"
            headers = {"x-goog-api-key": token}
            body = {"contents": [{"parts": [{"text": task}]}]}
        async with httpx.AsyncClient(timeout=220, trust_env=False) as client:
            r = await client.post(url, headers=headers, json=body)
        if r.status_code in (402, 429) or (
            r.status_code in (400, 403)
            and re.search(
                r"insufficient_quota|insufficient.balance|credit balance is too low|usage.limit.exceeded|insufficient.credits",
                r.text,
                re.IGNORECASE,
            )
        ):
            raw = r.headers.get("retry-after", "").strip()
            try:
                delay = (
                    int(raw)
                    if raw.isdigit() and len(raw) <= 9
                    else parsedate_to_datetime(raw).timestamp() - time.time()
                )
            except (ValueError, TypeError, OverflowError, OSError):
                delay = 3600
            self.limited(p, delay)
        if not r.is_success:
            if r.status_code == 401:
                self.states[p] = "Key rejected"
                self.verified[p].clear()
            raise Problem(
                f"{LABELS[p]} rejected this call (HTTP {r.status_code}). Check the key, model and account limits."
            )
        data = r.json()
        if p in CHAT_COMPLETIONS:
            choice = data["choices"][0]
            if choice.get("finish_reason") == "length":
                raise BadOutput(f"{LABELS[p]} reached its output limit.")
            if choice.get("finish_reason") != "stop":
                raise Problem(f"{LABELS[p]} returned an incomplete answer.")
            # Only deliver the final text, never vendor reasoning or tool payloads.
            return choice["message"]["content"]
        if p == "anthropic":
            if data.get("stop_reason") == "max_tokens":
                raise BadOutput("Claude reached its output limit.")
            return "".join(x["text"] for x in data["content"] if x["type"] == "text")
        if p == "openai":
            if data.get("status") != "completed":
                raise Problem("OpenAI returned an incomplete answer.")
            return "".join(
                x["text"]
                for y in data["output"]
                if y["type"] == "message"
                for x in y["content"]
                if x["type"] == "output_text"
            )
        c = data["candidates"][0]
        if c.get("finishReason") != "STOP":
            raise Problem("Gemini returned an incomplete answer.")
        return "".join(
            x.get("text", "") for x in c["content"]["parts"] if not x.get("thought")
        )

    async def local(self, m, task, short, structured):
        # The read timeout measures a gap between chunks, including model loading.
        # Large local builds may take several minutes even on a healthy device.
        timeout = httpx.Timeout(420, connect=8, write=30, pool=10)
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            r = await client.post(self.url + "/api/show", json={"model": m.model})
            r.raise_for_status()
            info = r.json()
            if info.get("remote_model") or info.get("remote_host"):
                raise Problem("Only local Ollama models are enabled.")
            if m.provider in LOCAL_CLIENTS:
                name = LOCAL_CLIENTS[m.provider]
                with tempfile.TemporaryDirectory(
                    dir=self.work, ignore_cleanup_errors=True
                ) as folder:
                    args, data, env = local_command(
                        self.binaries[name],
                        m,
                        task,
                        self.url,
                        folder,
                        short,
                        structured,
                    )
                    code, out, _ = await process(args, folder, data, 310, env=env)
                if code:
                    if "output token maximum" in out:
                        raise Problem(
                            "The local response exceeded its output limit. Request a smaller change."
                        )
                    raise Problem(
                        f"{LABELS[m.provider]} could not use this model. Try Ollama directly."
                    )
                return cli_output(name, out)
            # Some models, including distilled R1, still spend prediction tokens
            # on reasoning when think=False. Keep a single bounded invocation.
            short_limit = 1536 if "thinking" in info.get("capabilities", []) else 192
            body = {
                "model": m.model,
                "stream": True,
                "think": False,
                "messages": [{"role": "user", "content": task}],
                "options": {
                    "temperature": 0.25,
                    "num_predict": short_limit if short else CAP.get(),
                    "num_ctx": 4096 if short else 8192,
                },
            }
            if structured:
                body["format"] = structured if isinstance(structured, dict) else "json"
            parts = []
            size = 0
            async with client.stream("POST", self.url + "/api/chat", json=body) as r:
                r.raise_for_status()
                async for line in r.aiter_lines():
                    if not line.strip():
                        continue
                    data = json.loads(line)
                    if data.get("error"):
                        raise Problem(
                            "Ollama stopped generating. Check local memory and retry."
                        )
                    # Only final-answer text belongs in the project or activity log.
                    piece = data.get("message", {}).get("content", "")
                    if not isinstance(piece, str):
                        raise Problem("Invalid local model response.")
                    size += len(piece)
                    if size > 450000:
                        raise Problem("Oversized model response.")
                    if piece:
                        parts.append(piece)
                    if data.get("done") is True:
                        measure(data)
                        answer = "".join(parts)
                        reason = data.get("done_reason")
                        if reason in ("stop", None) or (
                            reason == "length" and short and answer.strip()
                        ):
                            return answer
                        if reason == "length":
                            raise BadOutput(
                                "The local model reached its output limit before finishing."
                            )
                        break
            raise Problem("The local model returned an incomplete answer.")

    async def call(self, m, task, *, workspace=None, short=False, structured=False):
        p = m.provider
        async with self.gates[p]:
            self.check(m)
            digest = self.digests.get(m.model)
            try:
                async with asyncio.timeout(1200 if p == "ollama" else 355):
                    if p in AUTH:
                        args, stdin = cli_args(
                            self.binaries[p], m, task, workspace is not None
                        )
                        with tempfile.TemporaryDirectory(dir=self.work) as cwd:
                            code, out, err = await process(
                                args, workspace or cwd, stdin, 330
                            )
                        if code:
                            if re.search(
                                r"rate.limit|quota exceeded|usage limit|too many requests|insufficient credits|out of credits|credit balance is too low",
                                err + " " + out,
                                re.IGNORECASE,
                            ):
                                self.limited(p)
                            if re.search(
                                r"not logged|authentication required|not authenticated|please log in|sign in to|no authentication information",
                                err + " " + out,
                                re.IGNORECASE,
                            ):
                                self.states[p] = "Sign in"
                                self.verified[p].clear()
                                raise Problem(
                                    f"{LABELS[p]} needs authorization. Open Connections and select Sign in."
                                )
                            if re.search(
                                r"could not connect|connection refused|failed to connect|connection failed",
                                err,
                                re.IGNORECASE,
                            ):
                                raise ConnectionFailed(
                                    f"{LABELS[p]} could not connect."
                                )
                            if self.states.get(p) == "Verified":
                                self.states.pop(p, None)
                            raise Problem(
                                f"{LABELS[p]} could not run. Check its sign-in, model and permissions in Connections."
                            )
                        result = cli_output(p, out)
                    elif p in LOCAL:
                        if workspace is not None:
                            raise Problem("Local connections run without file tools.")
                        result = await self.local(m, task, short, structured)
                    else:
                        result = await self.online(m, task)
                if (
                    not isinstance(result, str)
                    or not result.strip()
                    or len(result) > 450000
                ):
                    raise _InvalidModel("Empty or oversized model response.")
                if p == "ollama":
                    self._health(m.model, digest, True)
                else:
                    self.verified[p].add(m.model)
                self.states[p] = "Verified"
                return result.strip()
            except Problem:
                raise
            except (httpx.ConnectError, httpx.ConnectTimeout):
                raise ConnectionFailed(f"{LABELS[p]} could not connect.") from None
            except httpx.HTTPStatusError as exc:
                if p == "ollama" and exc.response.status_code in (400, 422):
                    raise _InvalidModel("Ollama rejected this model request.") from None
                if p == "ollama":
                    raise ConnectionFailed(
                        f"Ollama stopped the local request (HTTP {exc.response.status_code}). Check model availability and free memory."
                    ) from None
                raise Problem(
                    f"{LABELS[p]} could not finish the request. Check availability and sign-in."
                ) from None
            except (TimeoutError, httpx.TimeoutException):
                raise Problem(f"{LABELS[p]} timed out. Try a shorter task.") from None
            except Exception:  # noqa: BLE001 - avoid disclosing third-party error data
                if p in LOCAL:
                    raise Problem(
                        f"{LABELS[p]} could not finish. Check the local model and Ollama in Connections."
                    ) from None
                raise Problem(
                    f"{LABELS[p]} could not finish the request. Check availability and sign-in."
                ) from None
