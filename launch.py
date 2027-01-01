"""One local Windows instance. A second launch opens an authenticated browser."""

import os
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

import httpx
import uvicorn

from mate.providers import HIDDEN, executable, stop_tree
from mate.server import Access, make_app

BASE = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent.parent
)
HOME = Path(os.getenv("MATE_CORE_HOME", str(BASE / "Home")))
TOOLS = BASE / "Tools"
SILENT = "--no-browser" in sys.argv


def protect(data, encrypt):
    import win32crypt

    if encrypt:
        return win32crypt.CryptProtectData(
            data, "MATE local launcher", None, None, None, 1
        )
    return win32crypt.CryptUnprotectData(data, None, None, None, 1)[1]


def show(port, code):
    url = f"http://127.0.0.1:{port}/"
    if not SILENT and "--pair" not in sys.argv:
        destination = url + "#pair=" + code
        if "--connections" in sys.argv:
            destination += "&connections=1"
        if not webbrowser.open(destination):
            import ctypes

            ctypes.windll.user32.MessageBoxW(
                0,
                "Enter this code at " + url + " within five minutes.\n\n" + code,
                "MATE",
                64,
            )
    if sys.stdout:
        print("MATE is available at", url, flush=True)
        if "--pair" in sys.argv:
            print("One-time code (five minutes)", code, flush=True)
    elif "--pair" in sys.argv:
        import ctypes

        ctypes.windll.user32.MessageBoxW(
            0,
            "Enter this code at " + url + " within five minutes.\n\n" + code,
            "MATE",
            64,
        )


def open_running():
    import pywintypes

    path = HOME / "instance.bin"
    for _ in range(18):
        try:
            port, secret = protect(path.read_bytes(), False).decode().split()
            port = int(port)
            with httpx.Client(trust_env=False, timeout=2) as c:
                r = c.post(
                    f"http://127.0.0.1:{port}/launch", headers={"X-Mate-Launch": secret}
                )
                code = r.json()["code"]
            show(port, code)
            return
        except (
            OSError,
            httpx.HTTPError,
            ValueError,
            KeyError,
            TypeError,
            pywintypes.error,
        ):
            time.sleep(0.4)
    raise RuntimeError("The active MATE process is not responding.")


def listener(port):
    sock = socket.socket()
    if os.name == "nt":
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        sock.bind(("127.0.0.1", port))
    except OSError:
        sock.bind(("127.0.0.1", 0))
    return sock


def ollama():
    folder = Path(os.getenv("MATE_MODELS", str(BASE / "Studio/Runtime/LocalModels")))
    exe = executable("ollama", TOOLS)
    if not folder.is_dir():
        try:
            if (
                httpx.get(
                    "http://127.0.0.1:11434/api/tags", timeout=1, trust_env=False
                ).status_code
                == 200
            ):
                return "http://127.0.0.1:11434", None
        except httpx.HTTPError:
            pass
    if not exe:
        return "http://127.0.0.1:11434", None
    with listener(0) as s:
        host = "127.0.0.1:" + str(s.getsockname()[1])
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in (
            "PATH",
            "TEMP",
            "TMP",
            "USERPROFILE",
            "LOCALAPPDATA",
            "SYSTEMROOT",
            "PROGRAMFILES",
            "WINDIR",
            "APPDATA",
            "HOME",
            "OLLAMA_MODELS",
            "CUDA_PATH",
        )
    }
    env.update(
        OLLAMA_HOST=host,
        OLLAMA_NO_CLOUD="1",
        OLLAMA_NUM_PARALLEL="1",
        OLLAMA_MAX_LOADED_MODELS="1",
        OLLAMA_CONTEXT_LENGTH="8192",
        OLLAMA_KEEP_ALIVE="8m",
    )
    if folder.is_dir():
        env["OLLAMA_MODELS"] = str(folder)
    p = subprocess.Popen(
        [exe, "serve"],
        env=env,
        cwd=HOME,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=HIDDEN,
    )
    return "http://" + host, p


def main():
    import msvcrt

    browsers = BASE / "Studio/work/design-browsers"
    if browsers.is_dir():
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(browsers))
    HOME.mkdir(parents=True, exist_ok=True)
    lock = (HOME / "instance.lock").open("a+b")
    try:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        return open_running()
    sock = listener(7420)
    port = sock.getsockname()[1]
    auth = Access()
    url, local = ollama()
    try:
        app = make_app(HOME, TOOLS, url, port, auth)
        app.state.wait_for_ollama = local is not None
        app.state.managed_ollama = local is not None
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=port,
                access_log=False,
                log_config=None,
                log_level="error",
                ws="none",
                proxy_headers=False,
            )
        )
        app.state.stop = lambda: setattr(server, "should_exit", True)
        (HOME / "instance.bin").write_bytes(
            protect(f"{port} {auth.launch}".encode(), True)
        )
        code = auth.issue()

        def ready():
            for _ in range(100):
                if server.started:
                    show(port, code)
                    return
                time.sleep(0.1)

        threading.Thread(target=ready, daemon=True).start()
        server.run(sockets=[sock])
    finally:
        if local and local.poll() is None:
            stop_tree(local.pid)
        lock.close()


if __name__ == "__main__":
    if getattr(sys, "frozen", False):
        import multiprocessing

        multiprocessing.freeze_support()
    try:
        main()
    except Exception as e:
        if sys.stderr:
            raise
        import ctypes

        ctypes.windll.user32.MessageBoxW(
            0,
            f"MATE could not start ({type(e).__name__}). Check your installation and permissions.",
            "MATE",
            16,
        )
