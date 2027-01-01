"""Check and wait for a local MiniSkydive brain ``/health`` endpoint.

Used by ``windows/start_windows.bat`` so the floating companion only starts once
the brain actually answers, instead of after a fixed sleep. Loopback only:
proxies are bypassed so Clash-style HTTP_PROXY settings cannot break the check.
"""
from __future__ import annotations

import argparse
import sys
import time
import urllib.request

DEFAULT_PORT = 8790
# Matches the Go launcher DefaultStartupTimeout (windows/launcher/core.go).
DEFAULT_WAIT = 90.0
POLL_INTERVAL = 0.25


def check_health(port: int, timeout: float = 1.0) -> bool:
    """Return True when a MiniSkydive brain answers /health on 127.0.0.1:port."""
    url = f"http://127.0.0.1:{port}/health"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            body = resp.read(4096)
    except Exception:
        return False
    trimmed = body.strip()
    if not trimmed:
        return True
    # Same payload markers as isHealthyMiniSkydive in the Go launcher: a random
    # service occupying the port must not be mistaken for a ready brain.
    return b'"state"' in trimmed or b'"active_sessions"' in trimmed


def wait_for_brain(port: int, wait: float = DEFAULT_WAIT) -> bool:
    """Poll until the brain is healthy or ``wait`` seconds have elapsed."""
    deadline = time.monotonic() + max(0.0, wait)
    while True:
        if check_health(port):
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(POLL_INTERVAL, remaining))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Wait for a local MiniSkydive brain /health endpoint.")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument(
        "--wait",
        type=float,
        default=0.0,
        help="Seconds to keep polling before giving up (0 = single check).",
    )
    args = ap.parse_args(argv)
    return 0 if wait_for_brain(args.port, args.wait) else 1


if __name__ == "__main__":
    sys.exit(main())
