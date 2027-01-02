"""Internal helper: hold one XDG Desktop Portal ScreenCast session open for PipeWire capture.

Spawned with a Python interpreter providing PyGObject (`/usr/bin/python3` on GNOME desktops,
since the app venv has no `gi`). The portal binds a session to the D-Bus connection that
created it, so the handshake, session handle, and GStreamer PipeWire reader live in one
long-lived process.

stdout protocol::

    PORTAL_OK node=<pipewire-node-id> width=<stream-w> height=<stream-h>\n
    <raw concatenated JPEG frames>

On failure a single ``PORTAL_ERROR <code> <message>\n`` line is written and the process exits
with that code (3 = PyGObject missing, 4 = portal call failed, 5 = no stream / GStreamer died,
6 = the user cancelled the sharing dialog).
"""
from __future__ import annotations

import math
import os
import select
import signal
import subprocess
import sys
import threading
import time
from collections import deque

PORTAL_BUS = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
SCREENCAST_IFACE = "org.freedesktop.portal.ScreenCast"
REQUEST_IFACE = "org.freedesktop.portal.Request"
SESSION_IFACE = "org.freedesktop.portal.Session"

EXIT_NO_GI = 3
EXIT_PORTAL = 4
EXIT_STREAM = 5
EXIT_CANCELLED = 6

START_TIMEOUT_ENV = "MINISKYDIVE_PORTAL_START_TIMEOUT"
CAPTURE_FPS = 4
JPEG_QUALITY = 80


class _Abort(RuntimeError):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def _write_all(fd: int, data: bytes) -> None:
    """Write every byte to a raw POSIX fd, looping across partial pipe writes."""
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("short write returned 0 bytes")
        view = view[written:]


def _emit_error(code: int, message: str, *, write_stdout: bool = True) -> None:
    text = (message or "unknown error").strip()
    sys.stderr.write(text + "\n")
    sys.stderr.flush()
    if not write_stdout:
        return
    first = text.splitlines()[0][:400] if text else "unknown error"
    try:
        _write_all(1, f"PORTAL_ERROR {code} {first}\n".encode("utf-8", "replace"))
    except OSError:
        pass


def _close_session(conn, Gio, session: str) -> None:
    if conn is None or not session:
        return
    try:
        conn.call_sync(PORTAL_BUS, session, SESSION_IFACE, "Close", None, None, Gio.DBusCallFlags.NONE, 3000, None)
    except Exception:  # noqa: BLE001 - best effort cleanup
        pass


def _call_request(conn, GLib, Gio, method: str, params, token: str, timeout_s: float) -> dict:
    """Call one ScreenCast Request method and block until its ``Request.Response`` signal arrives."""
    state: dict = {}

    def on_response(_conn, _sender, path, _iface, _signal, parameters) -> None:
        if str(path).rsplit("/", 1)[-1] != token or "code" in state:
            return
        code, results = parameters.unpack()
        state["code"] = int(code)
        state["results"] = results or {}

    sub = conn.signal_subscribe(
        PORTAL_BUS, REQUEST_IFACE, "Response", None, None, Gio.DBusSignalFlags.NONE, on_response
    )
    try:
        reply = conn.call_sync(
            PORTAL_BUS,
            PORTAL_PATH,
            SCREENCAST_IFACE,
            method,
            params,
            GLib.VariantType.new("(o)"),
            Gio.DBusCallFlags.NONE,
            int(max(timeout_s, 1.0) * 1000),
            None,
        )
        request_path = reply.unpack()[0]
        ctx = GLib.MainContext.default()
        deadline = time.monotonic() + timeout_s
        while "code" not in state:
            ctx.iteration(False)
            if time.monotonic() > deadline:
                raise _Abort(EXIT_PORTAL, f"{method}: no response for {request_path} within {timeout_s:.0f}s")
            time.sleep(0.005)
    finally:
        conn.signal_unsubscribe(sub)

    code = state.get("code")
    if code == 1:
        raise _Abort(EXIT_CANCELLED, f"{method}: the screen-sharing dialog was cancelled")
    if code != 0:
        raise _Abort(EXIT_PORTAL, f"{method}: portal response code {code}")
    return state["results"]


def _extract_stream_info(results: dict) -> tuple[int, int, int]:
    streams = results.get("streams") or []
    if not streams:
        raise _Abort(EXIT_STREAM, "Start returned no streams")
    node = int(streams[0][0])
    props = streams[0][1] if len(streams[0]) > 1 and isinstance(streams[0][1], dict) else {}
    size = props.get("size")
    stream_w, stream_h = 0, 0
    if isinstance(size, (tuple, list)) and len(size) == 2:
        try:
            stream_w, stream_h = int(size[0]), int(size[1])
        except (TypeError, ValueError):
            stream_w, stream_h = 0, 0
    return node, stream_w, stream_h


def _open_session(conn, GLib, Gio) -> tuple[str, int, int, int]:
    """Open an XDG ScreenCast session and return `(session_handle, node_id, stream_w, stream_h)`."""
    base = f"miniskydive_{os.getpid()}_{int(time.monotonic() * 1000) % 100000}"
    create_token = f"{base}_create"
    create_opts = {
        "handle_token": GLib.Variant("s", create_token),
        "session_handle_token": GLib.Variant("s", f"{base}_session"),
    }
    results = _call_request(conn, GLib, Gio, "CreateSession", GLib.Variant("(a{sv})", (create_opts,)), create_token, 10.0)
    session = str(results.get("session_handle") or "")
    if not session:
        raise _Abort(EXIT_PORTAL, "CreateSession returned no session handle")

    try:
        select_token = f"{base}_select"
        select_opts = {
            "handle_token": GLib.Variant("s", select_token),
            "types": GLib.Variant("u", 1),  # MONITOR
            "multiple": GLib.Variant("b", False),
            "cursor_mode": GLib.Variant("u", 1),  # embedded in the frame
        }
        _call_request(conn, GLib, Gio, "SelectSources", GLib.Variant("(oa{sv})", (session, select_opts)), select_token, 20.0)

        start_token = f"{base}_start"
        try:
            raw_timeout = float(os.environ.get(START_TIMEOUT_ENV, "180"))
            timeout = max(1.0, min(3600.0, raw_timeout)) if math.isfinite(raw_timeout) else 180.0
        except ValueError:
            timeout = 180.0
        sys.stderr.write("waiting for the GNOME screen-sharing dialog to be approved\n")
        sys.stderr.flush()
        start_params = GLib.Variant("(osa{sv})", (session, "", {"handle_token": GLib.Variant("s", start_token)}))
        results = _call_request(conn, GLib, Gio, "Start", start_params, start_token, timeout)
        node, stream_w, stream_h = _extract_stream_info(results)
        return session, node, stream_w, stream_h
    except BaseException:
        _close_session(conn, Gio, session)
        raise


def _pipewire_fd(conn, GLib, Gio, session: str) -> int | None:
    """Ask the portal for its PipeWire socket; falls back to the default daemon socket."""
    try:
        reply, out_fds = conn.call_with_unix_fd_list_sync(
            PORTAL_BUS,
            PORTAL_PATH,
            SCREENCAST_IFACE,
            "OpenPipeWireRemote",
            GLib.Variant("(oa{sv})", (session, {})),
            GLib.VariantType.new("(h)"),
            Gio.DBusCallFlags.NONE,
            10000,
            Gio.UnixFDList.new(),
            None,
        )
        fd = int(out_fds.get(int(reply.unpack()[0])))
        os.set_inheritable(fd, True)
        return fd
    except Exception as exc:  # noqa: BLE001 - the portal fd is optional
        sys.stderr.write(f"OpenPipeWireRemote unavailable, using the default socket: {exc}\n")
        sys.stderr.flush()
        return None


def _start_gst(node: int, fd: int | None) -> subprocess.Popen:
    args = ["gst-launch-1.0", "-q", "pipewiresrc", f"path={node}"]
    pass_fds: tuple[int, ...] = ()
    if fd is not None:
        args.append(f"fd={fd}")
        pass_fds = (fd,)
    args += [
        "do-timestamp=true", "!",
        "videorate", "!", f"video/x-raw,framerate={CAPTURE_FPS}/1", "!",
        "videoconvert", "!", "jpegenc", f"quality={JPEG_QUALITY}", "!",
        "fdsink", "fd=1",
    ]
    return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=pass_fds)


def main() -> int:
    try:
        import gi

        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib
    except Exception as exc:  # noqa: BLE001
        _emit_error(EXIT_NO_GI, f"PyGObject (gi) unavailable: {exc}")
        return EXIT_NO_GI

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    conn = None
    session = ""
    header_sent = False
    proc: subprocess.Popen | None = None
    stderr_tail: deque[str] = deque(maxlen=20)
    try:
        conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        session, node, stream_w, stream_h = _open_session(conn, GLib, Gio)
        pipewire_fd = _pipewire_fd(conn, GLib, Gio, session)
        try:
            proc = _start_gst(node, pipewire_fd)
        finally:
            if pipewire_fd is not None:
                os.close(pipewire_fd)
        _write_all(1, f"PORTAL_OK node={node} width={stream_w} height={stream_h}\n".encode())
        header_sent = True

        def _drain_stderr(fd: int) -> None:
            pending = b""
            while True:
                try:
                    chunk = os.read(fd, 4096)
                except OSError:
                    return
                if not chunk:
                    return
                pending += chunk
                *lines, pending = pending.split(b"\n")
                for line in lines:
                    stderr_tail.append(line.decode("utf-8", "replace").rstrip())

        def _forward_stdout(fd: int) -> None:
            while True:
                try:
                    chunk = os.read(fd, 65536)
                except OSError:
                    return
                if not chunk:
                    return
                try:
                    _write_all(1, chunk)
                except OSError:
                    stop.set()
                    return

        for fd, target in ((proc.stderr.fileno(), _drain_stderr), (proc.stdout.fileno(), _forward_stdout)):
            threading.Thread(target=target, args=(fd,), daemon=True).start()

        while not stop.is_set() and proc.poll() is None:
            try:
                readable, _, _ = select.select([0], [], [], 0.25)
                if readable and not os.read(0, 1024):
                    break
            except OSError:
                break
        if proc.poll() not in (None, 0) and not stop.is_set():
            detail = stderr_tail[-1] if stderr_tail else f"exit code {proc.returncode}"
            raise _Abort(EXIT_STREAM, f"gst-launch-1.0 failed: {detail}")
        return 0
    except _Abort as exc:
        _emit_error(exc.code, str(exc), write_stdout=not header_sent)
        return exc.code
    except Exception as exc:  # noqa: BLE001
        _emit_error(EXIT_PORTAL, f"portal screencast failed: {exc}", write_stdout=not header_sent)
        return EXIT_PORTAL
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    pass
        _close_session(conn, Gio, session)


if __name__ == "__main__":
    sys.exit(main())
