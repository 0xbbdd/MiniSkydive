"""Transparent click-through RGBA HUD ink overlay for Linux (GTK 3 + Cairo + PangoCairo).

Spawned by `linux/miniskydive_linux.py` via a Python interpreter with system PyGObject (`gi`),
using `GDK_BACKEND=x11` so `Gtk.WindowType.POPUP` with an RGBA visual + empty `cairo.Region()`
input shape renders anti-aliased strokes, translucent markers, positioned labels, and click
ripples above all windows on BOTH GNOME Wayland (XWayland) and X11 with 100% click-through
and zero opaque-black fullscreen artifacts.

stdin protocol (newline-delimited JSON)::

    {"op": "stroke", "shape": "pen"|"marker"|"path", "points": [[x, y], ...], "color": "#FF685C", "width": 5, "alpha": 0.92, "ttl_s": 10.0}
    {"op": "label", "x": 120, "y": 80, "text": "Click here", "color": "#38BDF8", "bg": true, "ttl_s": 10.0}
    {"op": "ripple", "x": 400, "y": 300, "color": "#22D3EE", "ttl_s": 0.45}
    {"op": "clear"}
    {"op": "bounds", "origin_x": 0, "origin_y": 0, "width": 1920, "height": 1200}
"""
from __future__ import annotations

import argparse
import json
import math
import os
import signal
import sys
import time
from typing import Any


def _hex_to_rgb(hex_color: str) -> tuple[float, float, float]:
    s = (hex_color or "#FF685C").strip().lstrip("#")
    if len(s) != 6:
        return (1.0, 0.41, 0.36)
    try:
        r = int(s[0:2], 16) / 255.0
        g = int(s[2:4], 16) / 255.0
        b = int(s[4:6], 16) / 255.0
        return (r, g, b)
    except ValueError:
        return (1.0, 0.41, 0.36)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--origin-x", type=int, default=0)
    ap.add_argument("--origin-y", type=int, default=0)
    ap.add_argument("--width", type=int, default=1920)
    ap.add_argument("--height", type=int, default=1080)
    args = ap.parse_args()

    try:
        import cairo
        import gi

        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        gi.require_version("Pango", "1.0")
        gi.require_version("PangoCairo", "1.0")
        from gi.repository import Gdk, GLib, Gtk, Pango, PangoCairo
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write(f"GTK3/Cairo overlay unavailable: {exc}\n")
        sys.stderr.flush()
        return 3

    screen = Gdk.Screen.get_default()
    if screen is None:
        sys.stderr.write("GTK3 overlay has no default Gdk.Screen\n")
        sys.stderr.flush()
        return 4
    visual = screen.get_rgba_visual()
    if visual is None or not screen.is_composited():
        sys.stderr.write("GTK3 overlay requires a composited RGBA visual\n")
        sys.stderr.flush()
        return 5

    bounds = {
        "ox": int(args.origin_x),
        "oy": int(args.origin_y),
        "w": max(1, int(args.width)),
        "h": max(1, int(args.height)),
    }
    items: list[dict[str, Any]] = []
    visible = {"on": False}
    tick_id = {"id": 0}
    stdin_buf = bytearray()

    win = Gtk.Window(type=Gtk.WindowType.POPUP)
    win.set_visual(visual)
    win.set_app_paintable(True)
    win.set_decorated(False)
    win.set_accept_focus(False)
    win.set_focus_on_map(False)
    win.set_skip_taskbar_hint(True)
    win.set_skip_pager_hint(True)
    win.set_keep_above(True)
    win.set_default_size(bounds["w"], bounds["h"])
    win.move(bounds["ox"], bounds["oy"])
    win.resize(bounds["w"], bounds["h"])

    area = Gtk.DrawingArea()
    win.add(area)

    def _apply_click_through() -> None:
        empty = cairo.Region()
        win.input_shape_combine_region(empty)
        gdk_win = win.get_window()
        if gdk_win is not None:
            gdk_win.input_shape_combine_region(empty, 0, 0)
            gdk_win.set_pass_through(True)

    def _draw_rounded_rect(cr, x: float, y: float, w: float, h: float, r: float) -> None:
        r = max(0.0, min(r, w / 2.0, h / 2.0))
        cr.new_sub_path()
        cr.arc(x + w - r, y + r, r, -math.pi / 2.0, 0.0)
        cr.arc(x + w - r, y + h - r, r, 0.0, math.pi / 2.0)
        cr.arc(x + r, y + h - r, r, math.pi / 2.0, math.pi)
        cr.arc(x + r, y + r, r, math.pi, 1.5 * math.pi)
        cr.close_path()

    def _on_draw(_widget, cr) -> bool:
        # Clear entire surface to 100% transparent alpha=0
        cr.save()
        cr.set_operator(cairo.OPERATOR_CLEAR)
        cr.paint()
        cr.restore()

        now = time.monotonic()
        w_lim = float(bounds["w"])
        h_lim = float(bounds["h"])

        for item in items:
            if now >= item["expiry"]:
                continue
            op = item["op"]
            r, g, b = _hex_to_rgb(item.get("color", "#FF685C"))

            if op == "stroke":
                pts = item.get("points") or []
                if len(pts) < 2:
                    continue
                alpha = float(item.get("alpha", 0.92))
                width = max(2.0, float(item.get("width", 5.0)))
                cr.save()
                cr.set_source_rgba(r, g, b, alpha)
                cr.set_line_width(width)
                cr.set_line_cap(cairo.LINE_CAP_ROUND)
                cr.set_line_join(cairo.LINE_JOIN_ROUND)
                cr.move_to(float(pts[0][0]), float(pts[0][1]))
                if len(pts) == 2:
                    cr.line_to(float(pts[1][0]), float(pts[1][1]))
                else:
                    for i in range(1, len(pts) - 1):
                        xc = (float(pts[i][0]) + float(pts[i + 1][0])) * 0.5
                        yc = (float(pts[i][1]) + float(pts[i + 1][1])) * 0.5
                        cr.curve_to(float(pts[i][0]), float(pts[i][1]), float(pts[i][0]), float(pts[i][1]), xc, yc)
                    cr.line_to(float(pts[-1][0]), float(pts[-1][1]))
                cr.stroke()
                cr.restore()

            elif op == "label":
                text = str(item.get("text") or "").strip()
                if not text:
                    continue
                cr.save()
                layout = PangoCairo.create_layout(cr)
                layout.set_font_description(Pango.FontDescription("Sans Bold 12"))
                layout.set_text(text, -1)
                tw, th = layout.get_pixel_size()
                pad_x, pad_y = 11.0, 6.0
                bw = tw + pad_x * 2.0
                bh = th + pad_y * 2.0
                lx = max(8.0, min(w_lim - bw - 8.0, float(item.get("x", 0))))
                ly = max(8.0, min(h_lim - bh - 8.0, float(item.get("y", 0))))
                if item.get("bg", True):
                    _draw_rounded_rect(cr, lx, ly, bw, bh, 8.0)
                    cr.set_source_rgba(0.067, 0.094, 0.153, 0.90)
                    cr.fill_preserve()
                    cr.set_source_rgba(r, g, b, 0.95)
                    cr.set_line_width(2.0)
                    cr.stroke()
                cr.move_to(lx + pad_x, ly + pad_y)
                if item.get("bg", True):
                    cr.set_source_rgba(0.973, 0.980, 0.988, 1.0)
                else:
                    cr.set_source_rgba(r, g, b, 1.0)
                PangoCairo.show_layout(cr, layout)
                cr.restore()

            elif op == "ripple":
                ttl = max(0.15, float(item.get("ttl_s", 0.45)))
                age = max(0.0, now - float(item.get("created_at", now)))
                prog = min(1.0, age / ttl)
                radius = 10.0 + prog * 26.0
                alpha = max(0.0, (1.0 - prog) * 0.9)
                cr.save()
                cr.set_source_rgba(r, g, b, alpha)
                cr.set_line_width(2.5)
                cr.arc(float(item.get("x", 0)), float(item.get("y", 0)), radius, 0.0, 2.0 * math.pi)
                cr.stroke()
                cr.restore()

        return False

    area.connect("draw", _on_draw)

    def _sync_visibility() -> None:
        if items:
            if not visible["on"]:
                win.move(bounds["ox"], bounds["oy"])
                win.resize(bounds["w"], bounds["h"])
                win.show_all()
                _apply_click_through()
                visible["on"] = True
            area.queue_draw()
            if tick_id["id"] == 0:
                tick_id["id"] = GLib.timeout_add(40, _on_tick)
        else:
            if visible["on"]:
                win.hide()
                visible["on"] = False
            if tick_id["id"] != 0:
                GLib.source_remove(tick_id["id"])
                tick_id["id"] = 0

    def _on_tick() -> bool:
        now = time.monotonic()
        before = len(items)
        has_ripple = any(it.get("op") == "ripple" for it in items)
        items[:] = [it for it in items if now < it["expiry"]]
        if not items:
            tick_id["id"] = 0
            _sync_visibility()
            return False
        if len(items) != before or has_ripple:
            area.queue_draw()
        return True

    def _handle_cmd(cmd: dict[str, Any]) -> None:
        op = str(cmd.get("op") or "").lower()
        now = time.monotonic()
        if op == "clear":
            items.clear()
            _sync_visibility()
            return
        if op == "bounds":
            bounds["ox"] = int(cmd.get("origin_x", bounds["ox"]))
            bounds["oy"] = int(cmd.get("origin_y", bounds["oy"]))
            bounds["w"] = max(1, int(cmd.get("width", bounds["w"])))
            bounds["h"] = max(1, int(cmd.get("height", bounds["h"])))
            if visible["on"]:
                win.move(bounds["ox"], bounds["oy"])
                win.resize(bounds["w"], bounds["h"])
                _apply_click_through()
            return
        if op in ("stroke", "label"):
            ttl_s = max(1.0, min(25.0, float(cmd.get("ttl_s", 10.0))))
            expiry = now + ttl_s
            for existing in items:
                if existing.get("op") in ("stroke", "label"):
                    existing["expiry"] = max(existing["expiry"], expiry)
            rec = dict(cmd)
            rec["created_at"] = now
            rec["expiry"] = expiry
            items.append(rec)
            _sync_visibility()
            return
        if op == "ripple":
            ttl_s = max(0.15, min(2.0, float(cmd.get("ttl_s", 0.45))))
            rec = dict(cmd)
            rec["created_at"] = now
            rec["ttl_s"] = ttl_s
            rec["expiry"] = now + ttl_s
            items.append(rec)
            _sync_visibility()

    def _on_stdin(_source, condition) -> bool:
        if condition & (GLib.IO_ERR | GLib.IO_NVAL):
            Gtk.main_quit()
            return False
        try:
            chunk = os.read(0, 65536)
        except BlockingIOError:
            return True
        except OSError:
            Gtk.main_quit()
            return False
        if not chunk:
            Gtk.main_quit()
            return False
        stdin_buf.extend(chunk)
        while b"\n" in stdin_buf:
            idx = stdin_buf.index(b"\n")
            raw_line = bytes(stdin_buf[:idx])
            del stdin_buf[: idx + 1]
            text = raw_line.decode("utf-8", "replace").strip()
            if not text:
                continue
            try:
                _handle_cmd(json.loads(text))
            except Exception:  # noqa: BLE001
                pass
        return True

    os.set_blocking(0, False)
    GLib.io_add_watch(0, GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR, _on_stdin)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, Gtk.main_quit)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, Gtk.main_quit)

    os.write(1, b"INK_OK\n")
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
