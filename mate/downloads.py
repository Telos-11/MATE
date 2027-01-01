"""One local Ollama download at a time. Only explicit requests survive a restart."""

from __future__ import annotations

import asyncio
import json

from httpx import AsyncClient, HTTPError, ReadError, TransportError

from .domain import Problem

MODELS = (
    "qwen2.5-coder:7b",
    "gemma3:4b",
    "qwen3:4b",
    "deepseek-r1:1.5b",
    "llama3.2:3b",
    "glm4:9b",
    "phi4-mini:3.8b",
    "qwen3.5:9b",
    "deepseek-r1:8b",
    "granite-code:8b",
    "gemma4:e2b",
    "ministral-3:8b",
    "qwen3:8b",
    "qwen3-vl:4b",
    "codegemma:7b",
)
QUEUE_KEY = "downloads/queue"
# Long pulls must tolerate sleep and Wi-Fi outages. Give transient failures
# four hours to recover, while disk and permission errors still fail promptly.
BACKOFF = (2, 4, 8, 16, 32, 60, 120) + (300,) * 48
INTERRUPTED = "Download interrupted. Check your connection and retry."


def _row(name, state="available"):
    return {"name": name, "state": state, "completed": 0, "total": 0, "message": ""}


def _progress(row, layers, event):
    # Pull reports bytes per digest, including layers already present on disk.
    digest = event.get("digest")
    if not isinstance(digest, str) or not digest:
        return
    done, total = layers.get(digest, (0, 0))
    size = event.get("total", total)
    current = event.get("completed", done)
    if type(size) is int and type(current) is int and 0 <= current <= size:
        layers[digest] = (current, size)
        row["completed"] += current - done
        row["total"] += size - total


def _error(detail):
    # Ollama errors can contain signed URLs, paths or credentials.
    detail = str(detail).lower()
    if "no space left" in detail or "not enough space" in detail:
        raise Problem("Free space on the model drive, then retry.")
    if "does not exist" in detail or "not found" in detail:
        raise Problem("This model is unavailable in the Ollama registry.")
    if "permission denied" in detail or "access is denied" in detail:
        raise Problem("Ollama cannot write to its model folder.")
    raise ReadError(INTERRUPTED)


class Downloads:
    def __init__(self, providers):
        self.providers = providers
        self.store = providers.store
        try:
            saved = json.loads(self.store.setting(QUEUE_KEY) or "[]")
        except (ValueError, TypeError):
            saved = []
        self.pending = []
        if isinstance(saved, list):
            for name in saved:
                if name in MODELS and name not in self.pending:
                    self.pending.append(name)
        self.rows = {name: _row(name, "queued") for name in self.pending}
        self.worker = self.active = None
        self.on_install = None

    def _save(self, queue):
        # Progress is transient. Ollama owns partial files and resumes them on pull.
        self.store.save(QUEUE_KEY, json.dumps(queue).encode() if queue else None)
        self.pending = queue

    def _view(self, name):
        if name not in MODELS:
            raise Problem("Choose a model from the download list.")
        if name not in self.pending and name in self.providers.models["ollama"]:
            return _row(name, "installed")
        return self.rows.get(name, _row(name)).copy()

    def snapshot(self):
        return {"models": [self._view(name) for name in MODELS]}

    def start(self):
        if self.pending and (self.worker is None or self.worker.done()):
            self.worker = asyncio.create_task(self._run())

    def enqueue(self, name):
        row = self._view(name)
        if row["state"] in ("installed", "queued", "downloading"):
            return row
        self._save([*self.pending, name])
        self.rows[name] = _row(name, "queued")
        self.start()
        return self._view(name)

    async def cancel(self, name):
        if name in self.pending:
            self._save([item for item in self.pending if item != name])
            self.rows.pop(name)
            if self.active and self.active.get_name() == name:
                self.active.cancel()
                await asyncio.gather(self.active, return_exceptions=True)
        return self._view(name)

    async def shutdown(self):
        if self.worker:
            downloading = self.active is not None
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)
            if downloading:
                # Give Ollama time to checkpoint the dropped stream before launcher shutdown.
                await asyncio.sleep(1)

    async def _run(self):
        while self.pending:
            name = self.pending[0]
            row = self.rows[name]
            self.active = asyncio.create_task(self._download(row), name=name)
            try:
                await self.active
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise  # Service shutdown preserves the request, including the head.
                continue
            except Problem as exc:
                row.update(state="failed", message=str(exc))
            except (HTTPError, OSError, RecursionError, RuntimeError):
                row.update(state="failed", message=INTERRUPTED)
            finally:
                self.active = None
            if self.rows.get(name) is row:  # Cancel and requeue may replace this row.
                self._save(self.pending[1:])
                if row["state"] != "failed":
                    del self.rows[name]
                    if self.on_install:
                        self.on_install()

    async def _download(self, row):
        name = row["name"]
        for delay in (*BACKOFF, None):
            row.update(state="downloading", message="Checking installed models.")
            try:
                await self.providers.discover("ollama")
                if name in self.providers.models["ollama"]:
                    return
                await self._pull(row)
                await self.providers.discover("ollama")
                if name in self.providers.models["ollama"]:
                    return
            except (TransportError, ValueError, TypeError):
                pass
            if delay is None:
                raise Problem(INTERRUPTED)
            row.update(message=f"Connection interrupted. Retrying in {delay} seconds.")
            await asyncio.sleep(delay)

    async def _pull(self, row):
        row.update(completed=0, total=0, message="Downloading model files.")
        layers = {}
        async with (
            AsyncClient(trust_env=False, timeout=180) as client,
            client.stream(
                "POST",
                self.providers.url + "/api/pull",
                json={"model": row["name"], "stream": True},
            ) as response,
        ):
            if not response.is_success:
                if response.status_code in (408, 429) or response.status_code >= 500:
                    raise ReadError(INTERRUPTED)
                raise Problem(
                    "Ollama rejected this download. Check the installed version."
                )
            async for line in response.aiter_lines():
                if not line.strip():
                    continue
                event = json.loads(line)
                if not isinstance(event, dict):
                    raise TypeError
                if "error" in event:
                    _error(event["error"])
                if event.get("status") == "success":
                    return
                if event.get("status") == "verifying sha256 digest":
                    row.update(message="Verifying the download.")
                _progress(row, layers, event)
        raise ReadError(INTERRUPTED)
