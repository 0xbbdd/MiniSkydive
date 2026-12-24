"""Regression tests for the GNOME Wayland XDG portal ScreenCast capture backend."""
from __future__ import annotations

import io
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from skydive_agent.actions import linux_executor, portal_screencast  # noqa: E402
from skydive_agent.actions.portal_screencast import PortalUnavailable, _JpegFramer  # noqa: E402


def _jpeg(color: tuple[int, int, int], size: tuple[int, int] = (32, 24)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG")
    return buf.getvalue()


def test_jpeg_framer_reassembles_stream_fed_in_small_chunks() -> None:
    frames = [_jpeg((255, 0, 0)), _jpeg((0, 255, 0)), _jpeg((0, 0, 255))]
    stream = b"".join(frames)
    framer = _JpegFramer()
    out: list[bytes] = []
    for i in range(0, len(stream), 7):
        out.extend(framer.feed(stream[i : i + 7]))
    assert out == frames


def test_jpeg_framer_skips_leading_garbage_and_keeps_partial_tail() -> None:
    first = _jpeg((10, 20, 30))
    second = _jpeg((40, 50, 60))
    framer = _JpegFramer()
    out = framer.feed(b"noise" + first + second[: len(second) // 2])
    assert out == [first]
    out = framer.feed(second[len(second) // 2 :])
    assert out == [second]


def test_portal_reason_rejects_non_wayland_sessions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(portal_screencast.sys, "platform", "linux")
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")
    reason = portal_screencast.portal_unavailable_reason()
    assert reason is not None
    assert "Wayland" in reason


def test_portal_reason_rejects_non_gnome_desktops(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(portal_screencast.sys, "platform", "linux")
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    reason = portal_screencast.portal_unavailable_reason()
    assert reason is not None
    assert "GNOME" in reason


def test_capture_linux_screen_falls_back_when_portal_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(linux_executor, "detect_linux_session_type", lambda env=None: "wayland")

    def _boom(**_kwargs: Any) -> Any:
        raise PortalUnavailable("portal stream closed")

    monkeypatch.setattr(portal_screencast, "capture_screen_via_portal", _boom)

    class _FakeImageGrab:
        @staticmethod
        def grab(*_args: Any, **_kwargs: Any) -> Image.Image:
            return Image.new("RGB", (640, 480), (12, 34, 56))

    monkeypatch.setattr("PIL.ImageGrab.grab", _FakeImageGrab.grab)

    frame = linux_executor.capture_linux_screen(max_edge=320, jpeg_quality=60, seq=7)
    assert frame.seq == 7
    assert frame.width == 320
    assert frame.height == 240
    with Image.open(io.BytesIO(frame.jpeg_bytes)) as im:
        assert im.size == (320, 240)


def test_stream_start_surfaces_helper_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    helper = tmp_path / "helper.py"
    helper.write_text("import sys\nsys.stdout.write('PORTAL_ERROR 6 cancelled\\n')\nsys.stdout.flush()\n")
    stream = portal_screencast._PortalStream(sys.executable, helper)
    with pytest.raises(PortalUnavailable) as excinfo:
        stream.start()
    stream.close()
    assert getattr(excinfo.value, "code", None) == 6
    assert "cancelled" in str(excinfo.value)


def test_stream_start_reports_success_header(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    helper = tmp_path / "helper.py"
    helper.write_text(
        "import sys, time\n"
        "sys.stdout.write('PORTAL_OK node=42\\n')\n"
        "sys.stdout.flush()\n"
        "time.sleep(0.5)\n"
    )
    stream = portal_screencast._PortalStream(sys.executable, helper)
    stream.start()
    assert stream.alive
    stream.close()
    assert not stream.alive


def test_static_screen_reuses_latest_frame_while_portal_stream_alive(tmp_path: Path) -> None:
    first = _jpeg((10, 20, 30))
    helper = tmp_path / "static_helper.py"
    helper.write_text(
        "import sys, time\n"
        f"frame = {first!r}\n"
        "sys.stdout.buffer.write(b'PORTAL_OK node=7\\n' + frame)\n"
        "sys.stdout.buffer.flush()\n"
        "time.sleep(5.0)\n"
    )
    stream = portal_screencast._PortalStream(sys.executable, helper)
    try:
        stream.start()
        ts1, data1 = stream.next_frame(timeout=2.0, static_wait=0.05)
        assert data1 == first
        # Simulate a desktop that has remained completely static for longer than FRAME_STALE_S.
        with stream._cond:
            stale_ts = ts1 - (portal_screencast.FRAME_STALE_S + 10.0)
            stream._frames[-1] = (stale_ts, data1)
            stream._served_ts = stale_ts
        ts2, data2 = stream.next_frame(timeout=2.0, static_wait=0.05)
        assert data2 == first
        assert ts2 == stale_ts
        assert stream.alive
    finally:
        stream.close()


def test_dead_portal_stream_raises_unavailable_instead_of_reusing_stale_frame(tmp_path: Path) -> None:
    first = _jpeg((90, 80, 70))
    helper = tmp_path / "dying_helper.py"
    helper.write_text(
        "import sys, time\n"
        f"frame = {first!r}\n"
        "sys.stdout.buffer.write(b'PORTAL_OK node=9\\n' + frame)\n"
        "sys.stdout.buffer.flush()\n"
        "time.sleep(0.05)\n"
    )
    stream = portal_screencast._PortalStream(sys.executable, helper)
    try:
        stream.start()
        _, data1 = stream.next_frame(timeout=2.0, static_wait=0.05)
        assert data1 == first
        assert stream._proc is not None
        stream._proc.wait(timeout=2.0)
        with pytest.raises(PortalUnavailable):
            stream.next_frame(timeout=1.0, static_wait=0.05)
    finally:
        stream.close()


def test_capture_screen_via_portal_reconnects_once_before_falling_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frame_bytes = _jpeg((12, 34, 56), size=(64, 48))
    starts: list[int] = []

    class _FakeStream:
        def __init__(self, _python: str, _helper: Path = portal_screencast.HELPER_PATH) -> None:
            self._id = len(starts)
            starts.append(self._id)
            self.alive = True
            self.closed = False

        def start(self) -> None:
            return None

        def next_frame(self, **_kwargs: Any) -> tuple[float, bytes]:
            if self._id == 0:
                self.alive = False
                raise PortalUnavailable("pipewire reload")
            return (123.0, frame_bytes)

        def close(self) -> None:
            self.closed = True
            self.alive = False

    monkeypatch.setattr(portal_screencast, "portal_unavailable_reason", lambda: None)
    monkeypatch.setattr(portal_screencast, "_portal_python", lambda: sys.executable)
    monkeypatch.setattr(portal_screencast, "_PortalStream", _FakeStream)
    monkeypatch.setattr(portal_screencast, "_shutdown", False)
    monkeypatch.setattr(portal_screencast, "_disabled_reason", None)
    old_stream = _FakeStream(sys.executable)
    monkeypatch.setattr(portal_screencast, "_backend", old_stream)
    monkeypatch.setattr(portal_screencast, "_atexit_done", True)

    try:
        frame = portal_screencast.capture_screen_via_portal(max_edge=64, jpeg_quality=60, seq=11)
        assert frame.seq == 11
        assert frame.width == 64
        assert frame.height == 48
        assert old_stream.closed
        assert len(starts) == 2
    finally:
        portal_screencast._backend = None


def test_start_gst_includes_keepalive_time_when_supported(monkeypatch: pytest.MonkeyPatch) -> None:
    from skydive_agent.actions import _portal_screencast_helper as helper

    captured: list[list[str]] = []

    def _fake_popen(args: list[str], **_kwargs: Any) -> Any:
        captured.append(list(args))
        return object()

    monkeypatch.setattr(helper.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(helper, "_pipewiresrc_supports_keepalive", lambda: True)
    helper._start_gst(42, None)
    assert f"keepalive-time={helper.KEEPALIVE_MS}" in captured[-1]

    monkeypatch.setattr(helper, "_pipewiresrc_supports_keepalive", lambda: False)
    helper._start_gst(42, None)
    assert all(not arg.startswith("keepalive-time=") for arg in captured[-1])


def test_linux_session_skips_local_watch_when_client_owns_fresh_frame() -> None:
    from skydive_agent.api.skydive_session import SkydiveAppSession

    sess = object.__new__(SkydiveAppSession)
    sess._resolved_target = lambda: "linux"  # type: ignore[method-assign]
    sess._session_created = False
    sess.client_capabilities = set()
    sess._last_app_frame_at = 0.0

    # Before handshake completes, do not race the Linux GUI to open a second portal session.
    assert sess._should_skip_local_watch() is True

    # Native Linux client owns screen streaming (`fresh_frame`).
    sess._session_created = True
    sess.client_capabilities = {"fresh_frame", "virtual_cursor"}
    assert sess._should_skip_local_watch() is True

    # Standalone Web Console on Linux does not stream frames, so backend fallback watch remains active.
    sess.client_capabilities = set()
    assert sess._should_skip_local_watch() is False


def test_provide_latest_frame_skips_local_linux_capture_when_client_owns_fresh_frame() -> None:
    from types import SimpleNamespace

    from skydive_agent.api.skydive_session import SkydiveAppSession

    sess = object.__new__(SkydiveAppSession)
    sess._resolved_target = lambda: "linux"  # type: ignore[method-assign]
    sess._session_created = True
    sess.client_capabilities = {"fresh_frame", "virtual_cursor"}
    sess.latest_app_frame = None
    sess.runtime = SimpleNamespace(
        cfg=SimpleNamespace(agent=SimpleNamespace(watch_max_edge=1280, jpeg_quality=60, dry_run=False))
    )

    called = False

    def _boom(**_kwargs: Any) -> Any:
        nonlocal called
        called = True
        raise AssertionError("Brain must not open a competing Linux portal session")

    sess._capture_local_target = _boom  # type: ignore[method-assign]
    frame = sess._provide_latest_frame(seq=3)
    assert called is False
    assert frame.seq == 3
    assert len(frame.jpeg_bytes) > 0


@pytest.mark.skipif(os.name != "posix", reason="POSIX pipe/select IPC")
def test_stream_parses_remotedesktop_header_and_executes_input_commands(tmp_path: Path) -> None:
    helper = tmp_path / "rd_helper.py"
    helper.write_text(
        "import json, os, sys\n"
        "os.write(1, b'PORTAL_OK node=77 width=1920 height=1200 devices=3\\n')\n"
        "rfd = int(os.environ['MINISKYDIVE_PORTAL_REPLY_FD'])\n"
        "for raw in sys.stdin:\n"
        "    cmd = json.loads(raw)\n"
        "    if cmd.get('op') == 'fail_me':\n"
        "        reply = {'id': cmd['id'], 'ok': False, 'error': 'denied'}\n"
        "    else:\n"
        "        reply = {'id': cmd['id'], 'ok': True}\n"
        "    os.write(rfd, (json.dumps(reply) + '\\n').encode())\n"
    )
    stream = portal_screencast._PortalStream(sys.executable, helper)
    try:
        stream.start()
        assert stream.node_id == 77
        assert stream.stream_width == 1920
        assert stream.stream_height == 1200
        assert stream.devices == 3
        assert stream.has_pointer is True
        assert stream.has_keyboard is True

        stream.send_command({"op": "pointer_ops", "ops": [["move", 100, 200], ["click", 1, 1]]})
        with pytest.raises(RuntimeError, match="denied"):
            stream.send_command({"op": "fail_me"})
    finally:
        stream.close()


def test_wayland_executor_uses_portal_remotedesktop_and_stream_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    import subprocess
    from skydive_agent.actions.parser import parse_action_line
    from skydive_agent.types import ScreenFrame

    monkeypatch.setattr(linux_executor, "detect_linux_session_type", lambda env=None: "wayland")
    monkeypatch.setattr(portal_screencast, "portal_stream_bounds", lambda: (0, 0, 1920, 1200))

    sent_portal: list[tuple[dict[str, Any], bool, bool]] = []

    def _fake_portal_send(
        payload: dict[str, Any],
        *,
        need_pointer: bool = False,
        need_keyboard: bool = False,
        timeout: float = 10.0,
    ) -> bool:
        sent_portal.append((payload, need_pointer, need_keyboard))
        return True

    monkeypatch.setattr(portal_screencast, "portal_send_input", _fake_portal_send)

    wl_copy_inputs: list[bytes] = []

    def _fake_popen(argv: list[str], **_kwargs: Any) -> Any:
        class _CaptureStdin:
            def __init__(self) -> None:
                self.buf = bytearray()

            def write(self, data: bytes) -> int:
                self.buf.extend(data)
                return len(data)

            def close(self) -> None:
                return None

        class _DummyProc:
            def __init__(self) -> None:
                self.stdin = _CaptureStdin()

            def wait(self, timeout: float | None = None) -> int:
                wl_copy_inputs.append(bytes(self.stdin.buf))
                return 0

        assert argv == ["wl-copy"]
        return _DummyProc()

    monkeypatch.setattr(linux_executor.shutil, "which", lambda name: f"/usr/bin/{name}" if name == "wl-copy" else None)
    monkeypatch.setattr(linux_executor.subprocess, "Popen", _fake_popen)

    ex = linux_executor.LinuxExecutor(coord_space="pixel")
    frame = ScreenFrame(jpeg_bytes=b"x", width=960, height=600, seq=1)

    async def _run() -> None:
        for line in (
            "click 480 300 left",
            "scroll 480 300 0 3",
            "press cmd+l",
            'type "abc"',
            'type "你好世界"',
        ):
            cmd = parse_action_line(line)
            assert cmd is not None
            res = await ex.execute(cmd, frame)
            assert res.ok is True, f"failed {line}: {res.error}"

    asyncio.run(_run())

    # Click mapped via portal_stream_bounds (960x600 -> 1920x1200 => 960, 600)
    assert sent_portal[0][0] == {"op": "pointer_ops", "ops": [["move", 960, 600], ["click", 1, 1]]}
    assert sent_portal[0][1] is True
    # Scroll emits explicit scroll op (never X11 wheel button 4/5 or middle click!)
    assert sent_portal[1][0] == {"op": "pointer_ops", "ops": [["move", 960, 600], ["scroll", 0, 3]]}
    # Shortcut `cmd+l` -> evdev keycodes [KEY_LEFTCTRL=29, KEY_L=38]
    assert sent_portal[2][0]["op"] == "press_keys"
    assert sent_portal[2][0]["keycodes"] == [29, 38]
    assert sent_portal[2][2] is True
    # ASCII text -> X11 keysyms [97, 98, 99]
    assert sent_portal[3][0] == {"op": "type_keysyms", "keysyms": [97, 98, 99]}
    # CJK text -> wl-copy + portal Ctrl+V ([29, 47])
    assert wl_copy_inputs == ["你好世界".encode("utf-8")]
    assert sent_portal[4][0] == {"op": "press_keys", "keycodes": [29, 47]}


def test_wayland_ydotool_scroll_hotkeys_and_error_checking(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    import subprocess
    from skydive_agent.actions.parser import parse_action_line
    from skydive_agent.types import ScreenFrame

    monkeypatch.setattr(linux_executor, "detect_linux_session_type", lambda env=None: "wayland")
    monkeypatch.setattr(portal_screencast, "portal_send_input", lambda *_a, **_kw: False)
    monkeypatch.setattr(portal_screencast, "portal_stream_bounds", lambda: None)

    recorded: list[list[str]] = []
    fail_ydotool = {"flag": False}

    def _fake_runner(argv: list[str], _stdin: bytes | None) -> subprocess.CompletedProcess[bytes]:
        recorded.append(list(argv))
        if argv[0] == "wtype":
            return subprocess.CompletedProcess(argv, 1, b"", b"Compositor does not support the virtual keyboard protocol")
        if argv[0] == "ydotool" and fail_ydotool["flag"]:
            return subprocess.CompletedProcess(argv, 1, b"", b"failed to connect socket")
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    ex = linux_executor.LinuxExecutor(
        coord_space="pixel",
        bounds_provider=lambda: (0, 0, 1920, 1080),
        runner=_fake_runner,
    )
    ex._has_tool = lambda name: name in ("ydotool", "wtype", "wl-copy")  # type: ignore[method-assign]
    frame = ScreenFrame(jpeg_bytes=b"x", width=1920, height=1080, seq=1)

    async def _run() -> None:
        # 1. Scroll must use `ydotool mousemove -w` (NOT `ydotool click 0xC2` middle click!)
        r_scroll = await ex.execute(parse_action_line("scroll 500 400 0 3"), frame)  # type: ignore[arg-type]
        assert r_scroll.ok is True
        assert ["ydotool", "mousemove", "-w", "--", "-x", "0", "-y", "-3"] in recorded
        assert ["ydotool", "click", "0xC2"] not in recorded

        # 2. Hotkey falls back from failing `wtype` to `ydotool key` with evdev keycodes
        assert linux_executor.keys_to_evdev_keycodes(["shift", "plus"]) == [42, 13]
        r_key = await ex.execute(parse_action_line("press cmd+c"), frame)  # type: ignore[arg-type]
        assert r_key.ok is True
        assert ["ydotool", "key", "29:1", "46:1", "46:0", "29:0"] in recorded

        # 3. Failing ydotool must NOT silently succeed
        fail_ydotool["flag"] = True
        r_fail = await ex.execute(parse_action_line("click 100 200 left"), frame)  # type: ignore[arg-type]
        assert r_fail.ok is False
        assert "ydotool failed" in (r_fail.error or "")

    asyncio.run(_run())


def test_check_linux_permissions_reports_portal_rd_and_checks_ydotool_socket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(linux_executor, "detect_linux_session_type", lambda env=None: "wayland")
    monkeypatch.setattr(linux_executor, "get_linux_primary_bounds", lambda: (0, 0, 1920, 1200))
    monkeypatch.setattr(portal_screencast, "portal_unavailable_reason", lambda: None)
    monkeypatch.setattr(portal_screencast, "portal_remote_desktop_available", lambda: True)
    monkeypatch.setattr(linux_executor.shutil, "which", lambda name: f"/usr/bin/{name}" if name == "ydotool" else None)
    monkeypatch.setattr(linux_executor, "_ydotool_socket_available", lambda env=None: False)

    perms = linux_executor.check_linux_permissions()
    assert perms["input_backend"] == "portal_remote_desktop"
    assert perms["ydotool_daemon_running"] is False
    assert perms["accessibility"] is True

    # Without portal RemoteDesktop and without running ydotoold, do NOT falsely claim ydotool works.
    monkeypatch.setattr(portal_screencast, "portal_remote_desktop_available", lambda: False)
    perms2 = linux_executor.check_linux_permissions()
    assert perms2["input_backend"] == "none"
    assert perms2["accessibility"] is False


def test_helper_write_all_loops_across_partial_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    from skydive_agent.actions import _portal_screencast_helper as helper

    written = bytearray()

    def _partial_write(_fd: int, data: Any) -> int:
        chunk = bytes(data)[:5]
        written.extend(chunk)
        return len(chunk)

    monkeypatch.setattr(helper.os, "write", _partial_write)
    payload = b"0123456789abcdef"
    helper._write_all(1, payload)
    assert bytes(written) == payload


def test_portal_send_input_does_not_block_behind_capture_next_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading

    frame_bytes = _jpeg((20, 40, 60), size=(64, 48))
    entered_next = threading.Event()
    release_next = threading.Event()
    sent: list[dict[str, Any]] = []

    class _ConcurrentStream:
        alive = True
        has_pointer = True
        has_keyboard = True

        def next_frame(self, **_kwargs: Any) -> tuple[float, bytes]:
            entered_next.set()
            assert release_next.wait(timeout=2.0)
            return (1.0, frame_bytes)

        def send_command(self, payload: dict[str, Any], **_kwargs: Any) -> None:
            sent.append(payload)

        def close(self) -> None:
            self.alive = False

    stream = _ConcurrentStream()
    monkeypatch.setattr(portal_screencast, "portal_unavailable_reason", lambda: None)
    monkeypatch.setattr(portal_screencast, "_shutdown", False)
    monkeypatch.setattr(portal_screencast, "_disabled_reason", None)
    monkeypatch.setattr(portal_screencast, "_backend", stream)

    cap_result: list[Any] = []
    t = threading.Thread(
        target=lambda: cap_result.append(portal_screencast.capture_screen_via_portal(max_edge=64, seq=1)),
        daemon=True,
    )
    t.start()
    try:
        assert entered_next.wait(timeout=2.0)
        # While capture_screen_via_portal is waiting in next_frame(), portal_send_input must proceed immediately.
        assert portal_screencast.portal_send_input({"op": "pointer_ops", "ops": []}, need_pointer=True) is True
        assert sent == [{"op": "pointer_ops", "ops": []}]
    finally:
        release_next.set()
        t.join(timeout=2.0)
        portal_screencast._backend = None

    assert len(cap_result) == 1 and cap_result[0].seq == 1
