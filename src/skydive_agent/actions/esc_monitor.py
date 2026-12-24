"""Cross-platform global physical-Esc monitor (macOS Quartz, Windows Win32, Linux evdev/X11).

Guarantees pressing physical `Esc` always aborts a runaway task immediately (and double-Esc
pauses 24/7 listening), while ignoring synthetic `press esc` events posted by the platform
executor (`SYNTHETIC_EVENT_TAG` on macOS, `recent_synthetic_esc()` on Windows, and
`recent_synthetic_linux_esc()` on Linux).
"""
from __future__ import annotations

import asyncio
import glob
import os
import select
import struct
import sys
import threading
import time
from typing import Callable

SYNTHETIC_EVENT_TAG = 0x534B5944  # "SKYD"
_ESC_KEYCODE = 53
_LINUX_EV_KEY = 1
_LINUX_KEY_ESC = 1
_LINUX_INPUT_EVENT_FMT = "llHHi"
_LINUX_INPUT_EVENT_SIZE = struct.calcsize(_LINUX_INPUT_EVENT_FMT)
_X11_XK_ESCAPE = 0xFF1B


def _open_linux_evdev_keyboards(device_glob: str = "/dev/input/event*") -> list[int]:
    """Open readable Linux `/dev/input/event*` devices that report `KEY_ESC` capability."""
    try:
        import fcntl
    except ImportError:
        return []
    # EVIOCGBIT(0, 8) and EVIOCGBIT(EV_KEY=1, 96)
    eviocgbit_ev = (2 << 30) | (8 << 16) | (ord("E") << 8) | 0x20
    eviocgbit_key = (2 << 30) | (96 << 16) | (ord("E") << 8) | 0x21
    fds: list[int] = []
    for path in sorted(glob.glob(device_glob)):
        fd: int | None = None
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            ev_bits = bytearray(8)
            fcntl.ioctl(fd, eviocgbit_ev, ev_bits, True)
            if not (ev_bits[0] & (1 << _LINUX_EV_KEY)):
                os.close(fd)
                continue
            key_bits = bytearray(96)
            fcntl.ioctl(fd, eviocgbit_key, key_bits, True)
            if not (key_bits[0] & (1 << _LINUX_KEY_ESC)):
                os.close(fd)
                continue
            fds.append(fd)
        except OSError:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
    return fds


class GlobalEscMonitor:
    """Listens globally for physical Escape presses without blocking OS input."""

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        on_esc: Callable[[bool], None],
        *,
        double_window_s: float = 0.65,
    ) -> None:
        self._loop = loop
        self._on_esc = on_esc
        self._double_window_s = double_window_s
        self._thread: threading.Thread | None = None
        self._runloop: object | None = None
        self._tap: object | None = None
        self._stop_flag = threading.Event()
        self._last_esc_ts: float = 0.0
        self.backend_name: str = "none"

    def _dispatch_esc(self) -> None:
        now = time.monotonic()
        is_double = (now - self._last_esc_ts) <= self._double_window_s
        self._last_esc_ts = now
        if not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._on_esc, is_double)

    def start(self) -> bool:
        if self._thread is not None:
            return False
        if sys.platform == "win32":
            return self._start_windows()
        if sys.platform.startswith("linux"):
            return self._start_linux()
        if sys.platform != "darwin":
            return False
        self._stop_flag.clear()
        ready = threading.Event()
        ok_box = [False]

        def _worker() -> None:
            try:
                import Quartz

                def _cb(proxy, ev_type, event, refcon):  # type: ignore[no-untyped-def]
                    try:
                        if ev_type in (
                            Quartz.kCGEventTapDisabledByTimeout,
                            Quartz.kCGEventTapDisabledByUserInput,
                        ):
                            if self._tap is not None:
                                Quartz.CGEventTapEnable(self._tap, True)
                            return event
                        if ev_type != Quartz.kCGEventKeyDown:
                            return event
                        keycode = int(Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode))
                        if keycode != _ESC_KEYCODE:
                            return event
                        tag = int(Quartz.CGEventGetIntegerValueField(event, Quartz.kCGEventSourceUserData))
                        if tag == SYNTHETIC_EVENT_TAG:
                            return event
                        self._dispatch_esc()
                    except Exception:
                        pass
                    return event

                tap = Quartz.CGEventTapCreate(
                    Quartz.kCGSessionEventTap,
                    Quartz.kCGHeadInsertEventTap,
                    Quartz.kCGEventTapOptionListenOnly,
                    Quartz.CGEventMaskBit(Quartz.kCGEventKeyDown),
                    _cb,
                    None,
                )
                if tap is None:
                    ready.set()
                    return
                self._tap = tap
                src = Quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
                rl = Quartz.CFRunLoopGetCurrent()
                self._runloop = rl
                Quartz.CFRunLoopAddSource(rl, src, Quartz.kCFRunLoopCommonModes)
                Quartz.CGEventTapEnable(tap, True)
                ok_box[0] = True
                self.backend_name = "macos_quartz"
                ready.set()
                Quartz.CFRunLoopRun()
            except Exception:
                ready.set()
            finally:
                self._tap = None
                self._runloop = None

        self._thread = threading.Thread(target=_worker, name="skydive-esc-monitor", daemon=True)
        self._thread.start()
        ready.wait(timeout=1.0)
        return ok_box[0]

    def _start_windows(self) -> bool:
        """Poll Win32 `GetAsyncKeyState(VK_ESCAPE)` without installing a global low-level hook that can stall UI."""
        self._stop_flag.clear()
        try:
            import ctypes

            user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        except Exception:
            return False

        from .windows_executor import recent_synthetic_esc

        def _win_worker() -> None:
            was_down = bool(user32.GetAsyncKeyState(0x1B) & 0x8000)
            while not self._stop_flag.is_set():
                try:
                    is_down = bool(user32.GetAsyncKeyState(0x1B) & 0x8000)
                    if is_down and not was_down and not recent_synthetic_esc():
                        self._dispatch_esc()
                    was_down = is_down
                except Exception:
                    pass
                self._stop_flag.wait(0.025)

        self.backend_name = "windows_poll"
        self._thread = threading.Thread(target=_win_worker, name="skydive-win-esc-monitor", daemon=True)
        self._thread.start()
        return True

    def _start_linux_evdev(self, fds: list[int]) -> bool:
        """Monitor physical `KEY_ESC` presses via Linux `/dev/input/event*` (works on Wayland & X11)."""
        self._stop_flag.clear()
        from .linux_executor import recent_synthetic_linux_esc

        def _evdev_worker() -> None:
            active = list(fds)
            try:
                while not self._stop_flag.is_set() and active:
                    try:
                        readable, _, _ = select.select(active, [], [], 0.05)
                    except (OSError, ValueError):
                        break
                    for fd in readable:
                        try:
                            data = os.read(fd, _LINUX_INPUT_EVENT_SIZE * 16)
                        except BlockingIOError:
                            continue
                        except OSError:
                            active.remove(fd)
                            try:
                                os.close(fd)
                            except OSError:
                                pass
                            continue
                        if not data:
                            active.remove(fd)
                            try:
                                os.close(fd)
                            except OSError:
                                pass
                            continue
                        n = len(data) // _LINUX_INPUT_EVENT_SIZE
                        for i in range(n):
                            _, _, ev_type, code, value = struct.unpack_from(
                                _LINUX_INPUT_EVENT_FMT, data, i * _LINUX_INPUT_EVENT_SIZE
                            )
                            if (
                                ev_type == _LINUX_EV_KEY
                                and code == _LINUX_KEY_ESC
                                and value == 1
                                and not recent_synthetic_linux_esc()
                            ):
                                self._dispatch_esc()
            finally:
                for fd in active:
                    try:
                        os.close(fd)
                    except OSError:
                        pass

        self.backend_name = "linux_evdev"
        self._thread = threading.Thread(target=_evdev_worker, name="skydive-linux-evdev-esc", daemon=True)
        self._thread.start()
        return True

    def _start_linux_x11(self) -> bool:
        """Poll X11 `XQueryKeymap` for physical Escape presses without grabbing the keyboard."""
        if not os.environ.get("DISPLAY"):
            return False
        self._stop_flag.clear()
        try:
            import ctypes

            x11 = ctypes.cdll.LoadLibrary("libX11.so.6")
            x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
            x11.XOpenDisplay.restype = ctypes.c_void_p
            x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
            x11.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
            x11.XKeysymToKeycode.restype = ctypes.c_ubyte
            x11.XQueryKeymap.argtypes = [ctypes.c_void_p, ctypes.c_char * 32]
            dpy = x11.XOpenDisplay(None)
            if not dpy:
                return False
            esc_kc = int(x11.XKeysymToKeycode(dpy, _X11_XK_ESCAPE))
            if esc_kc <= 0 or esc_kc >= 256:
                x11.XCloseDisplay(dpy)
                return False
        except Exception:
            return False

        from .linux_executor import recent_synthetic_linux_esc

        byte_idx = esc_kc >> 3
        bit_mask = 1 << (esc_kc & 7)

        def _is_esc_down(buf: object) -> bool:
            x11.XQueryKeymap(dpy, buf)
            return bool(buf[byte_idx][0] & bit_mask)  # type: ignore[index]

        def _x11_worker() -> None:
            buf = (ctypes.c_char * 32)()
            try:
                was_down = _is_esc_down(buf)
                while not self._stop_flag.is_set():
                    try:
                        is_down = _is_esc_down(buf)
                        if is_down and not was_down and not recent_synthetic_linux_esc():
                            self._dispatch_esc()
                        was_down = is_down
                    except Exception:
                        break
                    self._stop_flag.wait(0.025)
            finally:
                try:
                    x11.XCloseDisplay(dpy)
                except Exception:
                    pass

        self.backend_name = "linux_x11"
        self._thread = threading.Thread(target=_x11_worker, name="skydive-linux-x11-esc", daemon=True)
        self._thread.start()
        return True

    def _start_linux(self) -> bool:
        fds = _open_linux_evdev_keyboards()
        if fds:
            return self._start_linux_evdev(fds)
        return self._start_linux_x11()

    def stop(self) -> None:
        self._stop_flag.set()
        rl = self._runloop
        if rl is not None:
            try:
                import Quartz

                Quartz.CFRunLoopStop(rl)
            except Exception:
                pass
        t = self._thread
        self._thread = None
        if t is not None and t.is_alive():
            t.join(timeout=0.5)
