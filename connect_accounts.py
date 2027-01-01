"""Run the installed providers' interactive sign-ins and verify through the running MATE service."""

import argparse
import contextlib
import subprocess
import time

import httpx

from launch import HOME, TOOLS, protect
from mate.providers import environment, executable

MODELS = {"claude": "sonnet", "copilot": "auto"}
NAMES = {"claude": "Claude Code", "copilot": "GitHub Copilot"}


@contextlib.contextmanager
def session():
    port, secret = protect((HOME / "instance.bin").read_bytes(), False).decode().split()
    origin = f"http://127.0.0.1:{int(port)}"
    with httpx.Client(
        base_url=origin,
        trust_env=False,
        timeout=365,
        headers={"X-Mate": "1", "Origin": origin},
    ) as client:
        if client.get("/health", timeout=3).json().get("app") != "MATE Core":
            raise ValueError("Unexpected local service.")
        response = client.post("/launch", headers={"X-Mate-Launch": secret}, timeout=5)
        response.raise_for_status()
        client.post(
            "/api/unlock", json={"code": response.json()["code"]}
        ).raise_for_status()
        try:
            yield client
        finally:
            with contextlib.suppress(httpx.HTTPError):
                client.post("/api/lock", timeout=5)


def discover(client):
    client.post("/api/providers/refresh")
    for _ in range(35):
        state = client.get("/api/providers").json()
        if not state["refreshing"]:
            return {p["id"]: p for p in state["providers"]}
        time.sleep(1)
    raise TimeoutError("MATE is still checking installed tools.")


def verify(client, key):
    r = client.post("/api/test", json={"provider": key, "model": MODELS[key]})
    if r.is_success:
        print(NAMES[key], "replied through MATE.")
        return True
    print(r.json().get("error", NAMES[key] + " could not be verified."))
    return False


def connect(client, key, status, check_only=False):
    item = status[key]
    if item["state"] == "Not installed":
        print("Install", NAMES[key], "before signing in.")
        return False
    if item["state"] != "Sign in" or key == "copilot":
        if verify(client, key):
            return True
        item = next(
            p
            for p in client.get("/api/providers").json()["providers"]
            if p["id"] == key
        )
        if item["state"] != "Sign in":
            return False
    if check_only:
        print(NAMES[key], "needs authorization.")
        return False
    binary = executable(key, TOOLS)
    if not binary:
        print("Missing", NAMES[key])
        return False
    args = (
        ["auth", "login", "--claudeai"]
        if key == "claude"
        else ["login", "--device-code"]
    )
    print("Follow the instructions below for", NAMES[key] + ".")
    print(
        "Keep this window open until the provider confirms sign-in. Never share any codes."
    )
    if subprocess.call([binary, *args], cwd=HOME, env=environment()) != 0:
        print("No successful login reported by", NAMES[key])
        return False
    state = discover(client)
    if key == "copilot":
        time.sleep(6)
    if state[key]["state"] == "Sign in" and key == "claude":
        print("Claude did not save a Claude Code session. Check the account and plan.")
        return False
    return verify(client, key)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check MATE without opening sign-in windows.",
    )
    parser.add_argument("--provider", choices=MODELS)
    config = parser.parse_args()
    print("Each connection test may use one request from your provider allowance.")
    try:
        with session() as client:
            providers = discover(client)
            results = [
                connect(client, p, providers, config.check)
                for p in ([config.provider] if config.provider else MODELS)
            ]
            return 0 if all(results) else 1
    except (OSError, ValueError, KeyError, httpx.HTTPError, AssertionError):
        print(
            "MATE could not be reached. Open MATE.exe with this Windows account and retry."
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
