"""Issue #20 Req 1 follow-up: Linux client follows backend `/v1/config` capture settings."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from linux.miniskydive_linux import MiniSkydiveLinuxClient


class _FakeResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *_exc: Any) -> bool:
        return False


class _FakeOpener:
    def __init__(self, payload: dict[str, Any] | None = None, exc: Exception | None = None) -> None:
        self._payload = payload or {}
        self._exc = exc
        self.urls: list[str] = []

    def open(self, url: Any, timeout: float = 0.0) -> Any:
        self.urls.append(str(getattr(url, "full_url", url)))
        if self._exc is not None:
            raise self._exc
        return _FakeResponse(self._payload)


def _bare_client() -> MiniSkydiveLinuxClient:
    client = MiniSkydiveLinuxClient.__new__(MiniSkydiveLinuxClient)
    client.ws_url = "ws://127.0.0.1:8790/v1/session"
    client.max_edge = 1280
    client.jpeg_quality = 58
    return client


def test_linux_sync_capture_config_from_backend(monkeypatch: Any) -> None:
    opener = _FakeOpener({"capture": {"max_edge": 1920, "jpeg_quality": 82}})
    monkeypatch.setattr("linux.miniskydive_linux._NO_PROXY_OPENER", opener)
    client = _bare_client()

    client._sync_runtime_config_from_backend()

    assert client.max_edge == 1920
    assert client.jpeg_quality == 82
    assert opener.urls == ["http://127.0.0.1:8790/v1/config"]


def test_linux_sync_capture_config_clamps_and_tolerates_offline(monkeypatch: Any) -> None:
    client = _bare_client()

    monkeypatch.setattr(
        "linux.miniskydive_linux._NO_PROXY_OPENER",
        _FakeOpener({"capture": {"max_edge": 99999, "jpeg_quality": 10}}),
    )
    client._sync_runtime_config_from_backend()
    assert client.max_edge == 3840
    assert client.jpeg_quality == 30

    monkeypatch.setattr("linux.miniskydive_linux._NO_PROXY_OPENER", _FakeOpener(exc=OSError("offline")))
    client._sync_runtime_config_from_backend()
    assert client.max_edge == 3840
    assert client.jpeg_quality == 30


def test_linux_sync_capture_config_ignores_missing_section(monkeypatch: Any) -> None:
    monkeypatch.setattr("linux.miniskydive_linux._NO_PROXY_OPENER", _FakeOpener({"llm": {}}))
    client = _bare_client()

    client._sync_runtime_config_from_backend()

    assert client.max_edge == 1280
    assert client.jpeg_quality == 58


def test_linux_sync_runtime_config_applies_virtual_cursor(monkeypatch: Any) -> None:
    client = _bare_client()
    client.virtual_cursor_enabled = True
    monkeypatch.setattr("linux.miniskydive_linux._NO_PROXY_OPENER", _FakeOpener({"virtual_cursor": False}))

    client._sync_runtime_config_from_backend()

    assert client.virtual_cursor_enabled is False
