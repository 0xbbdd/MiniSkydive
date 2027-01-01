"""Behavioural tests for windows/brain_health.py (loopback /health polling)."""
from __future__ import annotations

import importlib.util
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "brain_health", REPO_ROOT / "windows" / "brain_health.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


bh = _load_module()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Handler(BaseHTTPRequestHandler):
    payload = b'{"state": "idle", "active_sessions": 0}'
    status = 200

    def do_GET(self):  # noqa: N802 - stdlib naming
        if self.path != "/health":
            self.send_error(404)
            return
        body = type(self).payload
        self.send_response(type(self).status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # keep pytest output quiet
        pass


def _serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


@pytest.fixture()
def healthy_server():
    server = _serve(_Handler)
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()


def test_healthy_brain_is_detected(healthy_server):
    assert bh.check_health(healthy_server) is True
    assert bh.main(["--port", str(healthy_server)]) == 0


def test_unrelated_service_on_port_is_not_a_brain():
    class Foreign(_Handler):
        payload = b'{"hello": "world"}'

    server = _serve(Foreign)
    try:
        assert bh.check_health(server.server_address[1]) is False
    finally:
        server.shutdown()
        server.server_close()


def test_http_500_is_not_ready():
    class Broken(_Handler):
        status = 500

    server = _serve(Broken)
    try:
        assert bh.check_health(server.server_address[1]) is False
    finally:
        server.shutdown()
        server.server_close()


def test_closed_port_fails_fast():
    port = _free_port()
    start = time.monotonic()
    assert bh.check_health(port) is False
    assert bh.main(["--port", str(port)]) == 1
    assert time.monotonic() - start < 5


def test_wait_returns_once_brain_appears():
    port = _free_port()
    server_holder = {}

    def start_later():
        time.sleep(0.6)
        server_holder["server"] = _serve_at(port)

    def _serve_at(p):
        server = ThreadingHTTPServer(("127.0.0.1", p), _Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server

    thread = threading.Thread(target=start_later, daemon=True)
    thread.start()
    try:
        start = time.monotonic()
        assert bh.wait_for_brain(port, wait=10) is True
        assert time.monotonic() - start < 10
    finally:
        thread.join(timeout=5)
        if "server" in server_holder:
            server_holder["server"].shutdown()
            server_holder["server"].server_close()


def test_wait_times_out_when_nothing_listens():
    port = _free_port()
    start = time.monotonic()
    assert bh.wait_for_brain(port, wait=0.5) is False
    assert 0.4 <= time.monotonic() - start < 5


def test_proxy_environment_does_not_break_loopback_check(healthy_server, monkeypatch):
    # Clash-style proxy env must not intercept the 127.0.0.1 health probe.
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1,[::1]")
    assert bh.check_health(healthy_server) is True
