"""Native Linux (X11 / Wayland / Xvfb) executor (`LinuxExecutor`) and screen capture.

Works out-of-the-box across Ubuntu, Debian, Fedora, Arch, and Xvfb virtual displays:
  - Screen capture fallback chain: XDG portal `ScreenCast` (GNOME Wayland, no capture sound) ->
    `mss` (XShm) -> `PIL.ImageGrab` -> `grim` (Wayland) -> `gnome-screenshot` / `spectacle` ->
    `scrot` -> ImageMagick `import -window root`
  - Input injection: `xdotool` (X11) / `ydotool` + `wtype` (Wayland) / `ctypes` `libX11+libXtst` fallback
  - Cross-platform shortcut normalization (`cmd+c` -> `ctrl+c`, `cmd+l` -> `ctrl+l` on Linux)
  - Full CJK / Unicode text entry (`wtype` / `xdotool type` / `wl-copy` & `xclip` clipboard fallback)
  - Smooth Catmull-Rom polyline sketching (`stroke`, `circle`, `ellipse`) and `xdg-open` / `.desktop` launching
"""
from __future__ import annotations

import asyncio
import ctypes
import io
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any, Callable

from PIL import Image

from ..types import ActionCommand, ActionResult, ScreenFrame

LINUX_APP_ALIASES: dict[str, tuple[str, ...]] = {
    "浏览器": ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "firefox", "xdg-open https://www.google.com"),
    "谷歌浏览器": ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"),
    "chrome": ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"),
    "google chrome": ("google-chrome", "google-chrome-stable", "chromium"),
    "firefox": ("firefox",),
    "火狐": ("firefox",),
    "终端": ("gnome-terminal", "konsole", "xfce4-terminal", "kitty", "alacritty", "tilix", "x-terminal-emulator", "xterm"),
    "terminal": ("gnome-terminal", "konsole", "xfce4-terminal", "kitty", "alacritty", "x-terminal-emulator", "xterm"),
    "文件": ("nautilus", "dolphin", "thunar", "nemo", "pcmanfm"),
    "文件管理器": ("nautilus", "dolphin", "thunar", "nemo", "pcmanfm"),
    "访达": ("nautilus", "dolphin", "thunar", "nemo"),
    "finder": ("nautilus", "dolphin", "thunar", "nemo"),
    "files": ("nautilus", "dolphin", "thunar", "nemo"),
    "设置": ("gnome-control-center", "systemsettings", "xfce4-settings-manager"),
    "系统设置": ("gnome-control-center", "systemsettings", "xfce4-settings-manager"),
    "settings": ("gnome-control-center", "systemsettings", "xfce4-settings-manager"),
    "system settings": ("gnome-control-center", "systemsettings", "xfce4-settings-manager"),
    "计算器": ("gnome-calculator", "kcalc", "galculator"),
    "calculator": ("gnome-calculator", "kcalc", "galculator"),
    "vscode": ("code", "codium"),
    "vs code": ("code", "codium"),
    "visual studio code": ("code", "codium"),
    "code": ("code", "codium"),
    "微信": ("wechat", "electronic-wechat", "com.tencent.WeChat"),
    "wechat": ("wechat", "com.tencent.WeChat"),
    "飞书": ("bytedance-feishu-stable", "feishu", "lark"),
    "feishu": ("bytedance-feishu-stable", "feishu", "lark"),
    "lark": ("bytedance-feishu-stable", "feishu", "lark"),
    "wps": ("wps", "et", "wpp"),
}

X11_KEYSYM_MAP: dict[str, str] = {
    "enter": "Return",
    "return": "Return",
    "esc": "Escape",
    "escape": "Escape",
    "tab": "Tab",
    "space": "space",
    "spacebar": "space",
    "backspace": "BackSpace",
    "bksp": "BackSpace",
    "delete": "Delete",
    "del": "Delete",
    "forwarddelete": "Delete",
    "insert": "Insert",
    "home": "Home",
    "end": "End",
    "pageup": "Prior",
    "page_up": "Prior",
    "pgup": "Prior",
    "pagedown": "Next",
    "page_down": "Next",
    "pgdn": "Next",
    "up": "Up",
    "arrowup": "Up",
    "down": "Down",
    "arrowdown": "Down",
    "left": "Left",
    "arrowleft": "Left",
    "right": "Right",
    "arrowright": "Right",
    "ctrl": "ctrl",
    "control": "ctrl",
    "cmd": "ctrl",      # Cross-platform macOS shortcut compatibility (`cmd+c` -> `ctrl+c`)
    "command": "ctrl",
    "alt": "alt",
    "opt": "alt",
    "option": "alt",
    "shift": "shift",
    "super": "super",
    "meta": "super",
    "win": "super",
    "capslock": "Caps_Lock",
    "f1": "F1",
    "f2": "F2",
    "f3": "F3",
    "f4": "F4",
    "f5": "F5",
    "f6": "F6",
    "f7": "F7",
    "f8": "F8",
    "f9": "F9",
    "f10": "F10",
    "f11": "F11",
    "f12": "F12",
    "-": "minus",
    "=": "equal",
    "+": "plus",
    "[": "bracketleft",
    "]": "bracketright",
    ";": "semicolon",
    "'": "apostrophe",
    ",": "comma",
    ".": "period",
    "/": "slash",
    "\\": "backslash",
    "`": "grave",
}

# Linux evdev keycodes (`linux/input-event-codes.h`) for XDG RemoteDesktop & `ydotool key`
LINUX_EVDEV_KEYCODES: dict[str, int] = {
    "Escape": 1,
    "1": 2, "2": 3, "3": 4, "4": 5, "5": 6, "6": 7, "7": 8, "8": 9, "9": 10, "0": 11,
    "minus": 12, "equal": 13, "BackSpace": 14, "Tab": 15,
    "q": 16, "w": 17, "e": 18, "r": 19, "t": 20, "y": 21, "u": 22, "i": 23, "o": 24, "p": 25,
    "bracketleft": 26, "bracketright": 27, "Return": 28, "ctrl": 29,
    "a": 30, "s": 31, "d": 32, "f": 33, "g": 34, "h": 35, "j": 36, "k": 37, "l": 38,
    "semicolon": 39, "apostrophe": 40, "grave": 41, "shift": 42, "backslash": 43,
    "z": 44, "x": 45, "c": 46, "v": 47, "b": 48, "n": 49, "m": 50,
    "comma": 51, "period": 52, "slash": 53, "alt": 56, "space": 57, "Caps_Lock": 58,
    "F1": 59, "F2": 60, "F3": 61, "F4": 62, "F5": 63, "F6": 64, "F7": 65, "F8": 66, "F9": 67, "F10": 68,
    "F11": 87, "F12": 88,
    "Home": 102, "Up": 103, "Prior": 104, "Left": 105, "Right": 106,
    "End": 107, "Down": 108, "Next": 109, "Insert": 110, "Delete": 111,
    "super": 125,
}

# Standard X11/XKB keysyms for XDG RemoteDesktop `NotifyKeyboardKeysym`
X11_NAMED_KEYSYMS: dict[str, int] = {
    "Return": 0xFF0D, "Escape": 0xFF1B, "Tab": 0xFF09, "BackSpace": 0xFF08,
    "Delete": 0xFFFF, "Insert": 0xFF63, "Caps_Lock": 0xFFE5, "space": 0x0020,
    "Home": 0xFF50, "Left": 0xFF51, "Up": 0xFF52, "Right": 0xFF53, "Down": 0xFF54,
    "Prior": 0xFF55, "Next": 0xFF56, "End": 0xFF57,
    "ctrl": 0xFFE3, "shift": 0xFFE1, "alt": 0xFFE9, "super": 0xFFEB,
    "F1": 0xFFBE, "F2": 0xFFBF, "F3": 0xFFC0, "F4": 0xFFC1, "F5": 0xFFC2, "F6": 0xFFC3,
    "F7": 0xFFC4, "F8": 0xFFC5, "F9": 0xFFC6, "F10": 0xFFC7, "F11": 0xFFC8, "F12": 0xFFC9,
    "plus": 0x002B, "minus": 0x002D, "equal": 0x003D, "bracketleft": 0x005B, "bracketright": 0x005D,
    "semicolon": 0x003B, "apostrophe": 0x0027, "comma": 0x002C, "period": 0x002E,
    "slash": 0x002F, "backslash": 0x005C, "grave": 0x0060,
}


def keys_to_evdev_keycodes(norm_keys: list[str]) -> list[int] | None:
    """Convert normalized Linux key names to evdev keycodes, or ``None`` if any key is unmapped."""
    codes: list[int] = []
    for k in norm_keys:
        if k == "plus":
            # Shift + `=` on US layout
            for kc in (LINUX_EVDEV_KEYCODES["shift"], LINUX_EVDEV_KEYCODES["equal"]):
                if kc not in codes:
                    codes.append(kc)
            continue
        kc = LINUX_EVDEV_KEYCODES.get(k)
        if kc is None:
            kc = LINUX_EVDEV_KEYCODES.get(k.lower())
        if kc is None:
            return None
        if kc not in codes:
            codes.append(kc)
    return codes


def keys_to_x11_keysyms(norm_keys: list[str]) -> list[int] | None:
    """Convert normalized Linux key names to X11/XKB keysyms."""
    syms: list[int] = []
    for k in norm_keys:
        ks = X11_NAMED_KEYSYMS.get(k)
        if ks is None and len(k) == 1:
            cp = ord(k)
            ks = cp if 0x20 <= cp <= 0x7E else (0x01000000 | cp)
        if ks is None:
            return None
        syms.append(ks)
    return syms


def text_to_x11_keysyms(text: str) -> list[int]:
    """Encode arbitrary text into X11/XKB keysyms for `RemoteDesktop.NotifyKeyboardKeysym`."""
    out: list[int] = []
    for ch in text:
        if ch == "\n":
            out.append(0xFF0D)
        elif ch == "\t":
            out.append(0xFF09)
        elif ch == "\r":
            continue
        else:
            cp = ord(ch)
            out.append(cp if 0x20 <= cp <= 0x7E else (0x01000000 | cp))
    return out


def _ydotool_socket_available(env: dict[str, str] | None = None) -> bool:
    """Return True only when a live `ydotoold` Unix socket exists."""
    e = env if env is not None else os.environ
    candidates: list[str] = []
    explicit = (e.get("YDOTOOL_SOCKET") or "").strip()
    if explicit:
        candidates.append(explicit)
    else:
        runtime_dir = (e.get("XDG_RUNTIME_DIR") or "").strip()
        if runtime_dir:
            candidates.append(os.path.join(runtime_dir, ".ydotool_socket"))
        elif hasattr(os, "getuid"):
            candidates.append(f"/run/user/{os.getuid()}/.ydotool_socket")
        candidates.append("/tmp/.ydotool_socket")
    for path in candidates:
        try:
            st = os.stat(path)
            if stat.S_ISSOCK(st.st_mode):
                return True
        except OSError:
            continue
    return False

_XRANDR_CUR_RE = re.compile(r"current\s+(\d+)\s*x\s*(\d+)", re.IGNORECASE)
_XRANDR_PRI_RE = re.compile(r"connected(?:\s+primary)?\s+(\d+)x(\d+)\+(-?\d+)\+(-?\d+)")
_XDPY_DIM_RE = re.compile(r"dimensions:\s+(\d+)x(\d+)\s+pixels")
_LAST_SYNTHETIC_ESC_AT: float = 0.0
_SYNTHETIC_ESC_INFLIGHT: int = 0
_SYNTHETIC_ESC_DEADLINE: float = 0.0
_SYNTHETIC_ESC_LOCK = threading.Lock()


def note_synthetic_linux_esc() -> None:
    global _LAST_SYNTHETIC_ESC_AT
    with _SYNTHETIC_ESC_LOCK:
        _LAST_SYNTHETIC_ESC_AT = time.monotonic()


def begin_synthetic_linux_esc(max_hold_s: float = 1.5) -> None:
    """Suppress Linux Esc monitoring while a client-dispatched `press esc` command is in flight."""
    global _SYNTHETIC_ESC_INFLIGHT, _SYNTHETIC_ESC_DEADLINE, _LAST_SYNTHETIC_ESC_AT
    now = time.monotonic()
    with _SYNTHETIC_ESC_LOCK:
        _SYNTHETIC_ESC_INFLIGHT += 1
        _LAST_SYNTHETIC_ESC_AT = now
        _SYNTHETIC_ESC_DEADLINE = max(_SYNTHETIC_ESC_DEADLINE, now + max(0.1, max_hold_s))


def end_synthetic_linux_esc() -> None:
    global _SYNTHETIC_ESC_INFLIGHT, _LAST_SYNTHETIC_ESC_AT
    now = time.monotonic()
    with _SYNTHETIC_ESC_LOCK:
        _SYNTHETIC_ESC_INFLIGHT = max(0, _SYNTHETIC_ESC_INFLIGHT - 1)
        _LAST_SYNTHETIC_ESC_AT = now


def recent_synthetic_linux_esc(window_s: float = 0.25) -> bool:
    now = time.monotonic()
    with _SYNTHETIC_ESC_LOCK:
        if _SYNTHETIC_ESC_INFLIGHT > 0 and now <= _SYNTHETIC_ESC_DEADLINE:
            return True
        return (now - _LAST_SYNTHETIC_ESC_AT) <= window_s


def detect_linux_session_type(env: dict[str, str] | None = None) -> str:
    e = env if env is not None else os.environ
    xdg = (e.get("XDG_SESSION_TYPE") or "").strip().lower()
    if xdg in ("wayland", "x11"):
        return xdg
    if e.get("WAYLAND_DISPLAY"):
        return "wayland"
    if e.get("DISPLAY"):
        return "x11"
    return "headless"


def get_linux_primary_bounds() -> tuple[int, int, int, int]:
    """Return `(origin_x, origin_y, width_px, height_px)` for the primary Linux display."""
    if not sys.platform.startswith("linux"):
        return (0, 0, 1920, 1080)
    try:
        import mss  # type: ignore[import-not-found]

        with mss.mss() as sct:
            if len(sct.monitors) >= 2:
                m = sct.monitors[1]
                return (int(m["left"]), int(m["top"]), int(m["width"]), int(m["height"]))
    except Exception:
        pass
    if shutil.which("xrandr") and os.environ.get("DISPLAY"):
        try:
            out = subprocess.check_output(["xrandr", "--current"], stderr=subprocess.DEVNULL, text=True, timeout=1.5)
            for line in out.splitlines():
                if " connected primary " in line:
                    m = _XRANDR_PRI_RE.search(line)
                    if m:
                        return (int(m.group(3)), int(m.group(4)), int(m.group(1)), int(m.group(2)))
            m2 = _XRANDR_PRI_RE.search(out)
            if m2:
                return (int(m2.group(3)), int(m2.group(4)), int(m2.group(1)), int(m2.group(2)))
            mc = _XRANDR_CUR_RE.search(out)
            if mc:
                return (0, 0, int(mc.group(1)), int(mc.group(2)))
        except Exception:
            pass
    if shutil.which("xdpyinfo") and os.environ.get("DISPLAY"):
        try:
            out = subprocess.check_output(["xdpyinfo"], stderr=subprocess.DEVNULL, text=True, timeout=1.5)
            md = _XDPY_DIM_RE.search(out)
            if md:
                return (0, 0, int(md.group(1)), int(md.group(2)))
        except Exception:
            pass
    return (0, 0, 1920, 1080)


def coords_to_linux_screen(
    x: int | float,
    y: int | float,
    *,
    frame: ScreenFrame | None = None,
    bounds: tuple[int, int, int, int] | None = None,
    coord_space: str = "pixel",
) -> tuple[int, int]:
    """Map screenshot pixel (`0..W, 0..H`) or normalized (`0..1000`) coords to Linux screen pixels."""
    ox, oy, sw, sh = bounds if bounds is not None else get_linux_primary_bounds()
    sw = max(1, int(sw))
    sh = max(1, int(sh))
    if coord_space == "pixel":
        if frame is not None and frame.width > 0 and frame.height > 0:
            nx = max(0.0, min(1.0, float(x) / float(frame.width)))
            ny = max(0.0, min(1.0, float(y) / float(frame.height)))
            return (
                ox + max(0, min(sw - 1, int(round(nx * sw)))),
                oy + max(0, min(sh - 1, int(round(ny * sh)))),
            )
        return (
            ox + max(0, min(sw - 1, int(round(float(x))))),
            oy + max(0, min(sh - 1, int(round(float(y))))),
        )
    nx = max(0.0, min(1000.0, float(x))) / 1000.0
    ny = max(0.0, min(1000.0, float(y))) / 1000.0
    return (
        ox + max(0, min(sw - 1, int(round(nx * (sw - 1))))),
        oy + max(0, min(sh - 1, int(round(ny * (sh - 1))))),
    )


def normalize_linux_keys(keys: list[str]) -> list[str]:
    out: list[str] = []
    for raw in keys:
        k = str(raw).strip()
        if not k:
            continue
        low = k.lower()
        if low in X11_KEYSYM_MAP:
            mapped = X11_KEYSYM_MAP[low]
        elif len(k) == 1 and k.isalnum():
            mapped = k.lower()
        else:
            mapped = k
        out.append(mapped)
    return out


def _encode_pil_to_frame(im: Image.Image, *, max_edge: int, jpeg_quality: int, seq: int) -> ScreenFrame:
    rgb = im.convert("RGB")
    w, h = rgb.size
    if max(w, h) > max_edge:
        scale = max_edge / float(max(w, h))
        rgb = rgb.resize((max(1, int(round(w * scale))), max(1, int(round(h * scale)))), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=jpeg_quality)
    return ScreenFrame(jpeg_bytes=buf.getvalue(), width=rgb.width, height=rgb.height, seq=seq)


def capture_linux_screen(
    *,
    max_edge: int = 1280,
    jpeg_quality: int = 65,
    seq: int = 0,
) -> ScreenFrame:
    """Capture primary Linux desktop screen across X11, Wayland, and Xvfb."""
    # 0. GNOME Wayland: reuse one long-lived XDG portal ScreenCast stream. Every one-shot
    #    screenshot tool (gnome-screenshot, Pillow's ImageGrab fallback, grim, scrot) makes
    #    GNOME Shell play the `screen-capture` event sound, which a capture loop repeats forever.
    if detect_linux_session_type() == "wayland":
        from .portal_screencast import PortalUnavailable, capture_screen_via_portal

        try:
            return capture_screen_via_portal(max_edge=max_edge, jpeg_quality=jpeg_quality, seq=seq)
        except PortalUnavailable:
            pass

    # 1. Fast XShm capture via `mss` if installed (works on X11 & XWayland & Xvfb)
    if os.environ.get("DISPLAY") and detect_linux_session_type() != "wayland":
        try:
            import mss  # type: ignore[import-not-found]

            with mss.mss() as sct:
                mon = sct.monitors[1] if len(sct.monitors) >= 2 else sct.monitors[0]
                shot = sct.grab(mon)
                im = Image.frombytes("RGB", shot.size, shot.rgb)
                return _encode_pil_to_frame(im, max_edge=max_edge, jpeg_quality=jpeg_quality, seq=seq)
        except Exception:
            pass

    # 2. Pillow ImageGrab (uses xcb / gnome-screenshot under the hood on modern Pillow)
    try:
        from PIL import ImageGrab

        im = ImageGrab.grab()
        if im and im.width > 0 and im.height > 0:
            return _encode_pil_to_frame(im, max_edge=max_edge, jpeg_quality=jpeg_quality, seq=seq)
    except Exception:
        pass

    # 3. Native CLI screenshot tools across Wayland (`grim`, `gnome-screenshot`, `spectacle`) & X11 (`scrot`, `import`)
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
        tmp_path = Path(tf.name)
    try:
        candidates: list[list[str]] = []
        if detect_linux_session_type() == "wayland":
            if shutil.which("grim"):
                candidates.append(["grim", str(tmp_path)])
            if shutil.which("gnome-screenshot"):
                candidates.append(["gnome-screenshot", "-f", str(tmp_path)])
            if shutil.which("spectacle"):
                candidates.append(["spectacle", "-b", "-n", "-o", str(tmp_path)])
        if shutil.which("scrot"):
            candidates.append(["scrot", "-o", str(tmp_path)])
        if shutil.which("gnome-screenshot") and ["gnome-screenshot", "-f", str(tmp_path)] not in candidates:
            candidates.append(["gnome-screenshot", "-f", str(tmp_path)])
        if shutil.which("import"):
            candidates.append(["import", "-window", "root", str(tmp_path)])

        last_err = "no Linux screenshot utility available (install python3-mss, grim, scrot, or gnome-screenshot)"
        for cmd in candidates:
            try:
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=3.5)
                if res.returncode == 0 and tmp_path.is_file() and tmp_path.stat().st_size > 0:
                    with Image.open(tmp_path) as im:
                        return _encode_pil_to_frame(im, max_edge=max_edge, jpeg_quality=jpeg_quality, seq=seq)
                last_err = (res.stderr or res.stdout or f"{cmd[0]} rc={res.returncode}").strip()
            except Exception as exc:
                last_err = str(exc)
        raise RuntimeError(f"Linux screen capture failed: {last_err}")
    finally:
        tmp_path.unlink(missing_ok=True)


def check_linux_permissions() -> dict[str, Any]:
    session_type = detect_linux_session_type()
    ox, oy, sw, sh = get_linux_primary_bounds()
    has_xdotool = bool(shutil.which("xdotool"))
    has_ydotool_bin = bool(shutil.which("ydotool"))
    has_ydotoold = has_ydotool_bin and _ydotool_socket_available()
    has_wtype = bool(shutil.which("wtype"))
    has_xtest = False
    if sys.platform.startswith("linux"):
        try:
            ctypes.cdll.LoadLibrary("libX11.so.6")
            ctypes.cdll.LoadLibrary("libXtst.so.6")
            has_xtest = True
        except Exception:
            has_xtest = False

    has_mss = False
    try:
        import mss as _mss  # type: ignore[import-not-found]  # noqa: F401

        has_mss = True
    except Exception:
        pass

    portal_reason = None
    has_portal_rd = False
    if session_type == "wayland":
        from .portal_screencast import portal_remote_desktop_available, portal_unavailable_reason

        portal_reason = portal_unavailable_reason()
        has_portal_rd = portal_remote_desktop_available()
    capture_tool = (
        "portal_screencast"
        if portal_reason is None
        else (
            "mss"
            if has_mss
            else next(
                (t for t in ("grim", "scrot", "gnome-screenshot", "spectacle", "import") if shutil.which(t)),
                "pil_imagegrab",
            )
        )
    )
    if session_type == "wayland":
        input_backend = (
            "portal_remote_desktop"
            if has_portal_rd
            else ("ydotool" if has_ydotoold else ("wtype" if has_wtype else "none"))
        )
    else:
        input_backend = (
            "xdotool"
            if has_xdotool
            else ("xtest_ctypes" if has_xtest else ("ydotool" if has_ydotoold else "none"))
        )
    return {
        "platform": sys.platform,
        "session_type": session_type,
        "display": os.environ.get("DISPLAY", ""),
        "wayland_display": os.environ.get("WAYLAND_DISPLAY", ""),
        "capture_backend": capture_tool,
        "portal_capture_unavailable_reason": portal_reason,
        "input_backend": input_backend,
        "ydotool_daemon_running": has_ydotoold,
        "screen_recording": session_type in ("x11", "wayland") and (has_mss or capture_tool != "none"),
        "accessibility": input_backend != "none",
        "origin_x": ox,
        "origin_y": oy,
        "width": sw,
        "height": sh,
    }


def _catmull_rom_points(pts: list[tuple[float, float]], samples_per_seg: int = 10) -> list[tuple[int, int]]:
    if len(pts) < 2:
        return [(int(round(p[0])), int(round(p[1]))) for p in pts]
    if len(pts) == 2:
        p0, p1 = pts[0], pts[1]
        n = max(4, samples_per_seg)
        return [
            (int(round(p0[0] + (p1[0] - p0[0]) * i / n)), int(round(p0[1] + (p1[1] - p0[1]) * i / n)))
            for i in range(n + 1)
        ]
    padded = [pts[0], *pts, pts[-1]]
    out: list[tuple[int, int]] = []
    for i in range(1, len(padded) - 2):
        p0, p1, p2, p3 = padded[i - 1], padded[i], padded[i + 1], padded[i + 2]
        for s in range(samples_per_seg):
            t = s / float(samples_per_seg)
            t2 = t * t
            t3 = t2 * t
            x = 0.5 * (
                (2.0 * p1[0])
                + (-p0[0] + p2[0]) * t
                + (2.0 * p0[0] - 5.0 * p1[0] + 4.0 * p2[0] - p3[0]) * t2
                + (-p0[0] + 3.0 * p1[0] - 3.0 * p2[0] + p3[0]) * t3
            )
            y = 0.5 * (
                (2.0 * p1[1])
                + (-p0[1] + p2[1]) * t
                + (2.0 * p0[1] - 5.0 * p1[1] + 4.0 * p2[1] - p3[1]) * t2
                + (-p0[1] + 3.0 * p1[1] - 3.0 * p2[1] + p3[1]) * t3
            )
            pt = (int(round(x)), int(round(y)))
            if not out or out[-1] != pt:
                out.append(pt)
    last_pt = (int(round(pts[-1][0])), int(round(pts[-1][1])))
    if not out or out[-1] != last_pt:
        out.append(last_pt)
    return out


class _XTestFallback:
    """Zero-dependency X11 mouse & keyboard injection via `libX11.so.6` + `libXtst.so.6` when `xdotool` is absent."""

    _KEYSYM_ALIASES: dict[str, str] = {
        "ctrl": "Control_L",
        "alt": "Alt_L",
        "shift": "Shift_L",
        "super": "Super_L",
        "Return": "Return",
        "Escape": "Escape",
        "BackSpace": "BackSpace",
        "Tab": "Tab",
        "Delete": "Delete",
        "space": "space",
        "Up": "Up",
        "Down": "Down",
        "Left": "Left",
        "Right": "Right",
    }
    _ASCII_SHIFT_CHARS = set('~!@#$%^&*()_+{}|:"<>?')
    _ASCII_KEYSYM_MAP: dict[str, str] = {
        " ": "space",
        "\n": "Return",
        "\t": "Tab",
        ".": "period",
        ",": "comma",
        "/": "slash",
        "\\": "backslash",
        "-": "minus",
        "_": "underscore",
        "=": "equal",
        "+": "plus",
        ":": "colon",
        ";": "semicolon",
        "'": "apostrophe",
        '"': "quotedbl",
        "!": "exclam",
        "@": "at",
        "#": "numbersign",
        "$": "dollar",
        "%": "percent",
        "^": "asciicircum",
        "&": "ampersand",
        "*": "asterisk",
        "(": "parenleft",
        ")": "parenright",
        "[": "bracketleft",
        "]": "bracketright",
        "{": "braceleft",
        "}": "braceright",
        "<": "less",
        ">": "greater",
        "?": "question",
        "~": "asciitilde",
        "`": "grave",
        "|": "bar",
    }

    def __init__(self) -> None:
        self._x11 = ctypes.cdll.LoadLibrary("libX11.so.6")
        self._xtst = ctypes.cdll.LoadLibrary("libXtst.so.6")
        self._x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        self._x11.XOpenDisplay.restype = ctypes.c_void_p
        self._x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        self._x11.XFlush.argtypes = [ctypes.c_void_p]
        self._x11.XStringToKeysym.argtypes = [ctypes.c_char_p]
        self._x11.XStringToKeysym.restype = ctypes.c_ulong
        self._x11.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        self._x11.XKeysymToKeycode.restype = ctypes.c_ubyte
        self._xtst.XTestFakeMotionEvent.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ulong]
        self._xtst.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        self._xtst.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]

    def pointer_op(self, ops: list[tuple[str, int, int]]) -> None:
        dpy = self._x11.XOpenDisplay(None)
        if not dpy:
            raise RuntimeError("XOpenDisplay returned NULL (check $DISPLAY)")
        try:
            for kind, a, b in ops:
                if kind == "move":
                    self._xtst.XTestFakeMotionEvent(dpy, -1, int(a), int(b), 0)
                elif kind == "down":
                    self._xtst.XTestFakeButtonEvent(dpy, int(a), 1, 0)
                elif kind == "up":
                    self._xtst.XTestFakeButtonEvent(dpy, int(a), 0, 0)
                self._x11.XFlush(dpy)
                if kind in ("down", "up"):
                    time.sleep(0.012)
        finally:
            self._x11.XCloseDisplay(dpy)

    def press_keys(self, norm_keys: list[str]) -> None:
        if not norm_keys:
            return
        dpy = self._x11.XOpenDisplay(None)
        if not dpy:
            raise RuntimeError("XOpenDisplay returned NULL (check $DISPLAY)")
        try:
            codes: list[int] = []
            for k in norm_keys:
                sym_name = self._KEYSYM_ALIASES.get(k, k)
                ks = self._x11.XStringToKeysym(sym_name.encode("ascii", errors="ignore"))
                kc = int(self._x11.XKeysymToKeycode(dpy, ks)) if ks else 0
                if kc:
                    codes.append(kc)
            for kc in codes:
                self._xtst.XTestFakeKeyEvent(dpy, kc, 1, 0)
            self._x11.XFlush(dpy)
            time.sleep(0.015)
            for kc in reversed(codes):
                self._xtst.XTestFakeKeyEvent(dpy, kc, 0, 0)
            self._x11.XFlush(dpy)
        finally:
            self._x11.XCloseDisplay(dpy)

    def type_ascii(self, text: str) -> None:
        if not text:
            return
        dpy = self._x11.XOpenDisplay(None)
        if not dpy:
            raise RuntimeError("XOpenDisplay returned NULL (check $DISPLAY)")
        try:
            shift_ks = self._x11.XStringToKeysym(b"Shift_L")
            shift_kc = int(self._x11.XKeysymToKeycode(dpy, shift_ks)) if shift_ks else 0
            for ch in text:
                need_shift = ch.isupper() or (ch in self._ASCII_SHIFT_CHARS)
                sym_name = self._ASCII_KEYSYM_MAP.get(ch, ch)
                ks = self._x11.XStringToKeysym(sym_name.encode("ascii", errors="ignore"))
                kc = int(self._x11.XKeysymToKeycode(dpy, ks)) if ks else 0
                if not kc:
                    continue
                if need_shift and shift_kc:
                    self._xtst.XTestFakeKeyEvent(dpy, shift_kc, 1, 0)
                self._xtst.XTestFakeKeyEvent(dpy, kc, 1, 0)
                self._xtst.XTestFakeKeyEvent(dpy, kc, 0, 0)
                if need_shift and shift_kc:
                    self._xtst.XTestFakeKeyEvent(dpy, shift_kc, 0, 0)
                self._x11.XFlush(dpy)
                time.sleep(0.008)
        finally:
            self._x11.XCloseDisplay(dpy)


class LinuxExecutor:
    """Native Linux X11 / Wayland GUI & keyboard action executor."""

    def __init__(
        self,
        *,
        coord_space: str = "pixel",
        bounds_provider: Callable[[], tuple[int, int, int, int]] | None = None,
        runner: Callable[[list[str], bytes | None], subprocess.CompletedProcess[bytes]] | None = None,
    ) -> None:
        self.coord_space = coord_space
        self._custom_bounds_provider = bounds_provider is not None
        self._bounds_provider = bounds_provider or get_linux_primary_bounds
        self._runner = runner
        self._xtest: _XTestFallback | None = None

    def _run_cmd(self, argv: list[str], *, stdin_bytes: bytes | None = None, timeout: float = 5.0) -> subprocess.CompletedProcess[bytes]:
        if self._runner is not None:
            return self._runner(argv, stdin_bytes)
        # `xclip` and `wl-copy` fork a background daemon to own the clipboard selection and inherit stdout/stderr;
        # capturing stdout/stderr pipes would block until timeout waiting for pipe EOF!
        if argv and argv[0] in ("xclip", "wl-copy"):
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE if stdin_bytes is not None else subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if stdin_bytes is not None and proc.stdin is not None:
                proc.stdin.write(stdin_bytes)
                proc.stdin.close()
            rc = proc.wait(timeout=timeout)
            return subprocess.CompletedProcess(argv, rc, b"", b"")
        return subprocess.run(argv, input=stdin_bytes, capture_output=True, timeout=timeout)

    def _has_tool(self, name: str) -> bool:
        if self._runner is not None:
            # In injected test runner mode, treat xdotool/xdg-open/xclip as available unless overridden
            return name in ("xdotool", "xdg-open", "xclip")
        if name == "ydotool":
            return bool(shutil.which("ydotool")) and _ydotool_socket_available()
        return bool(shutil.which(name))

    def _effective_bounds(self) -> tuple[int, int, int, int]:
        if not self._custom_bounds_provider and self._runner is None and detect_linux_session_type() == "wayland":
            from .portal_screencast import portal_stream_bounds

            pbounds = portal_stream_bounds()
            if pbounds is not None:
                return pbounds
        return self._bounds_provider()

    def _map_xy(self, x: float, y: float, frame: ScreenFrame | None) -> tuple[int, int]:
        return coords_to_linux_screen(
            x,
            y,
            frame=frame,
            bounds=self._effective_bounds(),
            coord_space=self.coord_space,
        )

    @staticmethod
    def _btn_num(btn_name: str) -> int:
        b = str(btn_name or "left").lower()
        if b == "right":
            return 3
        if b == "middle":
            return 2
        return 1

    def _run_ydotool_checked(self, argv: list[str]) -> None:
        res = self._run_cmd(argv)
        if res.returncode != 0:
            detail = (res.stderr or res.stdout or b"").decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"ydotool failed ({' '.join(argv)}): {detail or f'rc={res.returncode}'}")

    def _pointer_sync(self, ops: list[tuple[str, int, int]]) -> None:
        is_wayland = detect_linux_session_type() == "wayland"

        if is_wayland and self._runner is None:
            from .portal_screencast import portal_send_input

            if portal_send_input(
                {"op": "pointer_ops", "ops": [[k, int(a), int(b)] for k, a, b in ops]},
                need_pointer=True,
            ):
                return

        if self._has_tool("xdotool") and not is_wayland:
            args = ["xdotool"]
            for kind, a, b in ops:
                if kind in ("move", "move_fast"):
                    # Avoid `mousemove --sync`, which can hang on X11/Xvfb when the cursor is already at (a, b)
                    args.extend(["mousemove", str(a), str(b)])
                elif kind == "click":
                    if b > 1:
                        args.extend(["click", "--repeat", str(b), "--delay", "55", str(a)])
                    else:
                        args.extend(["click", str(a)])
                elif kind == "down":
                    args.extend(["mousedown", str(a)])
                elif kind == "up":
                    args.extend(["mouseup", str(a)])
                elif kind == "scroll":
                    # X11 wheel buttons: 4=up, 5=down, 6=left, 7=right
                    dx_ticks, dy_ticks = int(a), int(b)
                    if dy_ticks != 0:
                        btn = 4 if dy_ticks < 0 else 5
                        cnt = abs(dy_ticks)
                        if cnt > 1:
                            args.extend(["click", "--repeat", str(cnt), "--delay", "55", str(btn)])
                        else:
                            args.extend(["click", str(btn)])
                    if dx_ticks != 0:
                        btn = 6 if dx_ticks < 0 else 7
                        cnt = abs(dx_ticks)
                        if cnt > 1:
                            args.extend(["click", "--repeat", str(cnt), "--delay", "55", str(btn)])
                        else:
                            args.extend(["click", str(btn)])
            res = self._run_cmd(args)
            if res.returncode != 0:
                raise RuntimeError(f"xdotool failed: {res.stderr.decode('utf-8', errors='replace').strip()}")
            return

        if self._has_tool("ydotool"):
            for kind, a, b in ops:
                if kind in ("move", "move_fast"):
                    self._run_ydotool_checked(["ydotool", "mousemove", "--absolute", "-x", str(a), "-y", str(b)])
                elif kind == "click":
                    code = "0xC0" if a == 1 else ("0xC1" if a == 3 else "0xC2")
                    for _ in range(max(1, b)):
                        self._run_ydotool_checked(["ydotool", "click", code])
                elif kind == "down":
                    code = "0x40" if a == 1 else ("0x41" if a == 3 else "0x42")
                    self._run_ydotool_checked(["ydotool", "click", code])
                elif kind == "up":
                    code = "0x80" if a == 1 else ("0x81" if a == 3 else "0x82")
                    self._run_ydotool_checked(["ydotool", "click", code])
                elif kind == "scroll":
                    # `ydotool mousemove -w`: positive y scrolls up, negative y scrolls down.
                    dx_ticks, dy_ticks = int(a), int(b)
                    if dx_ticks != 0 or dy_ticks != 0:
                        self._run_ydotool_checked(
                            ["ydotool", "mousemove", "-w", "--", "-x", str(dx_ticks), "-y", str(-dy_ticks)]
                        )
            return

        # Zero-CLI X11 fallback via libX11 + libXtst
        if not is_wayland and sys.platform.startswith("linux") and os.environ.get("DISPLAY"):
            if self._xtest is None:
                self._xtest = _XTestFallback()
            expanded: list[tuple[str, int, int]] = []
            for kind, a, b in ops:
                if kind == "move_fast":
                    expanded.append(("move", a, b))
                elif kind == "click":
                    for _ in range(max(1, b)):
                        expanded.append(("down", a, 0))
                        expanded.append(("up", a, 0))
                elif kind == "scroll":
                    dx_ticks, dy_ticks = int(a), int(b)
                    if dy_ticks != 0:
                        btn = 4 if dy_ticks < 0 else 5
                        for _ in range(abs(dy_ticks)):
                            expanded.append(("down", btn, 0))
                            expanded.append(("up", btn, 0))
                    if dx_ticks != 0:
                        btn = 6 if dx_ticks < 0 else 7
                        for _ in range(abs(dx_ticks)):
                            expanded.append(("down", btn, 0))
                            expanded.append(("up", btn, 0))
                else:
                    expanded.append((kind, a, b))
            self._xtest.pointer_op(expanded)
            return

        raise RuntimeError(
            "No Linux pointer backend available (on GNOME Wayland grant RemoteDesktop portal access, "
            "on wlroots Wayland run `ydotoold` + `ydotool`, or on X11 install `xdotool`)"
        )

    def _type_text_sync(self, text: str) -> None:
        if not text:
            return
        is_wayland = detect_linux_session_type() == "wayland"
        has_non_ascii = any(ord(ch) > 127 for ch in text)

        if is_wayland and self._runner is None:
            from .portal_screencast import portal_send_input

            if (has_non_ascii or "\n" in text) and self._has_tool("wl-copy"):
                c_res = self._run_cmd(["wl-copy"], stdin_bytes=text.encode("utf-8"))
                if c_res.returncode == 0:
                    time.sleep(0.03)
                    if portal_send_input(
                        {"op": "press_keys", "keycodes": [LINUX_EVDEV_KEYCODES["ctrl"], LINUX_EVDEV_KEYCODES["v"]]},
                        need_keyboard=True,
                    ):
                        return
            syms = text_to_x11_keysyms(text)
            if syms and portal_send_input({"op": "type_keysyms", "keysyms": syms}, need_keyboard=True):
                return

        if is_wayland and self._has_tool("wtype"):
            res = self._run_cmd(["wtype", "--", text])
            if res.returncode == 0:
                return

        if not is_wayland and self._has_tool("xdotool"):
            # For CJK / Unicode text, clipboard paste via xclip/xsel is both faster and avoids X11 keymap drop
            if has_non_ascii and self._has_tool("xclip"):
                c_res = self._run_cmd(["xclip", "-selection", "clipboard"], stdin_bytes=text.encode("utf-8"))
                if c_res.returncode == 0:
                    p_res = self._run_cmd(["xdotool", "key", "--clearmodifiers", "ctrl+v"])
                    if p_res.returncode == 0:
                        return
            res = self._run_cmd(["xdotool", "type", "--clearmodifiers", "--delay", "8", "--", text])
            if res.returncode == 0:
                return

        if is_wayland and self._has_tool("wl-copy") and self._has_tool("ydotool"):
            c_res = self._run_cmd(["wl-copy"], stdin_bytes=text.encode("utf-8"))
            if c_res.returncode == 0:
                if self._runner is None:
                    time.sleep(0.03)
                self._run_ydotool_checked(["ydotool", "key", "29:1", "47:1", "47:0", "29:0"])  # Ctrl+V
                return

        if not has_non_ascii and self._has_tool("ydotool"):
            self._run_ydotool_checked(["ydotool", "type", "--", text])
            return

        # Zero-dependency X11 XTest fallback when `xdotool` is not installed on vanilla Ubuntu/Linux
        if not is_wayland and sys.platform.startswith("linux") and os.environ.get("DISPLAY"):
            if self._xtest is None:
                self._xtest = _XTestFallback()
            if has_non_ascii and self._has_tool("xclip"):
                c_res = self._run_cmd(["xclip", "-selection", "clipboard"], stdin_bytes=text.encode("utf-8"))
                if c_res.returncode == 0:
                    self._xtest.press_keys(["ctrl", "v"])
                    return
            if not has_non_ascii:
                self._xtest.type_ascii(text)
                return

        raise RuntimeError(
            "Linux text entry unavailable (on GNOME Wayland grant RemoteDesktop portal access + install `wl-clipboard`, "
            "on wlroots Wayland install `wtype` or run `ydotoold`, or on X11 install `xdotool` + `xclip`)"
        )

    def _press_keys_sync(self, keys: list[str]) -> None:
        norm = normalize_linux_keys(keys)
        if not norm:
            return
        if "Escape" in norm:
            note_synthetic_linux_esc()
        combo = "+".join(norm)
        is_wayland = detect_linux_session_type() == "wayland"

        if is_wayland and self._runner is None:
            from .portal_screencast import portal_send_input

            keycodes = keys_to_evdev_keycodes(norm)
            keysyms = keys_to_x11_keysyms(norm)
            if keycodes or keysyms:
                payload: dict[str, Any] = {"op": "press_keys"}
                if keycodes:
                    payload["keycodes"] = keycodes
                if keysyms:
                    payload["keysyms"] = keysyms
                if portal_send_input(payload, need_keyboard=True):
                    return

        if not is_wayland and self._has_tool("xdotool"):
            res = self._run_cmd(["xdotool", "key", "--clearmodifiers", combo])
            if res.returncode != 0:
                raise RuntimeError(f"xdotool key {combo} failed: {res.stderr.decode('utf-8', errors='replace').strip()}")
            return

        if is_wayland and self._has_tool("wtype"):
            w_args = ["wtype"]
            mods = [k for k in norm[:-1] if k in ("ctrl", "alt", "shift", "super")]
            key_main = norm[-1]
            mod_name_map = {"ctrl": "ctrl", "alt": "alt", "shift": "shift", "super": "logo"}
            for m in mods:
                w_args.extend(["-M", mod_name_map[m]])
            w_args.extend(["-k", key_main])
            for m in reversed(mods):
                w_args.extend(["-m", mod_name_map[m]])
            res = self._run_cmd(w_args)
            if res.returncode == 0:
                return

        if is_wayland and self._has_tool("ydotool"):
            keycodes = keys_to_evdev_keycodes(norm)
            if keycodes:
                seq = [f"{kc}:1" for kc in keycodes] + [f"{kc}:0" for kc in reversed(keycodes)]
                self._run_ydotool_checked(["ydotool", "key", *seq])
                return

        if not is_wayland and sys.platform.startswith("linux") and os.environ.get("DISPLAY"):
            if self._xtest is None:
                self._xtest = _XTestFallback()
            self._xtest.press_keys(norm)
            return

        raise RuntimeError(
            f"Linux key press unavailable for `{combo}` (on GNOME Wayland grant RemoteDesktop portal access, "
            "on wlroots Wayland install `wtype` or run `ydotoold`, or on X11 install `xdotool`)"
        )

    def _open_app_sync(self, raw_name: str) -> None:
        name = raw_name.strip().strip('"').strip("'")
        if not name:
            return
        candidates = list(LINUX_APP_ALIASES.get(name.lower(), LINUX_APP_ALIASES.get(name, (name, name.lower()))))
        for cand in candidates:
            parts = cand.split()
            exe = parts[0]
            if self._runner is not None or shutil.which(exe):
                if self._runner is not None:
                    self._run_cmd(parts)
                else:
                    subprocess.Popen(parts, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                return
        if shutil.which("gtk-launch"):
            res = subprocess.run(["gtk-launch", name], capture_output=True, timeout=3.0)
            if res.returncode == 0:
                return
        raise RuntimeError(f"Application not found on Linux: {name}")

    def _open_url_sync(self, url: str) -> None:
        target = url.strip()
        if not target:
            return
        if "://" not in target:
            target = "https://" + target
        if self._has_tool("xdg-open"):
            if self._runner is not None:
                self._run_cmd(["xdg-open", target])
            else:
                subprocess.Popen(["xdg-open", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return
        webbrowser.open(target)

    async def execute(self, cmd: ActionCommand, frame: ScreenFrame | None) -> ActionResult:
        t0 = time.perf_counter()
        v = cmd.verb.lower()
        a = cmd.args
        try:
            if v in ("noop", "done", "say", "escalate", "pen", "marker", "label", "caption", "clear"):
                return ActionResult(command=cmd, ok=True, elapsed_ms=(time.perf_counter() - t0) * 1000.0)

            if v == "wait":
                ms = max(0, min(10_000, int(a.get("ms", 200))))
                await asyncio.sleep(ms / 1000.0)
                return ActionResult(command=cmd, ok=True, elapsed_ms=(time.perf_counter() - t0) * 1000.0)

            if v == "move":
                px, py = self._map_xy(a["x"], a["y"], frame)
                await asyncio.to_thread(self._pointer_sync, [("move", px, py)])
            elif v == "click":
                px, py = self._map_xy(a["x"], a["y"], frame)
                btn = self._btn_num(a.get("button", "left"))
                cnt = max(1, int(a.get("count", 1)))
                await asyncio.to_thread(self._pointer_sync, [("move", px, py), ("click", btn, cnt)])
            elif v == "double_click":
                px, py = self._map_xy(a["x"], a["y"], frame)
                await asyncio.to_thread(self._pointer_sync, [("move", px, py), ("click", 1, 2)])
            elif v == "right_click":
                px, py = self._map_xy(a["x"], a["y"], frame)
                await asyncio.to_thread(self._pointer_sync, [("move", px, py), ("click", 3, 1)])
            elif v == "mouse_down":
                ops: list[tuple[str, int, int]] = []
                if a.get("x") is not None and a.get("y") is not None:
                    px, py = self._map_xy(a["x"], a["y"], frame)
                    ops.append(("move", px, py))
                ops.append(("down", self._btn_num(a.get("button", "left")), 0))
                await asyncio.to_thread(self._pointer_sync, ops)
            elif v == "mouse_up":
                ops = []
                if a.get("x") is not None and a.get("y") is not None:
                    px, py = self._map_xy(a["x"], a["y"], frame)
                    ops.append(("move", px, py))
                ops.append(("up", self._btn_num(a.get("button", "left")), 0))
                await asyncio.to_thread(self._pointer_sync, ops)
            elif v == "drag":
                x1, y1 = self._map_xy(a["x1"], a["y1"], frame)
                x2, y2 = self._map_xy(a["x2"], a["y2"], frame)
                steps = 12
                ops = [("move", x1, y1), ("down", 1, 0)]
                for i in range(1, steps + 1):
                    ix = int(round(x1 + (x2 - x1) * i / steps))
                    iy = int(round(y1 + (y2 - y1) * i / steps))
                    ops.append(("move_fast", ix, iy))
                ops.append(("up", 1, 0))
                await asyncio.to_thread(self._pointer_sync, ops)
            elif v in ("stroke", "circle", "ellipse"):
                if v == "stroke":
                    raw_pts = [self._map_xy(p[0], p[1], frame) for p in (a.get("points") or []) if len(p) >= 2]
                    curve = _catmull_rom_points([(float(px), float(py)) for px, py in raw_pts], samples_per_seg=8)
                elif v == "circle":
                    cx, cy = self._map_xy(a["cx"], a["cy"], frame)
                    rx_pt, _ = self._map_xy(float(a["cx"]) + float(a["r"]), a["cy"], frame)
                    r = max(2.0, abs(float(rx_pt - cx)))
                    segs = max(20, min(64, int(a.get("segments", 36))))
                    curve = [
                        (int(round(cx + r * math.cos(2 * math.pi * i / segs))), int(round(cy + r * math.sin(2 * math.pi * i / segs))))
                        for i in range(segs + 1)
                    ]
                else:
                    cx, cy = self._map_xy(a["cx"], a["cy"], frame)
                    rx_pt, _ = self._map_xy(float(a["cx"]) + float(a["rx"]), a["cy"], frame)
                    _, ry_pt = self._map_xy(a["cx"], float(a["cy"]) + float(a["ry"]), frame)
                    rx, ry = max(2.0, abs(float(rx_pt - cx))), max(2.0, abs(float(ry_pt - cy)))
                    rad = math.radians(float(a.get("angle", 0.0)))
                    ca, sa = math.cos(rad), math.sin(rad)
                    segs = max(20, min(64, int(a.get("segments", 36))))
                    curve = []
                    for i in range(segs + 1):
                        th = 2 * math.pi * i / segs
                        lx, ly = rx * math.cos(th), ry * math.sin(th)
                        curve.append((int(round(cx + lx * ca - ly * sa)), int(round(cy + lx * sa + ly * ca))))
                if len(curve) >= 2:
                    ops = [("move", curve[0][0], curve[0][1]), ("down", 1, 0)]
                    for pt in curve[1:]:
                        ops.append(("move_fast", pt[0], pt[1]))
                    ops.append(("up", 1, 0))
                    await asyncio.to_thread(self._pointer_sync, ops)
            elif v == "scroll":
                px, py = self._map_xy(a["x"], a["y"], frame)
                dx = int(a.get("dx", 0))
                dy = int(a.get("dy", 0))
                dx_ticks = 0
                dy_ticks = 0
                if dy != 0:
                    mag_y = max(1, min(20, abs(dy) if abs(dy) <= 20 else max(1, abs(dy) // 60)))
                    dy_ticks = mag_y if dy > 0 else -mag_y
                if dx != 0:
                    mag_x = max(1, min(20, abs(dx) if abs(dx) <= 20 else max(1, abs(dx) // 60)))
                    dx_ticks = mag_x if dx > 0 else -mag_x
                ops = [("move", px, py)]
                if dx_ticks != 0 or dy_ticks != 0:
                    ops.append(("scroll", dx_ticks, dy_ticks))
                await asyncio.to_thread(self._pointer_sync, ops)
            elif v == "type":
                await asyncio.to_thread(self._type_text_sync, str(a.get("text", "")))
            elif v in ("press", "hotkey"):
                await asyncio.to_thread(self._press_keys_sync, list(a.get("keys") or []))
            elif v == "open_app":
                await asyncio.to_thread(self._open_app_sync, str(a.get("text", "")))
            elif v == "open_url":
                await asyncio.to_thread(self._open_url_sync, str(a.get("text", "")))
            else:
                return ActionResult(command=cmd, ok=False, error=f"unsupported verb on Linux: {v}", elapsed_ms=(time.perf_counter() - t0) * 1000.0)

            return ActionResult(command=cmd, ok=True, elapsed_ms=(time.perf_counter() - t0) * 1000.0)
        except Exception as exc:
            return ActionResult(command=cmd, ok=False, error=str(exc), elapsed_ms=(time.perf_counter() - t0) * 1000.0)
