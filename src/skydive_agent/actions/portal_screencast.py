"""Capture & control the GNOME Wayland desktop via XDG Desktop Portal (`ScreenCast` + `RemoteDesktop`).

Why this exists:
1. On GNOME Wayland every one-shot screenshot helper (`gnome-screenshot`, the Pillow `ImageGrab`
   fallback that shells out to it, `grim`, `scrot`) makes GNOME Shell play the freedesktop
   `screen-capture` event sound, so a capture loop dings on every frame.
2. GNOME Mutter does not implement the wlroots `zwp_virtual_keyboard_v1` protocol (`wtype` fails),
   and `ydotool` requires a running root/uinput `ydotoold` daemon. By contrast, XDG Desktop Portal
   `RemoteDesktop` + `ScreenCast` combines PipeWire screen streaming and native pointer/scroll/
   keyboard injection under one persisted user grant (`persist_mode=2` + `restore_token`), with
   exact stream-space coordinates and zero extra daemons or root privileges.

The D-Bus handshake runs in `_portal_screencast_helper.py` because a portal session is bound to
the D-Bus connection that created it and the app venv has no `gi`; that helper keeps one
connection open, streams JPEG frames on stdout, accepts JSON input commands on stdin, and closes
the session on EOF/SIGTERM.
"""
from __future__ import annotations

import atexit
import io
import json
import os
import select
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from ..types import ScreenFrame
from ._portal_screencast_helper import (
    DEVICE_KEYBOARD,
    DEVICE_POINTER,
    EXIT_CANCELLED,
    REPLY_FD_ENV,
)

HELPER_PATH = Path(__file__).with_name("_portal_screencast_helper.py")
PYTHON_ENV = "MINISKYDIVE_PORTAL_PYTHON"
FRAME_WAIT_S = 5.0
STATIC_FRAME_WAIT_S = 0.25
FRAME_STALE_S = 3.0  # kept for backward compatibility; live static streams reuse newest frame

_lock = threading.Lock()
_backend: "_PortalStream | None" = None
_disabled_reason: str | None = None
_shutdown = False
_atexit_done = False
_warned: set[str] = set()
_python_cache: dict[str, str | None] = {}
_pipewiresrc_cache: bool | None = None
_remotedesktop_probe_cache: bool | None = None


class PortalUnavailable(RuntimeError):
    """The portal stream cannot deliver frames; callers should use the classic fallback chain."""


class _HelperAbort(PortalUnavailable):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


class _JpegFramer:
    """Split a byte stream into complete JPEG frames (SOI..EOI)."""

    SOI = b"\xff\xd8"
    EOI = b"\xff\xd9"
    MAX_BUFFER = 16 * 1024 * 1024

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, chunk: bytes) -> list[bytes]:
        self._buf += chunk
        frames: list[bytes] = []
        while True:
            start = self._buf.find(self.SOI)
            if start < 0:
                del self._buf[: max(0, len(self._buf) - 1)]
                return frames
            if start:
                del self._buf[:start]
            end = self._buf.find(self.EOI, 2)
            if end < 0:
                if len(self._buf) > self.MAX_BUFFER:
                    self._buf.clear()
                return frames
            frames.append(bytes(self._buf[: end + 2]))
            del self._buf[: end + 2]


class _PortalStream:
    """One helper process holding a portal session open for JPEG frames and RemoteDesktop input."""

    def __init__(self, python: str, helper: Path = HELPER_PATH) -> None:
        self._python = python
        self._helper = helper
        self._proc: subprocess.Popen[bytes] | None = None
        self._reply_rfd: int | None = None
        self._reply_buf = b""
        self._cmd_lock = threading.Lock()
        self._cmd_seq = 0
        self._cond = threading.Condition()
        self._frames: deque[tuple[float, bytes]] = deque(maxlen=4)
        self._log: deque[str] = deque(maxlen=20)
        self._error: str | None = None
        self._closed = False
        self._served_ts = 0.0
        self.node_id: int = 0
        self.stream_width: int = 0
        self.stream_height: int = 0
        self.devices: int = 0

    @property
    def alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None and self._error is None

    @property
    def has_pointer(self) -> bool:
        return self.alive and bool(self.devices & DEVICE_POINTER)

    @property
    def has_keyboard(self) -> bool:
        return self.alive and bool(self.devices & DEVICE_KEYBOARD)

    def _log_tail(self) -> str:
        return self._log[-1] if self._log else "helper produced no diagnostics"

    def _parse_ok_header(self, rest: str) -> None:
        for token in rest.split():
            key, sep, val = token.partition("=")
            if not sep:
                continue
            try:
                ival = int(val)
            except ValueError:
                continue
            if key == "node":
                self.node_id = ival
            elif key == "width":
                self.stream_width = ival
            elif key == "height":
                self.stream_height = ival
            elif key == "devices":
                self.devices = ival

    def start(self) -> None:
        env = dict(os.environ)
        reply_r: int | None = None
        reply_w: int | None = None
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "bufsize": 0,
            "env": env,
        }
        if os.name == "posix":
            reply_r, reply_w = os.pipe()
            os.set_inheritable(reply_w, True)
            env[REPLY_FD_ENV] = str(reply_w)
            popen_kwargs["pass_fds"] = (reply_w,)
        try:
            proc = subprocess.Popen(
                [self._python, str(self._helper)],
                **popen_kwargs,
            )
        except BaseException:
            if reply_r is not None:
                os.close(reply_r)
            if reply_w is not None:
                os.close(reply_w)
            raise
        if reply_w is not None:
            os.close(reply_w)
        self._reply_rfd = reply_r
        self._proc = proc
        threading.Thread(target=self._drain_logs, args=(proc,), name="portal-screencast-log", daemon=True).start()
        header = proc.stdout.readline() if proc.stdout is not None else b""
        text = header.decode("utf-8", "replace").strip()
        kind, _, rest = text.partition(" ")
        if kind == "PORTAL_OK":
            self._parse_ok_header(rest)
            threading.Thread(target=self._read_frames, args=(proc,), name="portal-screencast-frames", daemon=True).start()
            return
        if kind == "PORTAL_ERROR":
            code_text, _, message = rest.partition(" ")
            try:
                code = int(code_text)
            except ValueError:
                code = 4
            raise _HelperAbort(code, message or self._log_tail())
        raise PortalUnavailable(f"portal helper failed to start: {text or self._log_tail()}")

    def _drain_logs(self, proc: subprocess.Popen[bytes]) -> None:
        stream = proc.stderr
        if stream is None:
            return
        for raw in stream:
            line = raw.decode("utf-8", "replace").rstrip()
            if not line:
                continue
            self._log.append(line)
            print(f"[portal-screencast] {line}", file=sys.stderr, flush=True)

    def _read_frames(self, proc: subprocess.Popen[bytes]) -> None:
        framer = _JpegFramer()
        stream = proc.stdout
        assert stream is not None
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            for jpeg in framer.feed(chunk):
                with self._cond:
                    self._frames.append((time.time(), jpeg))
                    self._cond.notify_all()
        with self._cond:
            if not self._closed:
                self._error = f"portal capture stream closed ({self._log_tail()})"
            self._cond.notify_all()

    def next_frame(
        self,
        *,
        timeout: float = FRAME_WAIT_S,
        static_wait: float = STATIC_FRAME_WAIT_S,
    ) -> tuple[float, bytes]:
        with self._cond:
            had_frame = bool(self._frames)
            wait_s = min(timeout, static_wait) if had_frame else timeout
            deadline = time.monotonic() + max(0.0, wait_s)
            while True:
                newest = self._frames[-1] if self._frames else None
                if newest is not None and newest[0] > self._served_ts:
                    self._served_ts = newest[0]
                    return newest
                if self._closed:
                    raise PortalUnavailable("portal capture stream closed")
                if self._error is not None:
                    raise PortalUnavailable(self._error)
                if self._proc is not None and self._proc.poll() is not None:
                    raise PortalUnavailable(f"portal capture stream closed ({self._log_tail()})")
                left = deadline - time.monotonic()
                if left <= 0:
                    if newest is not None and self.alive:
                        # PipeWire ScreenCast only emits frames on screen damage: while the
                        # helper and GStreamer pipeline are still alive, the screen is simply
                        # unchanged, so reuse the latest frame instead of tearing down the stream.
                        return newest
                    raise PortalUnavailable("the portal stream produced no new frames")
                self._cond.wait(min(left, 0.1))

    def send_command(self, payload: dict[str, Any], *, timeout: float = 8.0) -> None:
        """Send one RemoteDesktop input command over stdin and wait for its JSON reply."""
        with self._cmd_lock:
            proc = self._proc
            rfd = self._reply_rfd
            if proc is None or proc.stdin is None or rfd is None or not self.alive:
                raise PortalUnavailable("portal RemoteDesktop helper is not running")
            self._cmd_seq += 1
            cmd_id = self._cmd_seq
            wire = dict(payload)
            wire["id"] = cmd_id
            raw = (json.dumps(wire) + "\n").encode("utf-8")
            try:
                proc.stdin.write(raw)
                proc.stdin.flush()
            except OSError as exc:
                raise PortalUnavailable(f"portal input command write failed: {exc}") from None

            deadline = time.monotonic() + max(0.2, timeout)
            while True:
                while b"\n" in self._reply_buf:
                    line, self._reply_buf = self._reply_buf.split(b"\n", 1)
                    try:
                        reply = json.loads(line.decode("utf-8", "replace"))
                    except json.JSONDecodeError:
                        continue
                    if reply.get("id") != cmd_id:
                        continue
                    if reply.get("ok") is True:
                        return
                    raise RuntimeError(str(reply.get("error") or "portal RemoteDesktop command failed"))
                left = deadline - time.monotonic()
                if left <= 0:
                    raise RuntimeError("portal RemoteDesktop command timed out")
                try:
                    ready, _, _ = select.select([rfd], [], [], min(left, 0.25))
                except (OSError, ValueError) as exc:
                    raise PortalUnavailable(f"portal input reply wait failed: {exc}") from None
                if not ready:
                    if not self.alive:
                        raise PortalUnavailable("portal helper exited while executing input command")
                    continue
                try:
                    chunk = os.read(rfd, 4096)
                except (OSError, ValueError) as exc:
                    raise PortalUnavailable(f"portal input reply read failed: {exc}") from None
                if not chunk:
                    raise PortalUnavailable("portal input reply channel closed")
                self._reply_buf += chunk

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()
        proc = self._proc
        if proc is not None:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except Exception:  # noqa: BLE001 - best effort shutdown
                pass
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
        with self._cmd_lock:
            rfd = self._reply_rfd
            self._reply_rfd = None
            if rfd is not None:
                try:
                    os.close(rfd)
                except OSError:
                    pass


def _has_pipewiresrc() -> bool:
    global _pipewiresrc_cache
    if _pipewiresrc_cache is None:
        inspect = shutil.which("gst-inspect-1.0")
        if inspect is None:
            _pipewiresrc_cache = shutil.which("gst-launch-1.0") is not None
        else:
            try:
                res = subprocess.run([inspect, "pipewiresrc"], capture_output=True, timeout=10)
                _pipewiresrc_cache = res.returncode == 0
            except Exception:  # noqa: BLE001
                _pipewiresrc_cache = False
    return _pipewiresrc_cache


def _portal_python() -> str | None:
    """Locate a Python that can talk to the portal (the venv itself has no PyGObject)."""
    if "python" in _python_cache:
        return _python_cache["python"]
    probe = "import gi; gi.require_version('Gio', '2.0'); from gi.repository import Gio"
    candidates = [os.environ.get(PYTHON_ENV, "").strip(), "/usr/bin/python3", shutil.which("python3") or ""]
    resolved: str | None = None
    seen: set[str] = set()
    for candidate in candidates:
        if not candidate or candidate in seen or not os.path.exists(candidate):
            continue
        seen.add(candidate)
        try:
            res = subprocess.run([candidate, "-c", probe], capture_output=True, timeout=15)
        except Exception:  # noqa: BLE001
            continue
        if res.returncode == 0:
            resolved = candidate
            break
    _python_cache["python"] = resolved
    return resolved


def portal_unavailable_reason() -> str | None:
    """Return why portal capture cannot be used here, or ``None`` when it should work."""
    if not sys.platform.startswith("linux"):
        return "not a Linux desktop"
    from .linux_executor import detect_linux_session_type

    if detect_linux_session_type() != "wayland":
        return "the desktop session is not Wayland"
    desktop = (os.environ.get("XDG_CURRENT_DESKTOP") or "").lower()
    if "gnome" not in desktop:
        return f"XDG_CURRENT_DESKTOP={desktop or 'unset'} is not GNOME"
    if not shutil.which("gst-launch-1.0"):
        return "gst-launch-1.0 is missing (install gstreamer1.0-tools)"
    if not _has_pipewiresrc():
        return "the GStreamer plug-in pipewiresrc is missing (install gstreamer1.0-pipewire)"
    if _portal_python() is None:
        return "no Python interpreter with PyGObject (gi) bindings was found"
    return None


def portal_remote_desktop_available() -> bool:
    """Non-interactive probe for `org.freedesktop.portal.RemoteDesktop` on Wayland."""
    global _remotedesktop_probe_cache
    if portal_unavailable_reason() is not None:
        return False
    if _backend is not None and _backend.alive:
        return bool(_backend.devices & (DEVICE_KEYBOARD | DEVICE_POINTER))
    if _remotedesktop_probe_cache is not None:
        return _remotedesktop_probe_cache
    python = _portal_python()
    if python is None:
        _remotedesktop_probe_cache = False
        return False
    probe = (
        "import gi; gi.require_version('Gio','2.0'); from gi.repository import Gio, GLib; "
        "c = Gio.bus_get_sync(Gio.BusType.SESSION, None); "
        "r = c.call_sync('org.freedesktop.portal.Desktop','/org/freedesktop/portal/desktop',"
        "'org.freedesktop.DBus.Properties','Get',"
        "GLib.Variant('(ss)',('org.freedesktop.portal.RemoteDesktop','AvailableDeviceTypes')),"
        "GLib.VariantType.new('(v)'),Gio.DBusCallFlags.NONE,3000,None); "
        "raise SystemExit(0 if (int(r.unpack()[0]) & 3) else 1)"
    )
    try:
        res = subprocess.run([python, "-c", probe], capture_output=True, timeout=5)
        _remotedesktop_probe_cache = res.returncode == 0
    except Exception:  # noqa: BLE001
        _remotedesktop_probe_cache = False
    return _remotedesktop_probe_cache


def portal_stream_bounds() -> tuple[int, int, int, int] | None:
    """Return `(0, 0, stream_w, stream_h)` for the active RemoteDesktop/ScreenCast stream, if known."""
    backend = _backend
    if backend is not None and backend.alive and backend.stream_width > 0 and backend.stream_height > 0:
        return (0, 0, backend.stream_width, backend.stream_height)
    return None


def _warn_once(reason: str) -> None:
    if reason in _warned:
        return
    _warned.add(reason)
    print(f"[portal-screencast] falling back to the screenshot chain: {reason}", file=sys.stderr, flush=True)


def _ensure_stream_locked() -> tuple[_PortalStream, bool]:
    """Caller must hold `_lock`."""
    global _atexit_done, _backend, _disabled_reason
    if _shutdown:
        raise PortalUnavailable("screen capture is shutting down")
    if _disabled_reason is not None:
        raise PortalUnavailable(_disabled_reason)
    if _backend is not None and _backend.alive:
        return _backend, True
    if _backend is not None:
        _backend.close()
        _backend = None
    python = _portal_python()
    if python is None:  # pragma: no cover - portal_unavailable_reason covered it
        raise PortalUnavailable("no Python interpreter with PyGObject (gi) bindings was found")
    stream = _PortalStream(python)
    try:
        stream.start()
    except _HelperAbort as exc:
        stream.close()
        if exc.code == EXIT_CANCELLED:
            _disabled_reason = "the screen-sharing dialog was cancelled; restart MiniSkydive to use the portal again"
        _warn_once(str(exc))
        raise PortalUnavailable(str(exc)) from None
    except PortalUnavailable as exc:
        stream.close()
        _warn_once(str(exc))
        raise
    except BaseException:
        stream.close()
        raise
    _backend = stream
    if not _atexit_done:
        atexit.register(shutdown_portal_screencast)
        _atexit_done = True
    return stream, False


def capture_screen_via_portal(*, max_edge: int = 1280, jpeg_quality: int = 65, seq: int = 0) -> ScreenFrame:
    """Grab the newest frame from the long-lived portal stream, re-encoded like other captures."""
    global _backend
    reason = portal_unavailable_reason()
    if reason is not None:
        _warn_once(reason)
        raise PortalUnavailable(reason)

    for attempt in range(2):
        with _lock:
            stream, reused = _ensure_stream_locked()
        try:
            _, jpeg = stream.next_frame(timeout=FRAME_WAIT_S)
            break
        except PortalUnavailable as exc:
            with _lock:
                if _backend is stream:
                    _backend = None
                can_retry = reused and attempt == 0 and not _shutdown and _disabled_reason is None
            stream.close()
            if can_retry:
                # A previously healthy session may close across lock/unlock or PipeWire reload;
                # transparently reconnect once via the persisted restore token before falling back.
                continue
            _warn_once(str(exc))
            raise

    from PIL import Image

    from .linux_executor import _encode_pil_to_frame

    try:
        with Image.open(io.BytesIO(jpeg)) as im:
            return _encode_pil_to_frame(im, max_edge=max_edge, jpeg_quality=jpeg_quality, seq=seq)
    except Exception as exc:  # noqa: BLE001
        raise PortalUnavailable(f"portal frame could not be decoded: {exc}") from None


def portal_send_input(
    payload: dict[str, Any],
    *,
    need_pointer: bool = False,
    need_keyboard: bool = False,
    timeout: float = 10.0,
) -> bool:
    """Inject pointer/scroll/keyboard events via the active RemoteDesktop portal session.

    Returns ``True`` if executed via the portal, ``False`` if the portal or requested device
    access is unavailable (so callers can fall back to `ydotool` / `wtype`). Raises
    ``RuntimeError`` if the portal session accepted the command and explicitly rejected it.
    """
    if portal_unavailable_reason() is not None:
        return False
    with _lock:
        try:
            stream, _ = _ensure_stream_locked()
        except PortalUnavailable:
            return False
        if need_pointer and not stream.has_pointer:
            return False
        if need_keyboard and not stream.has_keyboard:
            return False
    try:
        stream.send_command(payload, timeout=timeout)
        return True
    except PortalUnavailable:
        return False


def shutdown_portal_screencast() -> None:
    """Close the portal session and stop the GStreamer reader (safe to call repeatedly)."""
    global _backend, _shutdown
    _shutdown = True
    with _lock:
        if _backend is not None:
            _backend.close()
            _backend = None
