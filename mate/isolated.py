"""Disposable Docker worker. Only framed stdin/stdout passes across the boundary."""

import asyncio
import base64
import contextlib
import json
import os
import re
import shutil
import subprocess
from uuid import uuid4

IMAGE = "python@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc"
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# Fixed supervisor inside the guest. No host ports, mounts, profiles or generated commands.
DRIVER = r"""
import base64,http.client,json,os,pathlib,signal,socket,subprocess,sys,time
os.chdir('/work')
files=json.loads(sys.stdin.readline())
for name in ('index.html','app.js','server.py','schema.sql'):
    pathlib.Path(name).write_bytes(files[name].encode())
def start():
    p=subprocess.Popen([sys.executable,'-I','-B','server.py'],stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
    for _ in range(60):
        if p.poll() is not None:break
        try:
            with socket.create_connection(('127.0.0.1',8765),timeout=.2):return p
        except OSError:time.sleep(.05)
    raise RuntimeError()
p=start()
print('READY',flush=True)
for line in sys.stdin:
    method,path,body,*test=json.loads(line)
    if method=='RESTART':
        os.killpg(p.pid,signal.SIGKILL)
        p.wait(timeout=2)
        p=start()
        print('READY',flush=True)
        continue
    conn=http.client.HTTPConnection('127.0.0.1',8765,timeout=3)
    headers={'Content-Type':'application/json'}
    if test:
        headers.update({
            'foreign_host':{'Host':'example.invalid:8765'},
            'foreign_origin':{'Origin':'https://example.invalid'},
            'same_origin':{'Origin':'http://127.0.0.1:8765'}
        }[test[0]])
    conn.request(method,path,base64.b64decode(body),headers)
    res=conn.getresponse()
    data=res.read(262145)
    if len(data)>262144:raise ValueError()
    print(json.dumps([res.status,res.getheader('Content-Type','').split(';')[0].strip().lower(),
        base64.b64encode(data).decode()]),flush=True)
    conn.close()
"""


class Unavailable(Exception):
    pass


class InvalidBackend(Exception):
    pass


class Runner:
    driver = DRIVER

    def __init__(self, files=None):
        self.files = (
            {n: files[n] for n in ("index.html", "app.js", "server.py", "schema.sql")}
            if files is not None
            else None
        )
        self.name = "mate-qa-" + uuid4().hex
        self.lock = asyncio.Lock()
        self.count = 0
        self.proc = None
        self.cli = None

    async def _spawn(self, *args, pipe=False):
        return await asyncio.create_subprocess_exec(
            *self.cli,
            *args,
            creationflags=HIDDEN,
            stdin=asyncio.subprocess.PIPE if pipe else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE if pipe else asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            limit=400000,
        )

    async def preflight(self):
        exe = shutil.which("docker")
        if not exe:
            raise Unavailable()
        self.cli = [
            exe,
            "--host",
            "npipe:////./pipe/dockerDesktopLinuxEngine"
            if os.name == "nt"
            else "unix:///var/run/docker.sock",
        ]
        try:
            async with asyncio.timeout(6):
                probe = await self._spawn("image", "inspect", IMAGE)
                try:
                    if await probe.wait():
                        raise Unavailable()
                finally:
                    if probe.returncode is None:
                        probe.kill()
        except (OSError, TimeoutError):
            raise Unavailable() from None

    async def __aenter__(self):
        if not self.files:
            raise InvalidBackend()
        await self.preflight()
        try:
            self.proc = await self._spawn(
                "run",
                "--name",
                self.name,
                "-i",
                "--rm",
                "--pull=never",
                "--network",
                "none",
                "--read-only",
                "--tmpfs",
                "/work:rw,noexec,nosuid,nodev,size=24m,mode=1777",
                "--user",
                "65534:65534",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges",
                "--memory=160m",
                "--memory-swap=160m",
                "--cpus=1",
                "--pids-limit=24",
                "--log-driver=none",
                "--ulimit",
                "nofile=128:128",
                "--ulimit",
                "core=0",
                "--entrypoint",
                "/usr/bin/timeout",
                IMAGE,
                "90",
                "/usr/bin/env",
                "-i",
                "PATH=/usr/local/bin:/usr/bin:/bin",
                "TMPDIR=/work",
                "/usr/local/bin/python",
                "-I",
                "-B",
                "-u",
                "-c",
                self.driver,
                pipe=True,
            )
            await self._exchange(self.files, True)
            return self
        except BaseException:
            await self.close()
            raise

    async def _exchange(self, value, ready=False):
        async with self.lock, asyncio.timeout(24 if ready else 6):
            self.proc.stdin.write(
                json.dumps(value, ensure_ascii=False).encode() + b"\n"
            )
            await self.proc.stdin.drain()
            result = await self.proc.stdout.readline()
            if ready:
                if result != b"READY\n":
                    raise InvalidBackend()
                return
            if not result:
                raise InvalidBackend()
            code, mime, b64 = json.loads(result)
            if type(code) != int or not 200 <= code <= 599 or not isinstance(mime, str):
                raise InvalidBackend()
            data = base64.b64decode(b64, validate=True)
            if len(data) > 262144:
                raise InvalidBackend()
            return code, mime, data

    async def request(self, method, path, body=b"", *, context="default"):
        self.count += 1
        if (
            self.count > 128
            or context
            not in ("default", "foreign_host", "foreign_origin", "same_origin")
            or method not in {"GET", "POST", "PATCH", "PUT", "DELETE"}
            or not re.fullmatch(r"/(?!/)[a-zA-Z0-9_./?=+&%~-]{0,1024}", path)
            or len(body) > 65536
        ):
            raise InvalidBackend()
        return await self._exchange(
            [
                method,
                path,
                base64.b64encode(body).decode(),
                *([context] if context != "default" else []),
            ]
        )

    async def restart(self):
        await self._exchange(["RESTART", "", ""], True)

    async def close(self):
        if self.proc is None:
            return
        self.proc.stdin.close()
        with contextlib.suppress(OSError, TimeoutError):
            async with asyncio.timeout(8):
                cleanup = await self._spawn("rm", "-f", self.name)
                await cleanup.wait()
        if self.proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.proc.kill()
            await self.proc.wait()

    async def __aexit__(self, *args):
        await self.close()
