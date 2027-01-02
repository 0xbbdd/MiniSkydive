"""Unit tests for the XDG Desktop Portal ScreenCast PipeWire helper."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from skydive_agent.actions import _portal_screencast_helper as helper  # noqa: E402


def test_extract_stream_info_parses_size_and_rejects_empty() -> None:
    assert helper._extract_stream_info({"streams": [(42, {"size": (1920, 1200)})]}) == (42, 1920, 1200)
    assert helper._extract_stream_info({"streams": [(7, {"size": "bad"})]}) == (7, 0, 0)
    assert helper._extract_stream_info({"streams": [(9, {})]}) == (9, 0, 0)
    with pytest.raises(helper._Abort) as exc_info:
        helper._extract_stream_info({"streams": []})
    assert exc_info.value.code == helper.EXIT_STREAM


def test_emit_error_writes_single_line_protocol_header(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    written: list[tuple[int, bytes]] = []
    monkeypatch.setattr(helper, "_write_all", lambda fd, data: written.append((fd, data)))

    helper._emit_error(helper.EXIT_CANCELLED, "first line\nsecond line")
    assert written == [(1, b"PORTAL_ERROR 6 first line\n")]
    assert "first line" in capsys.readouterr().err

    # After PORTAL_OK is sent, errors must only log to stderr and never corrupt the JPEG stdout stream.
    written.clear()
    helper._emit_error(helper.EXIT_STREAM, "pipeline died", write_stdout=False)
    assert written == []
    assert "pipeline died" in capsys.readouterr().err


def test_start_gst_builds_pipeline_with_and_without_pipewire_fd(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], dict]] = []

    def _fake_popen(args: list[str], **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(pid=123)

    monkeypatch.setattr(helper.subprocess, "Popen", _fake_popen)

    helper._start_gst(55, None)
    args1, kw1 = calls[-1]
    assert args1[:5] == ["gst-launch-1.0", "-q", "pipewiresrc", "path=55", "do-timestamp=true"]
    assert kw1["pass_fds"] == ()

    helper._start_gst(55, 9)
    args2, kw2 = calls[-1]
    assert args2[:5] == ["gst-launch-1.0", "-q", "pipewiresrc", "path=55", "fd=9"]
    assert kw2["pass_fds"] == (9,)


def test_call_request_maps_portal_response_codes() -> None:
    class _FakeVariant:
        def __init__(self, value):
            self._v = value

        def unpack(self):
            return self._v

    class _FakeGLib:
        class VariantType:
            @staticmethod
            def new(s):
                return s

        class MainContext:
            @staticmethod
            def default():
                return SimpleNamespace(iteration=lambda _b: False)

    fake_gio = SimpleNamespace(DBusSignalFlags=SimpleNamespace(NONE=0), DBusCallFlags=SimpleNamespace(NONE=0))

    def _run_with_code(resp_code: int, payload: dict):
        class _FakeConn:
            def __init__(self) -> None:
                self.cb = None
                self.unsubscribed = False

            def signal_subscribe(self, *_a):
                self.cb = _a[-1]
                return 1

            def call_sync(self, *_a):
                assert self.cb is not None
                # Unrelated path sharing prefix must be ignored before exact token match.
                self.cb(self, "s", "/org/freedesktop/portal/desktop/request/1/tok_10", "i", "Response", _FakeVariant((2, {})))
                self.cb(self, "s", "/org/freedesktop/portal/desktop/request/1/tok_1", "i", "Response", _FakeVariant((resp_code, payload)))
                return _FakeVariant(("/org/freedesktop/portal/desktop/request/1/tok_1",))

            def signal_unsubscribe(self, _sub):
                self.unsubscribed = True

        conn = _FakeConn()
        res = helper._call_request(conn, _FakeGLib, fake_gio, "Start", None, "tok_1", 5.0)
        assert conn.unsubscribed is True
        return res

    assert _run_with_code(0, {"streams": [(1, {})]}) == {"streams": [(1, {})]}
    with pytest.raises(helper._Abort) as exc1:
        _run_with_code(1, {})
    assert exc1.value.code == helper.EXIT_CANCELLED
    with pytest.raises(helper._Abort) as exc2:
        _run_with_code(2, {})
    assert exc2.value.code == helper.EXIT_PORTAL


def test_helper_script_exits_with_code_3_when_gi_is_missing() -> None:
    script = Path(helper.__file__).resolve()
    res = subprocess.run(
        [sys.executable, "-c", f"import sys; sys.modules['gi'] = None; import runpy; runpy.run_path({str(script)!r}, run_name='__main__')"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert res.returncode == helper.EXIT_NO_GI
    assert res.stdout.startswith("PORTAL_ERROR 3 ")
