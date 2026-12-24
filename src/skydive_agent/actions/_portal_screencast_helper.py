"""Internal helper: hold one XDG Desktop Portal session open for ScreenCast + RemoteDesktop.

`portal_screencast.py` spawns this file with a Python interpreter that provides PyGObject
(`/usr/bin/python3` on GNOME desktops, since the app venv has no `gi`). The portal binds a
session to the D-Bus connection that created it, so the handshake, the session handle,
input injection (`org.freedesktop.portal.RemoteDesktop`), and the GStreamer PipeWire reader
all live in one long-lived process.

stdout protocol::

    PORTAL_OK node=<pipewire-node-id> width=<stream-w> height=<stream-h> devices=<bitmask>\n
    <raw concatenated JPEG frames>

stdin / reply-fd protocol (optional, when `MINISKYDIVE_PORTAL_REPLY_FD` is inherited)::

    stdin line:    {"id": 1, "op": "pointer_ops"|"press_keys"|"type_keysyms", ...}\n
    reply_fd line: {"id": 1, "ok": true}\n  or  {"id": 1, "ok": false, "error": "..."}\n

On failure a single ``PORTAL_ERROR <code> <message>\n`` line is written and the process exits
with that code (3 = PyGObject missing, 4 = portal call failed, 5 = no stream / GStreamer died,
6 = the user cancelled the sharing dialog).
"""
from __future__ import annotations

import json
import os
import select
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

PORTAL_BUS = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
SCREENCAST_IFACE = "org.freedesktop.portal.ScreenCast"
REMOTEDESKTOP_IFACE = "org.freedesktop.portal.RemoteDesktop"
DBUS_PROPS_IFACE = "org.freedesktop.DBus.Properties"
REQUEST_IFACE = "org.freedesktop.portal.Request"
SESSION_IFACE = "org.freedesktop.portal.Session"

DEVICE_KEYBOARD = 1
DEVICE_POINTER = 2
DEVICE_INPUT_MASK = DEVICE_KEYBOARD | DEVICE_POINTER

# Linux input-event-codes.h pointer button codes for RemoteDesktop.NotifyPointerButton
BTN_LEFT = 0x110
BTN_RIGHT = 0x111
BTN_MIDDLE = 0x112

EXIT_NO_GI = 3
EXIT_PORTAL = 4
EXIT_STREAM = 5
EXIT_CANCELLED = 6

CAPTURE_FPS = 4
KEEPALIVE_MS = 500
JPEG_QUALITY = 80
START_TIMEOUT_ENV = "MINISKYDIVE_PORTAL_TIMEOUT"
REPLY_FD_ENV = "MINISKYDIVE_PORTAL_REPLY_FD"
SCREENCAST_ONLY_ENV = "MINISKYDIVE_PORTAL_SCREENCAST_ONLY"


def _cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return Path(base) / "miniskydive"


def _restore_token_path(*, remote_desktop: bool = False) -> Path:
    name = "portal_remotedesktop_token" if remote_desktop else "portal_screencast_token"
    return _cache_dir() / name


def _load_restore_token(*, remote_desktop: bool = False) -> str:
    """Return the token GNOME handed out last time, so the sharing dialog can be skipped."""
    try:
        return _restore_token_path(remote_desktop=remote_desktop).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _save_restore_token(token: str, *, remote_desktop: bool = False) -> None:
    if not token:
        return
    path = _restore_token_path(remote_desktop=remote_desktop)
    tmp = path.with_suffix(".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(token + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        sys.stderr.write(f"could not persist the portal restore token: {exc}\n")
        sys.stderr.flush()


def _clear_restore_token(*, remote_desktop: bool = False) -> None:
    try:
        _restore_token_path(remote_desktop=remote_desktop).unlink(missing_ok=True)
    except OSError:
        pass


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


def _emit_error(code: int, message: str) -> None:
    text = (message or "unknown error").strip()
    sys.stderr.write(text + "\n")
    sys.stderr.flush()
    first = text.splitlines()[0][:400] if text else "unknown error"
    try:
        _write_all(1, f"PORTAL_ERROR {code} {first}\n".encode("utf-8", "replace"))
    except OSError:
        pass


def _call_request(
    conn,
    GLib,
    Gio,
    iface: str,
    method: str,
    params,
    token: str,
    timeout_s: float,
) -> dict:
    """Call one portal Request method and block until its ``Request.Response`` signal arrives."""
    state: dict = {}

    def on_response(_conn, _sender, path, _iface, _signal, parameters) -> None:
        if token not in str(path) or "code" in state:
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
            iface,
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


def _remotedesktop_available(conn, GLib, Gio) -> bool:
    if os.environ.get(SCREENCAST_ONLY_ENV, "").strip() in ("1", "true", "yes"):
        return False
    try:
        reply = conn.call_sync(
            PORTAL_BUS,
            PORTAL_PATH,
            DBUS_PROPS_IFACE,
            "Get",
            GLib.Variant("(ss)", (REMOTEDESKTOP_IFACE, "AvailableDeviceTypes")),
            GLib.VariantType.new("(v)"),
            Gio.DBusCallFlags.NONE,
            3000,
            None,
        )
        avail = int(reply.unpack()[0])
        return bool(avail & DEVICE_INPUT_MASK)
    except Exception:  # noqa: BLE001
        return False


def _open_remotedesktop_session(
    conn,
    GLib,
    Gio,
    *,
    restore: bool = True,
) -> tuple[str, int, int, int, int]:
    """Open a combined RemoteDesktop + ScreenCast session (input + PipeWire video in one dialog)."""
    base = f"miniskydive_rd_{os.getpid()}_{int(time.monotonic() * 1000) % 100000}"
    create_token = f"{base}_create"
    results = _call_request(
        conn,
        GLib,
        Gio,
        REMOTEDESKTOP_IFACE,
        "CreateSession",
        GLib.Variant(
            "(a{sv})",
            (
                {
                    "handle_token": GLib.Variant("s", create_token),
                    "session_handle_token": GLib.Variant("s", f"{base}_session"),
                },
            ),
        ),
        create_token,
        10.0,
    )
    session = str(results.get("session_handle") or "")
    if not session:
        raise _Abort(EXIT_PORTAL, "RemoteDesktop.CreateSession returned no session handle")

    devices_token = f"{base}_devices"
    dev_options = {
        "handle_token": GLib.Variant("s", devices_token),
        "types": GLib.Variant("u", DEVICE_INPUT_MASK),  # KEYBOARD | POINTER
        "persist_mode": GLib.Variant("u", 2),  # keep the grant across app restarts
    }
    restore_token = _load_restore_token(remote_desktop=True) if restore else ""
    if restore_token:
        dev_options["restore_token"] = GLib.Variant("s", restore_token)
    _call_request(
        conn,
        GLib,
        Gio,
        REMOTEDESKTOP_IFACE,
        "SelectDevices",
        GLib.Variant("(oa{sv})", (session, dev_options)),
        devices_token,
        20.0,
    )

    select_token = f"{base}_select"
    # Per XDG Portal spec, persistence for a combined RemoteDesktop+ScreenCast session is
    # configured on RemoteDesktop.SelectDevices rather than ScreenCast.SelectSources.
    select_options = {
        "handle_token": GLib.Variant("s", select_token),
        "types": GLib.Variant("u", 1),  # MONITOR
        "multiple": GLib.Variant("b", False),
        "cursor_mode": GLib.Variant("u", 1),  # embedded in the frame
    }
    _call_request(
        conn,
        GLib,
        Gio,
        SCREENCAST_IFACE,
        "SelectSources",
        GLib.Variant("(oa{sv})", (session, select_options)),
        select_token,
        20.0,
    )

    start_token = f"{base}_start"
    try:
        timeout = float(os.environ.get(START_TIMEOUT_ENV, "180"))
    except ValueError:
        timeout = 180.0
    if restore_token:
        sys.stderr.write("restoring the previous screen-sharing and input permission\n")
    else:
        sys.stderr.write("waiting for the GNOME remote desktop & screen-sharing dialog to be approved\n")
    sys.stderr.flush()
    results = _call_request(
        conn,
        GLib,
        Gio,
        REMOTEDESKTOP_IFACE,
        "Start",
        GLib.Variant("(osa{sv})", (session, "", {"handle_token": GLib.Variant("s", start_token)})),
        start_token,
        timeout,
    )
    token = str(results.get("restore_token") or "")
    _save_restore_token(token, remote_desktop=True)
    devices = int(results.get("devices") or 0)
    sys.stderr.write(
        f"remote desktop permission persisted for the next run (devices={devices})\n"
        if token
        else f"remote desktop started without restore token (devices={devices})\n"
    )
    sys.stderr.flush()
    node, stream_w, stream_h = _extract_stream_info(results)
    return session, node, stream_w, stream_h, devices


def _open_session(conn, GLib, Gio, *, restore: bool = True) -> tuple[str, int, int, int, int]:
    """Open a ScreenCast-only session when RemoteDesktop is unavailable."""
    base = f"miniskydive_{os.getpid()}_{int(time.monotonic() * 1000) % 100000}"
    create_token = f"{base}_create"
    results = _call_request(
        conn,
        GLib,
        Gio,
        SCREENCAST_IFACE,
        "CreateSession",
        GLib.Variant(
            "(a{sv})",
            (
                {
                    "handle_token": GLib.Variant("s", create_token),
                    "session_handle_token": GLib.Variant("s", f"{base}_session"),
                },
            ),
        ),
        create_token,
        10.0,
    )
    session = str(results.get("session_handle") or "")
    if not session:
        raise _Abort(EXIT_PORTAL, "CreateSession returned no session handle")

    select_token = f"{base}_select"
    select_options = {
        "handle_token": GLib.Variant("s", select_token),
        "types": GLib.Variant("u", 1),  # MONITOR
        "multiple": GLib.Variant("b", False),
        "cursor_mode": GLib.Variant("u", 1),  # embedded in the frame
        "persist_mode": GLib.Variant("u", 2),  # keep the grant across app restarts
    }
    restore_token = _load_restore_token(remote_desktop=False) if restore else ""
    if restore_token:
        select_options["restore_token"] = GLib.Variant("s", restore_token)
    _call_request(
        conn,
        GLib,
        Gio,
        SCREENCAST_IFACE,
        "SelectSources",
        GLib.Variant("(oa{sv})", (session, select_options)),
        select_token,
        20.0,
    )

    start_token = f"{base}_start"
    try:
        timeout = float(os.environ.get(START_TIMEOUT_ENV, "180"))
    except ValueError:
        timeout = 180.0
    if restore_token:
        sys.stderr.write("restoring the previous screen-sharing permission\n")
    else:
        sys.stderr.write("waiting for the GNOME screen-sharing dialog to be approved\n")
    sys.stderr.flush()
    results = _call_request(
        conn,
        GLib,
        Gio,
        SCREENCAST_IFACE,
        "Start",
        GLib.Variant("(osa{sv})", (session, "", {"handle_token": GLib.Variant("s", start_token)})),
        start_token,
        timeout,
    )
    token = str(results.get("restore_token") or "")
    _save_restore_token(token, remote_desktop=False)
    sys.stderr.write("screencast permission persisted for the next run\n" if token else "no restore token was issued\n")
    sys.stderr.flush()
    node, stream_w, stream_h = _extract_stream_info(results)
    return session, node, stream_w, stream_h, 0


def _pipewire_fd(conn, GLib, Gio, session: str) -> int | None:
    """Ask the portal for its PipeWire socket; falls back to the default daemon socket."""
    try:
        fd_list = Gio.UnixFDList.new()
        reply, out_fds = conn.call_with_unix_fd_list_sync(
            PORTAL_BUS,
            PORTAL_PATH,
            SCREENCAST_IFACE,
            "OpenPipeWireRemote",
            GLib.Variant("(oa{sv})", (session, {})),
            GLib.VariantType.new("(h)"),
            Gio.DBusCallFlags.NONE,
            10000,
            fd_list,
            None,
        )
        index = int(reply.unpack()[0])
        fd = int(out_fds.get(index))
        os.set_inheritable(fd, True)
        return fd
    except Exception as exc:  # noqa: BLE001 - the portal fd is optional
        sys.stderr.write(f"OpenPipeWireRemote unavailable, using the default socket: {exc}\n")
        sys.stderr.flush()
        return None


def _pipewiresrc_supports_keepalive() -> bool:
    try:
        res = subprocess.run(
            ["gst-inspect-1.0", "pipewiresrc"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return res.returncode == 0 and "keepalive-time" in res.stdout
    except Exception:  # noqa: BLE001
        return False


def _start_gst(node: int, fd: int | None) -> subprocess.Popen:
    args = ["gst-launch-1.0", "-q", "pipewiresrc", f"path={node}"]
    pass_fds: tuple[int, ...] = ()
    if fd is not None:
        args.append(f"fd={fd}")
        pass_fds = (fd,)
    args.append("do-timestamp=true")
    if _pipewiresrc_supports_keepalive():
        # Mutter ScreenCast is damage-driven: resend the latest buffer periodically while static.
        args.append(f"keepalive-time={KEEPALIVE_MS}")
    args += [
        "!",
        "videorate",
        "!",
        f"video/x-raw,framerate={CAPTURE_FPS}/1",
        "!",
        "videoconvert",
        "!",
        "jpegenc",
        f"quality={JPEG_QUALITY}",
        "!",
        "fdsink",
        "fd=1",
    ]
    return subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        pass_fds=pass_fds,
    )


def _btn_num_to_evdev(btn: int) -> int:
    if btn == 3:
        return BTN_RIGHT
    if btn == 2:
        return BTN_MIDDLE
    return BTN_LEFT


def _notify_rd(conn, Gio, method: str, params) -> None:
    conn.call_sync(
        PORTAL_BUS,
        PORTAL_PATH,
        REMOTEDESKTOP_IFACE,
        method,
        params,
        None,
        Gio.DBusCallFlags.NONE,
        5000,
        None,
    )


def _handle_input_command(conn, GLib, Gio, session: str, node: int, devices: int, cmd: dict) -> None:
    op = str(cmd.get("op") or "")
    if op == "pointer_ops":
        if not (devices & DEVICE_POINTER):
            raise RuntimeError("RemoteDesktop pointer access was not granted")
        for item in cmd.get("ops") or []:
            kind = str(item[0])
            a, b = item[1], item[2]
            if kind in ("move", "move_fast"):
                _notify_rd(
                    conn,
                    Gio,
                    "NotifyPointerMotionAbsolute",
                    GLib.Variant("(oa{sv}udd)", (session, {}, int(node), float(a), float(b))),
                )
                if kind == "move_fast":
                    time.sleep(0.005)
            elif kind == "click":
                code = _btn_num_to_evdev(int(a))
                count = max(1, int(b))
                for idx in range(count):
                    _notify_rd(conn, Gio, "NotifyPointerButton", GLib.Variant("(oa{sv}iu)", (session, {}, code, 1)))
                    time.sleep(0.015)
                    _notify_rd(conn, Gio, "NotifyPointerButton", GLib.Variant("(oa{sv}iu)", (session, {}, code, 0)))
                    if idx + 1 < count:
                        time.sleep(0.045)
            elif kind == "down":
                code = _btn_num_to_evdev(int(a))
                _notify_rd(conn, Gio, "NotifyPointerButton", GLib.Variant("(oa{sv}iu)", (session, {}, code, 1)))
                time.sleep(0.012)
            elif kind == "up":
                code = _btn_num_to_evdev(int(a))
                _notify_rd(conn, Gio, "NotifyPointerButton", GLib.Variant("(oa{sv}iu)", (session, {}, code, 0)))
                time.sleep(0.012)
            elif kind == "scroll":
                dx_ticks, dy_ticks = int(a), int(b)
                if dy_ticks != 0:
                    _notify_rd(
                        conn,
                        Gio,
                        "NotifyPointerAxisDiscrete",
                        GLib.Variant("(oa{sv}ui)", (session, {}, 0, dy_ticks)),
                    )
                if dx_ticks != 0:
                    _notify_rd(
                        conn,
                        Gio,
                        "NotifyPointerAxisDiscrete",
                        GLib.Variant("(oa{sv}ui)", (session, {}, 1, dx_ticks)),
                    )
        return

    if op == "press_keys":
        if not (devices & DEVICE_KEYBOARD):
            raise RuntimeError("RemoteDesktop keyboard access was not granted")
        keycodes = [int(k) for k in (cmd.get("keycodes") or [])]
        keysyms = [int(k) for k in (cmd.get("keysyms") or [])]
        if keycodes:
            for kc in keycodes:
                _notify_rd(conn, Gio, "NotifyKeyboardKeycode", GLib.Variant("(oa{sv}iu)", (session, {}, kc, 1)))
            time.sleep(0.015)
            for kc in reversed(keycodes):
                _notify_rd(conn, Gio, "NotifyKeyboardKeycode", GLib.Variant("(oa{sv}iu)", (session, {}, kc, 0)))
            return
        if keysyms:
            for ks in keysyms:
                _notify_rd(conn, Gio, "NotifyKeyboardKeysym", GLib.Variant("(oa{sv}iu)", (session, {}, ks, 1)))
            time.sleep(0.015)
            for ks in reversed(keysyms):
                _notify_rd(conn, Gio, "NotifyKeyboardKeysym", GLib.Variant("(oa{sv}iu)", (session, {}, ks, 0)))
            return
        return

    if op == "type_keysyms":
        if not (devices & DEVICE_KEYBOARD):
            raise RuntimeError("RemoteDesktop keyboard access was not granted")
        for ks in cmd.get("keysyms") or []:
            val = int(ks)
            _notify_rd(conn, Gio, "NotifyKeyboardKeysym", GLib.Variant("(oa{sv}iu)", (session, {}, val, 1)))
            _notify_rd(conn, Gio, "NotifyKeyboardKeysym", GLib.Variant("(oa{sv}iu)", (session, {}, val, 0)))
            time.sleep(0.008)
        return

    raise RuntimeError(f"unsupported portal input op: {op!r}")


def _write_reply(reply_fd: int | None, payload: dict) -> None:
    if reply_fd is None:
        return
    try:
        _write_all(reply_fd, (json.dumps(payload) + "\n").encode("utf-8"))
    except OSError:
        pass


def _open_best_session(conn, GLib, Gio) -> tuple[str, int, int, int, int]:
    if _remotedesktop_available(conn, GLib, Gio):
        try:
            try:
                return _open_remotedesktop_session(conn, GLib, Gio, restore=True)
            except _Abort as exc:
                if exc.code != EXIT_PORTAL or not _load_restore_token(remote_desktop=True):
                    raise
                sys.stderr.write("stored remote desktop restore token was rejected; asking for permission again\n")
                sys.stderr.flush()
                _clear_restore_token(remote_desktop=True)
                return _open_remotedesktop_session(conn, GLib, Gio, restore=False)
        except _Abort as exc:
            if exc.code == EXIT_CANCELLED:
                raise
            sys.stderr.write(f"RemoteDesktop portal unavailable ({exc}); falling back to ScreenCast-only session\n")
            sys.stderr.flush()

    try:
        return _open_session(conn, GLib, Gio, restore=True)
    except _Abort as exc:
        if exc.code != EXIT_PORTAL or not _load_restore_token(remote_desktop=False):
            raise
        sys.stderr.write("stored screencast restore token was rejected; asking for the screen again\n")
        sys.stderr.flush()
        _clear_restore_token(remote_desktop=False)
        return _open_session(conn, GLib, Gio, restore=False)


def main() -> int:
    try:
        import gi

        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib
    except Exception as exc:  # noqa: BLE001
        _emit_error(EXIT_NO_GI, f"PyGObject Gio bindings unavailable: {exc}")
        return EXIT_NO_GI

    stop = threading.Event()

    def _on_signal(*_args) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    reply_fd: int | None = None
    raw_rfd = os.environ.get(REPLY_FD_ENV, "").strip()
    if raw_rfd.isdigit():
        reply_fd = int(raw_rfd)

    conn = None
    session = ""
    proc = None
    stderr_tail: deque[str] = deque(maxlen=20)
    try:
        conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        session, node, stream_w, stream_h, devices = _open_best_session(conn, GLib, Gio)
        pipewire_fd = _pipewire_fd(conn, GLib, Gio, session)
        try:
            proc = _start_gst(node, pipewire_fd)
        finally:
            if pipewire_fd is not None:
                os.close(pipewire_fd)  # the child owns its own copy
        _write_all(1, f"PORTAL_OK node={node} width={stream_w} height={stream_h} devices={devices}\n".encode())

        def _drain_stderr(fd: int) -> None:
            pending = b""
            while True:
                chunk = os.read(fd, 4096)
                if not chunk:
                    return
                pending += chunk
                *lines, pending = pending.split(b"\n")
                for line in lines:
                    stderr_tail.append(line.decode("utf-8", "replace").rstrip())

        def _forward_stdout(fd: int) -> None:
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    return
                try:
                    _write_all(1, chunk)
                except OSError:
                    stop.set()
                    return

        # Raw fd reads only: buffered readers owned by daemon threads are not safe to hold
        # across interpreter shutdown, and stdin EOF is how the parent asks us to stop.
        for fd_target in ((proc.stderr.fileno(), _drain_stderr), (proc.stdout.fileno(), _forward_stdout)):
            threading.Thread(target=fd_target[1], args=(fd_target[0],), daemon=True).start()

        stdin_buf = b""
        while not stop.is_set() and proc.poll() is None:
            try:
                readable, _, _ = select.select([0], [], [], 0.2)
                if not readable:
                    continue
                chunk = os.read(0, 8192)
                if not chunk:
                    break
                stdin_buf += chunk
                while b"\n" in stdin_buf:
                    raw_line, stdin_buf = stdin_buf.split(b"\n", 1)
                    line = raw_line.decode("utf-8", "replace").strip()
                    if not line:
                        continue
                    cmd_id = None
                    try:
                        cmd = json.loads(line)
                        cmd_id = cmd.get("id")
                        _handle_input_command(conn, GLib, Gio, session, node, devices, cmd)
                        _write_reply(reply_fd, {"id": cmd_id, "ok": True})
                    except Exception as exc:  # noqa: BLE001
                        _write_reply(reply_fd, {"id": cmd_id, "ok": False, "error": str(exc)})
            except OSError:
                break
        if proc.poll() not in (None, 0) and not stop.is_set():
            detail = stderr_tail[-1] if stderr_tail else f"exit code {proc.returncode}"
            raise _Abort(EXIT_STREAM, f"gst-launch-1.0 failed: {detail}")
        return 0
    except _Abort as exc:
        _emit_error(exc.code, str(exc))
        return exc.code
    except Exception as exc:  # noqa: BLE001
        _emit_error(EXIT_PORTAL, f"portal screencast failed: {exc}")
        return EXIT_PORTAL
    finally:
        if reply_fd is not None:
            try:
                os.close(reply_fd)
            except OSError:
                pass
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
        if conn is not None and session:
            try:
                conn.call_sync(
                    PORTAL_BUS,
                    session,
                    SESSION_IFACE,
                    "Close",
                    None,
                    None,
                    Gio.DBusCallFlags.NONE,
                    3000,
                    None,
                )
            except Exception:  # noqa: BLE001 - best effort cleanup
                pass


if __name__ == "__main__":
    sys.exit(main())
