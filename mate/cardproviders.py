"""Bounded, one-shot adapters for code cards. Never persist a CLI event stream."""

import json
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from . import manager, providers
from .domain import Member, Problem


@dataclass
class Response:
    text: str = ""
    incoming: int | None = None
    outgoing: int | None = None
    cached: int | None = None
    error: str = ""


def parse_turn(output):
    # A failed/malformed stream still costs a request. Never infer missing counts.
    final = ""
    turns = []
    bad = False
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            bad = True
            continue
        if not isinstance(event, dict):
            bad = True
            continue
        if event.get("type") == "item.completed":
            item = event.get("item") or {}
            if isinstance(item, dict) and item.get("type") == "agent_message":
                final = item.get("text", "")
        elif event.get("type") == "turn.completed":
            turns.append(event.get("usage"))
        elif event.get("type") == "turn.failed":
            bad = True

    def total(key):
        vals = [t.get(key) if isinstance(t, dict) else None for t in turns]
        if vals and all(type(v) is int and v >= 0 for v in vals):
            return sum(vals)
        return None

    ok = not bad and turns and isinstance(final, str) and final.strip()
    return Response(
        final if ok else "",
        total("input_tokens"),
        total("output_tokens"),
        total("cached_input_tokens"),
        "" if ok else "Incomplete Codex response",
    )


class Hold(Problem):
    """Preflight refused an attempt. No model work was submitted."""


class Live:
    def __init__(self, work: Path, url: str, lead: str, threshold=98):
        parts = urlsplit(url)
        if (
            parts.hostname != "127.0.0.1"
            or parts.scheme != "http"
            or not parts.port
            or parts.netloc != "127.0.0.1:" + str(parts.port)
            or parts.path
            or parts.query
            or parts.fragment
        ):
            raise ValueError("Use a loopback Ollama endpoint")
        self.hub = providers.Providers(None, work.parent.parent / "Tools", url, work)
        self.work = work
        self.lead = Member(provider="codex", model=lead, effort="low")
        self.threshold = threshold
        self.digests = {}

    async def prepare(self, model):
        if model == self.lead.model:
            windows = await self.hub.refresh_usage()
            if not windows:
                raise Hold("Codex usage data unavailable")
            used = max(w["used"] for w in windows)
            if used >= self.threshold:
                raise Hold(f"Codex usage at {used}% or higher than the reserve")
            return f"{model} / low", used
        async with httpx.AsyncClient(trust_env=False, timeout=8) as client:
            tags = (
                (await client.get(self.hub.url + "/api/tags"))
                .raise_for_status()
                .json()["models"]
            )
        digest = next((t.get("digest") for t in tags if t.get("name") == model), None)
        if not digest:
            raise Hold("Selected local model unavailable")
        if self.digests.setdefault(model, digest) != digest:
            raise Hold("Local model changed")
        return digest, None

    async def __call__(self, model, prompt, schema, cap):
        if model == self.lead.model:
            args, data = providers.cli_args(
                self.hub.binaries["codex"], self.lead, prompt
            )
            args.insert(-1, "--json")
            with tempfile.TemporaryDirectory(
                dir=self.work, ignore_cleanup_errors=True
            ) as tmp:
                code, out, _ = await providers.process(args, tmp, data, seconds=135)
            reply = parse_turn(out)
            if code:
                reply.error = "Codex did not finish"
            return reply
        member = Member(provider="ollama", model=model)
        with manager.allowance("card") as counts:
            token = manager.CAP.set(cap)
            try:
                text = await self.hub.local(member, prompt, False, schema)
                error = ""
            except Problem as exc:
                text = ""
                error = str(exc)[:180]
            finally:
                manager.CAP.reset(token)
        return Response(
            text,
            counts.get("prompt_tokens"),
            counts.get("generated_tokens"),
            error=error,
        )
