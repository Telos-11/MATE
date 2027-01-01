from __future__ import annotations

import asyncio
import contextlib
import os
import secrets
import subprocess
import time
from collections import deque
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import Field, ValidationError
from starlette.staticfiles import StaticFiles

from . import (
    artifact,
    browsercheck,
    isolated,
    manager,
    preview,
    skills,
    verification,
    workflow,
)
from .domain import BadOutput, Member, Problem, RequestPlan, Strict, TeamSettings
from .downloads import Downloads
from .engine import Engine
from .providers import AUTH, Providers, environment
from .signin import SignIns
from .store import Store

INTERACTIVE_LOGINS = frozenset({"claude", "copilot"})


class ContinueRun(Strict):
    extra: int = Field(default=0, ge=0, le=17, strict=True)
    retry_online: int | None = Field(default=None, ge=1, strict=True)
    repair_files: list[str] | None = Field(default=None, max_length=48)


TEAM_KEY = "team/v1"

WEB = Path(__file__).resolve().parent.parent / "web"
POLICY = "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; connect-src 'self'; img-src 'self' data:; frame-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'; object-src 'none'"


class Unlock(Strict):
    code: str = Field(max_length=128)


class Key(Strict):
    value: str = Field(max_length=4096)


class Access:
    def __init__(self):
        self.sessions = {}
        self.codes = {}
        self.errors = deque()
        self.actions = {}
        self.cookie = "mate_" + secrets.token_hex(6)
        self.launch = secrets.token_urlsafe(32)

    def issue(self):
        now = time.time()
        self.codes = {k: v for k, v in self.codes.items() if v > now}
        code = secrets.token_hex(6)
        self.codes[code] = now + 300
        return code

    def exchange(self, code):
        now = time.time()
        while self.errors and now - self.errors[0] > 60:
            self.errors.popleft()
        if len(self.errors) >= 10:
            raise Problem("Wait a minute before entering another code.")
        if self.codes.pop(code.lower().replace("-", ""), 0) <= now:
            self.errors.append(now)
            raise Problem(
                "Code expired or incorrect. Open the desktop launcher for a new one."
            )
        token = secrets.token_urlsafe(32)
        self.sessions = {k: v for k, v in self.sessions.items() if v > now}
        self.sessions[token] = now + 60 * 60 * 24 * 7
        return token

    def throttle(self, key, seconds):
        if time.monotonic() < self.actions.get(key, 0):
            raise Problem("Wait a moment before trying again.")
        self.actions[key] = time.monotonic() + seconds


def make_app(home, tools, url, port, access):
    work = home / "jobs"
    work.mkdir(exist_ok=True)
    db = Store(home / "mate.sqlite3")
    providers = Providers(db, tools, url, work)
    engine = Engine(db, providers)
    signins = SignIns(providers)
    downloads = Downloads(providers)
    origin = f"http://127.0.0.1:{port}"
    host = f"127.0.0.1:{port}"
    discovery = set()
    probes = {}
    probe_lock = asyncio.Lock()
    test_lock = asyncio.Lock()

    def schedule_probes():
        # Only local weights are sampled. A hosted call always needs separate approval.
        if not app.state.managed_ollama:
            return
        for name in providers.models["ollama"]:
            if name not in probes and providers.needs_probe(name):
                probes[name] = asyncio.create_task(probe(name))

    async def probe(name):
        try:
            async with probe_lock:
                while engine.tasks:
                    await asyncio.sleep(2)
                if providers.needs_probe(name):
                    await providers.probe_local(name)
        finally:
            probes.pop(name, None)

    downloads.on_install = schedule_probes

    async def refresh():
        async def local_models():
            for _ in range(22 if app.state.wait_for_ollama else 1):
                await providers.discover("ollama")
                if providers.models["ollama"] or not app.state.wait_for_ollama:
                    break
                await asyncio.sleep(0.6)
            app.state.wait_for_ollama = False
            schedule_probes()

        await asyncio.gather(local_models(), *(providers.discover(k) for k in AUTH))

    def schedule():
        if not discovery:
            t = asyncio.create_task(refresh())
            discovery.add(t)
            t.add_done_callback(discovery.discard)

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        schedule()
        downloads.start()
        monitor = asyncio.create_task(engine.monitor())
        yield
        monitor.cancel()
        await asyncio.gather(monitor, return_exceptions=True)
        for t in list(discovery):
            t.cancel()
        await asyncio.gather(*discovery, return_exceptions=True)
        await downloads.shutdown()
        tasks = list(probes.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await signins.shutdown()
        await engine.shutdown()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.wait_for_ollama = False
    app.state.managed_ollama = False
    app.state.signins = signins
    app.state.downloads = downloads
    app.state.engine = engine
    app.state.access = access

    @app.exception_handler(Problem)
    async def problem(_req, exc):
        return JSONResponse({"error": str(exc)}, status_code=409)

    @app.exception_handler(RequestValidationError)
    async def invalid(_req, exc):
        msg = exc.errors()[0].get("msg", "Check the inputs.")
        return JSONResponse(
            {
                "error": msg
                if msg.startswith("Value error,")
                else "Check the request, model and call limit."
            },
            status_code=422,
        )

    @app.middleware("http")
    async def boundary(req: Request, next_call):
        path = req.url.path
        headers = req.headers
        if headers.get("host") != host or headers.get("origin", origin) != origin:
            return Response(status_code=403)
        if req.method not in ("GET", "HEAD"):
            if path != "/launch" and (
                headers.get("origin") != origin or headers.get("x-mate") != "1"
            ):
                return Response(status_code=403)
            if (
                headers.get("transfer-encoding")
                or not headers.get("content-length", "0").isdigit()
                or int(headers.get("content-length", "0")) > 100000
            ):
                return Response(status_code=413)
        if (
            path.startswith("/api/")
            and path != "/api/unlock"
            and (
                access.sessions.get(req.cookies.get(access.cookie, ""), 0)
                <= time.time()
            )
        ):
            return JSONResponse(
                {"error": "Open MATE on this computer to sign in."}, status_code=401
            )
        response = await next_call(req)
        response.headers.update(
            {
                "Content-Security-Policy": POLICY,
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
                "Cross-Origin-Resource-Policy": "same-origin",
                "X-Frame-Options": "DENY",
            }
        )
        if path.endswith("/preview") and path.startswith("/api/runs/"):
            response.headers["Content-Security-Policy"] = preview.CSP
            response.headers["X-Frame-Options"] = "SAMEORIGIN"
        return response

    @app.get("/")
    async def index():
        return FileResponse(WEB / "index.html")

    @app.get("/health")
    async def health():
        return {"app": "MATE Core", "version": "1.9.0"}

    @app.post("/launch")
    async def launch(req: Request):
        if not secrets.compare_digest(
            req.headers.get("x-mate-launch", "").encode(), access.launch.encode()
        ):
            return Response(status_code=403)
        return {"code": access.issue()}

    @app.post("/api/unlock")
    async def unlock(body: Unlock, response: Response):
        token = access.exchange(body.code)
        response.set_cookie(
            access.cookie,
            token,
            httponly=True,
            samesite="strict",
            max_age=604800,
            path="/",
        )
        return {"ok": True}

    @app.post("/api/lock")
    async def lock(req: Request):
        access.sessions.pop(req.cookies.get(access.cookie), None)
        return {"ok": True}

    @app.get("/api/skills")
    async def skill_list():
        return await asyncio.to_thread(skills.catalog)

    @app.get("/api/skills/download/{group}")
    async def skill_download(group: str):
        data = await asyncio.to_thread(skills.archive, group)
        return Response(
            data,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="MATE-Skills-{group}.zip"'
            },
        )

    @app.get("/api/team")
    def read_team():
        raw = db.setting(TEAM_KEY)
        try:
            team = TeamSettings.model_validate_json(raw) if raw is not None else None
        except ValidationError:
            # Ignore malformed or incompatible preferences until explicitly replaced.
            team = None
        return {"team": team}

    @app.put("/api/team")
    def save_team(team: TeamSettings):
        db.save(TEAM_KEY, team.model_dump_json().encode())
        return {"team": team}

    @app.get("/api/providers")
    async def catalog():
        items = providers.catalog()
        local = next((p for p in items if p["id"] == "ollama"), None)
        if local:
            recent = await asyncio.to_thread(db.local_history)
            verified = set(local.get("verified_models", [])) & set(
                local.get("models", [])
            )
            local["recommendations"] = manager.recommend(verified, recent)
            local["code_models"] = sorted(
                verified, key=lambda m: (manager.rank(m, "code", recent), m)
            )[:4]
            local["limits"] = {
                m: r["code"]["limits"]
                for m, r in recent.items()
                if r.get("code", {}).get("limits")
            }
        return {
            "providers": items,
            "refreshing": bool(discovery or probes),
            "downloading": bool(downloads.pending),
        }

    @app.get("/api/downloads")
    async def download_list():
        info = downloads.snapshot()
        for row in info["models"]:
            name = row["name"]
            if name in probes:
                row["health"] = "checking"
            elif name in providers.verified["ollama"]:
                row["health"] = "verified"
            elif name in providers.unavailable["ollama"]:
                row["health"] = "failed"
        return info

    @app.post("/api/downloads/{name}")
    async def enqueue_download(name: str):
        return downloads.enqueue(name)

    @app.post("/api/downloads/{name}/cancel")
    async def cancel_download(name: str):
        return await downloads.cancel(name)

    @app.post("/api/providers/refresh")
    async def reload_provider():
        access.throttle("refresh", 2)
        schedule()
        return {"refreshing": True}

    @app.put("/api/providers/{provider}/key")
    async def key(provider: str, body: Key):
        providers.set_key(provider, body.value)
        return {"ok": True}

    def login_state(provider: str):
        if provider not in INTERACTIVE_LOGINS:
            raise Problem("This connection uses a different sign-in method.")
        return signins.snapshot(provider)

    @app.get("/api/providers/{provider}/login")
    async def login_status(provider: str, req: Request):
        if req.headers.get("x-mate") != "1":
            return Response(status_code=403)
        return login_state(provider)

    @app.post("/api/providers/{provider}/login/cancel")
    async def cancel_login(provider: str):
        login_state(provider)
        await signins.cancel(provider)
        return login_state(provider)

    @app.post("/api/providers/{provider}/login")
    async def login(provider: str):
        if provider in INTERACTIVE_LOGINS:
            state = login_state(provider)
            if state["state"] in {"starting", "waiting", "verifying"}:
                return state
            access.throttle("login/" + provider, 2)
            return await signins.start(provider)
        if (
            provider not in AUTH
            or not providers.binaries.get(provider)
            or os.name != "nt"
        ):
            raise Problem("Install this command-line tool first.")
        access.throttle("login", 6)
        await asyncio.to_thread(
            subprocess.Popen,
            [providers.binaries[provider], *AUTH[provider]],
            cwd=home,
            env=environment(),
            creationflags=subprocess.CREATE_NEW_CONSOLE,
        )
        return {"ok": True}

    @app.post("/api/test")
    async def test(member: Member):
        if member.provider in INTERACTIVE_LOGINS:
            if login_state(member.provider)["state"] in {
                "starting",
                "waiting",
                "verifying",
            }:
                raise Problem(
                    "Finish the open sign-in first. MATE checks the connection automatically."
                )
            if (
                member.provider == "claude"
                and providers.states.get("claude") == "Sign in"
            ):
                await providers.discover("claude")
        access.throttle("test" + member.provider, 6)
        if member.provider == "ollama":
            providers.check(member)
            if not await providers.probe_local(member.model):
                raise Problem(
                    "The local model did not answer. Check Ollama and retest in Connections."
                )
        else:
            await providers.call(
                member,
                "Do not use tools. Reply only OK to confirm connection.",
                short=True,
            )
        return {"ok": True}

    @app.get("/api/library")
    async def library():
        with db.tx(False) as c:
            return [
                dict(r)
                for r in c.execute("""SELECT id,created,substr(json_extract(request,'$.prompt'),1,96) title
                FROM runs WHERE state='done' AND files!='{}' ORDER BY created DESC""")
            ]

    @app.get("/api/chats")
    async def chats():
        return db.history()

    def saved_report(rid):
        report = db.build_report(rid)
        report["verification"] = verification.original(
            report["mode"],
            report["runtime"],
            report["source_checks"],
            report["matches_review"],
        )
        return report

    def saved_conversation(chat):
        rows = db.conversation(chat)
        for row in rows:
            if not row["files"] and not row.get("saved_steps"):
                continue
            review = row.get("review") or {}
            if review.get("file_digests") and row["files"]:
                # Only the exporter compares recorded fingerprints with the saved bytes.
                row["verification"] = saved_report(row["id"])["verification"]
            else:
                row["verification"] = verification.original(
                    row["request"]["mode"], review.get("browser"), review.get("checks")
                )
        return rows

    @app.get("/api/chats/{chat}")
    async def conversation(chat: UUID):
        return await asyncio.to_thread(saved_conversation, str(chat))

    @app.delete("/api/chats/{chat}")
    async def delete(chat: UUID):
        db.delete(str(chat))
        return {"ok": True}

    @app.post("/api/runs")
    async def submit(body: RequestPlan):
        return {"chat": engine.submit(body)}

    @app.post("/api/runs/{rid}/stop")
    async def stop(rid: UUID):
        engine.stop(str(rid))
        return {"ok": True}

    @app.post("/api/runs/{rid}/resume")
    async def resume(rid: UUID, body: ContinueRun):
        engine.resume(
            str(rid),
            body.extra,
            retry_online=body.retry_online,
            repair_files=body.repair_files,
        )
        return {"ok": True}

    @app.get("/api/runs/{rid}/files")
    async def files(rid: UUID):
        mode, files = db.artifact(str(rid))
        return {"mode": mode, "files": files}

    @app.get("/api/runs/{rid}/report")
    async def report(rid: UUID):
        return JSONResponse(
            await asyncio.to_thread(saved_report, str(rid)),
            headers={
                "Content-Disposition": 'attachment; filename="MATE-build-report.json"'
            },
        )

    @app.post("/api/runs/{rid}/browser-test")
    async def retest(rid: UUID):
        mode, source = db.artifact(str(rid))
        if mode not in ("build", "app", "custom"):
            raise Problem(
                "Browser tests are available for websites and full-stack apps."
            )
        if test_lock.locked() or engine.tasks:
            raise Problem("Wait for the current request or browser test to finish.")
        access.throttle("browser-test", 3)
        async with test_lock:
            # Recheck a snapshot without changing the saved draft or its original score.
            if mode == "custom":
                test = db.test_plan(str(rid))
                try:
                    probe = workflow.Probe.model_validate(test) if test else None
                except ValidationError:
                    probe = None
                issues = await asyncio.to_thread(
                    artifact.custom_retest_issues, source, probe
                )
                observed = await browsercheck.check_browser(
                    source, mode, isolated_test=True, probe=probe
                )
                checks = rejected = unavailable = None
                if not probe:
                    unavailable = "No supported backend test plan was recorded."
                elif (
                    observed.get("isolated") is True
                    and observed.get("status") == "passed"
                ):
                    try:
                        checks = await workflow.backend_check(
                            source,
                            probe,
                            strict_types=True,
                            extended=True,
                            same_origin=True,
                        )
                    except BadOutput as exc:
                        rejected = str(exc)
                    except isolated.Unavailable:
                        unavailable = "The additional server tests were unavailable. Start Docker and check again."
                return verification.retest(
                    mode,
                    observed,
                    issues=issues,
                    backend_checks=checks,
                    rejected=rejected,
                    unavailable=unavailable,
                )
            # A fresh browser observation alone cannot certify the saved source.
            checks = None
            issues = []
            try:
                checks = await asyncio.to_thread(artifact.check, source, mode, tools)
            except BadOutput as exc:
                issues.append(str(exc))
            except (OSError, subprocess.TimeoutExpired):
                # An unavailable syntax checker is not a confirmed source failure.
                pass
            return verification.retest(
                mode,
                await browsercheck.check_browser(source, mode),
                issues=issues,
                source_checks=checks,
            )

    @app.get("/api/runs/{rid}/preview")
    async def preview_app(rid: UUID, req: Request):
        mode, source = db.artifact(str(rid))
        if req.headers.get("sec-fetch-dest") != "iframe" or mode not in (
            "build",
            "app",
        ):
            return Response(status_code=403)
        return Response(preview.render(mode, source), media_type="text/html")

    @app.post("/api/quit")
    async def quit_server():
        if engine.tasks or test_lock.locked():
            raise Problem("Stop active requests before closing MATE.")
        app.state.stop()
        return {"ok": True}

    @app.get("/api/runs/{rid}/download")
    def download(rid: UUID):
        data = artifact.bundle(*db.artifact(str(rid)))
        return Response(
            data,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="MATE-{str(rid)[:8]}.zip"'
            },
        )

    app.mount("/assets", StaticFiles(directory=WEB))
    return app
