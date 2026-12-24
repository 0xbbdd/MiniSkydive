"""MiniSkydive Linux companion rich UI mixin, aligned with the macOS & Windows floating bar and grouped forms."""
from __future__ import annotations

import json
import math
import threading
import time
import urllib.request
import webbrowser
from typing import Any

from PIL import Image

if __package__:
    from . import ui_theme as theme
    from .ui_i18n import resolve_language, status_label_text, tr
else:
    import ui_theme as theme
    from ui_i18n import resolve_language, status_label_text, tr

from skydive_agent.actions.linux_executor import check_linux_permissions

DIALECTS = {
    "deepseek": ("http://127.0.0.1:8000/v1", ""),
    "openai_realtime": ("wss://api.openai.com/v1/realtime", "gpt-4o-realtime-preview"),
    "gemini_live": (
        "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent",
        "gemini-2.0-flash-live-001",
    ),
}


def _photo(image: Image.Image) -> Any:
    # Import only on desktop Tk. Headless tests do not require Tcl/Tk.
    from PIL import ImageTk

    return ImageTk.PhotoImage(image)


def _set_image(widget: Any, image: Image.Image) -> None:
    widget.photo = _photo(image)
    widget.configure(image=widget.photo)


def _bind_click(widget: Any, command: Any) -> None:
    widget.configure(cursor="hand2", takefocus=True)
    widget.bind(
        "<ButtonRelease-1>",
        lambda e: command() if 0 <= e.x < widget.winfo_width() and 0 <= e.y < widget.winfo_height() else None,
    )
    for seq in ("<Return>", "<space>"):
        widget.bind(seq, lambda _e: command())


class _Spring:
    """Damped spring motion with time-based stepping so slow Tk ticks never overshoot."""

    def __init__(self, start: float = 0.0) -> None:
        self.value = self.target = float(start)
        self.speed = 0.0

    def advance(self, dt: float) -> bool:
        if self.value == self.target and not self.speed:
            return False
        decay = math.exp(-19.0 * dt)
        sin_v, cos_v = math.sin(17.0 * dt), math.cos(17.0 * dt)
        x = self.value - self.target
        y = (self.speed + 19.0 * x) / 17.0
        self.value = self.target + decay * (x * cos_v + y * sin_v)
        self.speed = decay * (self.speed * cos_v - (17.0 * x + 19.0 * y) * sin_v)
        if abs(self.value - self.target) + abs(self.speed) * 0.04 < 0.002:
            self.value, self.speed = self.target, 0.0
        return True


class RichLinuxUIMixin:
    def _palette(self) -> dict[str, str]:
        self._appearance = theme.resolve_theme(self.theme_pref)
        light = self._appearance == "light"
        self._bar_opacity = 0.96 if light else 0.94
        self._window_opacity = 0.98 if light else 0.96
        return theme.PALETTES[self._appearance]

    def _lang(self) -> str:
        return resolve_language(self.ui_language_pref)

    def _t(self, key: str, **fmt: Any) -> str:
        return tr(self._lang(), key, **fmt)

    def _font(self, px: float = 13, *, bold: bool = False, mono: bool = False) -> tuple[str, int, str]:
        if mono:
            face = getattr(self, "_mono_face", "Monospace")
        elif self._lang() == "zh-CN":
            face = getattr(self, "_chinese_face", "Sans")
        else:
            face = getattr(self, "_latin_face", "Sans")
        return face, -self._sp(px), "bold" if bold else "normal"

    def _type(self, text: str, size: float, color: str, *, bold: bool = False, mono: bool = False) -> Image.Image:
        return theme.typography(
            text,
            self._sp(size),
            color,
            bold=bold,
            mono=mono,
            appearance=getattr(self, "_appearance", "dark"),
        )

    def _label(
        self,
        parent: Any,
        text: str = "",
        size: float = 13,
        *,
        color: str = "fg",
        bold: bool = False,
        mono: bool = False,
        **kw: Any,
    ) -> Any:
        label = self.tk.Label(
            parent,
            text=text,
            font=self._font(size, bold=bold, mono=mono),
            bg=parent["bg"],
            fg=self.p.get(color, color),
            bd=0,
            padx=0,
            pady=0,
            highlightthickness=0,
            **kw,
        )
        if text and len(text) <= 96 and "compound" not in kw and "\n" not in text:
            title = self._type(text, size, label["fg"], bold=bold, mono=mono)
            if title.width <= kw.get("wraplength", title.width):
                _set_image(label, title)
        return label

    def _frame(self, parent: Any, **kw: Any) -> Any:
        return self.tk.Frame(parent, bg=parent["bg"], **kw)

    def _rule(self, parent: Any, pad: int = 0) -> None:
        self.tk.Frame(parent, bg=self.p["line"], height=1).pack(fill="x", padx=pad)

    def _panel(
        self,
        parent: Any,
        radius: int = 14,
        *,
        surface: str = "card_bg",
        edge: str | None = None,
        inset: int = 14,
        top: int = 4,
    ) -> Any:
        """Grouped rounded surface whose content determines height."""
        sp, p = self._sp, self.p
        frame = self._frame(parent)
        frame.pack(fill="x")
        backing = self._label(frame)
        backing.place(relwidth=1, relheight=1)
        content = self.tk.Frame(frame, bg=p[surface])
        content.pack(fill="x", padx=sp(inset), pady=sp(top))

        def paint(e: Any) -> None:
            if e.width <= 1 or e.height <= 1:
                return
            height = min(e.height, sp(2 * radius + 4))
            image = theme.rounded(
                e.width,
                height,
                sp(radius),
                p[surface],
                edge=edge,
                stroke=1.2 * self.dpi_scale if edge else 1.0,
                background=frame["bg"],
            )
            if height < e.height:
                middle = height // 2
                expanded = Image.new("RGBA", (e.width, e.height))
                expanded.paste(image.crop((0, 0, e.width, middle)))
                expanded.paste(
                    image.crop((0, middle, e.width, middle + 1)).resize(
                        (e.width, e.height - height), Image.Resampling.NEAREST
                    ),
                    (0, middle),
                )
                expanded.paste(image.crop((0, middle, e.width, height)), (0, e.height - height + middle))
                image = expanded
            _set_image(backing, image)

        frame.bind("<Configure>", paint)
        return content

    def _button(
        self,
        parent: Any,
        text: str,
        command: Any,
        *,
        kind: str = "secondary",
        size: float = 12,
        icon: str | None = None,
    ) -> Any:
        p, sp = self.p, self._sp
        primary = kind == "primary"
        text_only = kind in ("link", "danger", "quiet")
        fg = {
            "link": p["action"],
            "danger": p["rose"],
            "quiet": p["secondary"],
            "primary": "#FFFFFF",
        }.get(kind, p["fg"])
        btn = self._label(parent, text, size, color=fg, bold=primary, compound="center")
        _bind_click(btn, command)
        h = sp(28 if not text_only else 23)
        title = self._type(text, size, fg, bold=primary) if text else None
        w = (title.width if title else 0) + sp(24 if not text_only else 10)
        btn.configure(compound="none")
        if icon:
            w = h
        normal = p["blue"] if primary else (parent["bg"] if text_only else p["selected"])

        def redraw(active: bool = False) -> None:
            fill = theme.blend_hex("#FFFFFF" if primary else p["fg"], normal, 0.12) if active else normal
            if text_only and not active:
                bg = Image.new("RGBA", (w, h), parent["bg"])
            else:
                bg = theme.rounded(w, h, h // 2, fill, background=parent["bg"])
            if icon:
                glyph = theme.render_icon(icon, sp(17), fg)
                bg.alpha_composite(glyph, ((w - glyph.width) // 2, (h - glyph.height) // 2))
            if title:
                bg.alpha_composite(title, ((w - title.width) // 2, (h - title.height) // 2))
            _set_image(btn, bg)

        for seq in ("<Enter>", "<FocusIn>"):
            btn.bind(seq, lambda _e: redraw(True))
        for seq in ("<Leave>", "<FocusOut>"):
            btn.bind(seq, lambda _e: redraw())
        redraw()
        return btn

    def _segmented(self, parent: Any, options: list[tuple[str, str]], value: str, command: Any) -> Any:
        p, sp = self.p, self._sp
        h = sp(27)
        selected = [i for i, (val, _) in enumerate(options) if val == value]
        current = selected[0] if selected else 0
        box = self._frame(parent, height=h, takefocus=True)
        backing = self._label(box)
        labels = [
            self._label(box, text, 12, bold=i == current, color="fg" if i == current else "secondary")
            for i, (_, text) in enumerate(options)
        ]
        widths = [
            max(lbl.winfo_reqwidth(), self._type(text, 12, p["fg"], bold=True).width) + sp(20)
            for lbl, (_, text) in zip(labels, options)
        ]
        w = sum(widths) + sp(4)
        box.configure(width=w)
        backing.place(x=0, y=0, width=w, height=h)
        image = theme.rounded(w, h, h // 2, p["control"], background=parent["bg"])
        x = sp(2)
        for i, ((val, _), label, width) in enumerate(zip(options, labels, widths)):
            if i == current:
                button = theme.rounded(width, h - 2 * sp(2), (h - 2 * sp(2)) // 2, p["selected"])
                image.alpha_composite(button, (x, sp(2)))
            label.configure(bg=p["selected"] if i == current else p["control"], cursor="hand2")
            label.place(x=x + sp(8), y=h // 2, anchor="w", width=width - 2 * sp(8), height=h - 2 * sp(5))
            label.bind("<Button-1>", lambda _e, v=val: command(v) if v != value else None)
            x += width

        def pick(e: Any) -> None:
            right = sp(2)
            for i, width in enumerate(widths):
                right += width
                if e.x < right:
                    if i != current:
                        command(options[i][0])
                    break

        backing.configure(cursor="hand2")
        backing.bind("<Button-1>", pick)
        _set_image(backing, image)
        box.bind("<Left>", lambda _e: command(options[(current - 1) % len(options)][0]))
        box.bind("<Right>", lambda _e: command(options[(current + 1) % len(options)][0]))
        box.pack(side="right")
        return box

    def _switch(self, parent: Any, attr: str) -> None:
        sp, p = self._sp, self.p
        switch = self._label(parent)

        def draw() -> None:
            _set_image(
                switch,
                theme.render_switch(
                    sp(39),
                    sp(23),
                    is_on=bool(getattr(self, attr)),
                    accent_hex=p["green"],
                    off_hex=p["switch_off"],
                    bg_hex=parent["bg"],
                ),
            )

        def toggle() -> None:
            value = not bool(getattr(self, attr))
            setattr(self, attr, value)
            if attr == "virtual_cursor_enabled":
                if not value:
                    self._clear_virtual_cursor()
                self._save_settings_fn({"virtual_cursor": value})
                self._post_config({"virtual_cursor": value})
            else:
                self._save_settings_fn({attr: value})
                self._clear_rich_caption()
            draw()

        draw()
        _bind_click(switch, toggle)
        switch.pack(side="right")

    def _status_visual(self, raw_status: str) -> tuple[str, str, bool, bool]:
        p = self.p
        low = raw_status.lower().strip()
        if low in ("connecting", "reconnecting", "offline"):
            return self._t("st_" + low), p["amber" if low == "connecting" else "rose"], False, False
        busy = getattr(self, "_backend_working", False) or any(t["state"] == "active" for t in self.tasks_history)
        if low in ("idle", "listening", "paused", "live") and busy:
            low = "working"
        if not self.live_on and low in ("idle", "live", "listening", "paused"):
            low = "paused"
        text = status_label_text(self._lang(), low)
        if low == "paused":
            return text, p["secondary"], False, False
        if low == "hearing":
            return text, p["cyan_text"], busy, True
        for tokens, color in (
            (("plan", "think"), "action"),
            (("search", "recall", "action", "working"), "cyan_text"),
            (("tool", "bash"), "amber"),
        ):
            if any(token in low for token in tokens):
                return text, p[color], True, self.live_on
        return text, p["cyan_text" if busy else "emerald"], busy, self.live_on

    def _work_area(self) -> tuple[int, int, int, int]:
        return (self.origin_x, self.origin_y, self.origin_x + self.screen_w, self.origin_y + self.screen_h)

    def _try_set_alpha(self, win: Any, alpha: float) -> None:
        try:
            win.attributes("-alpha", max(0.2, min(1.0, float(alpha))))
        except Exception:
            pass

    def _build_rich_floating_bar(self) -> None:
        from tkinter import font

        tk, sp, root = self.tk, self._sp, self.root
        try:
            families = set(font.families(root))
        except Exception:
            families = set()
        self._latin_face = next((f for f in ("Noto Sans", "Ubuntu", "Cantarell", "DejaVu Sans") if f in families), "Sans")
        self._chinese_face = next(
            (f for f in ("Noto Sans CJK SC", "Noto Sans SC", "WenQuanYi Micro Hei", self._latin_face) if f in families),
            "Sans",
        )
        self._mono_face = next(
            (f for f in ("JetBrains Mono", "Ubuntu Mono", "DejaVu Sans Mono", "Liberation Mono") if f in families),
            "Monospace",
        )
        self.p = self._palette()
        self._drawer_win = self._reply_win = self._settings_win = self._history_win = None
        self._active_drawer = self._caption_win = self._tip = self._tip_timer = None
        self._form = None
        self._cached_linux_perms: dict[str, Any] | None = None
        self._perms_loading = False
        self._last_wave = 0.0
        self._last_bar = None
        self._dragging = False
        self._reachable = False
        self._area = self._work_area()
        left, top, right, bottom = self._area
        self._bar_w, self._bar_h = min(sp(560), max(sp(360), right - left - sp(24))), sp(52)
        self._bar_xy = ((right + left - self._bar_w) // 2, max(top + sp(16), bottom - self._bar_h - sp(48)))
        root.configure(bg=self.p["bar_bg"])
        self._try_set_alpha(root, self._bar_opacity)
        root.geometry(f"{self._bar_w}x{self._bar_h}+{self._bar_xy[0]}+{self._bar_xy[1]}")
        self.bar_canvas = tk.Canvas(root, highlightthickness=0, bd=0, bg=self.p["bar_bg"])
        self.bar_canvas.pack(fill="both", expand=True)
        self.bar_canvas.bind("<ButtonPress-1>", self._on_drag_start)
        self.bar_canvas.bind("<B1-Motion>", self._on_drag_move)
        self._draft = tk.StringVar(master=root)
        self.entry = tk.Entry(
            root,
            textvariable=self._draft,
            relief="flat",
            highlightthickness=0,
            bd=0,
            font=self._font(14),
        )
        self._bind_entry_shortcuts(self.entry)
        self._placeholder = self._label(root, size=14, anchor="w")
        self._placeholder.configure(cursor="xterm")
        self._placeholder.bind("<Button-1>", self._focus_entry)
        self.entry.bind("<Button-1>", self._focus_entry)
        self.entry.bind("<Return>", self._rich_submit_entry)
        self.entry.bind("<FocusIn>", lambda _e: self._redraw_rich_bar())
        self.entry.bind("<FocusOut>", lambda _e: self._redraw_rich_bar())
        self._draft.trace_add("write", lambda *_: self._redraw_rich_bar())
        self._anim_timer = None
        self._tool_x, self._tool_size = _Spring(), _Spring()
        self._hover_tool = None
        root.bind("<Destroy>", self._cancel_animation, add="+")
        root.bind("<Configure>", self._on_root_configure, add="+")
        root.bind("<Escape>", lambda _e: self._on_stop_clicked())
        root.bind("<Control-space>", lambda _e: self._toggle_mic())
        root.bind("<Control-comma>", lambda _e: self._open_settings_dialog())
        self._tools: dict[str, tuple[Any, str]] = {}
        for name, icon, action in (
            ("ink", "pen", lambda: self._toggle_drawer("ink")),
            ("api", "key", lambda: self._toggle_drawer("api")),
            ("activity", "list", lambda: self._toggle_drawer("activity")),
            ("settings", "gear", self._open_settings_dialog),
        ):
            label = self._label(root)
            _bind_click(label, action)
            label.bind("<Enter>", lambda _e, n=name: self._tool_hover(n, True))
            label.bind("<Leave>", lambda _e, n=name: self._tool_hover(n, False))
            label.bind("<FocusIn>", lambda _e: self._aim_tools())
            label.bind("<FocusOut>", lambda _e: self._aim_tools())
            self._tools[name] = (label, icon)
        self._action = self._label(root, size=12, color="#FFFFFF", bold=True, compound="center")
        _bind_click(
            self._action,
            lambda: self._rich_submit_entry() if self._draft.get().strip() else self._on_stop_clicked(),
        )
        self._mic = tk.Canvas(root, highlightthickness=0, bd=0)
        _bind_click(self._mic, self._toggle_mic)
        self._mic.bind("<ButtonPress-1>", self._on_drag_start)
        self._mic.bind("<B1-Motion>", self._on_drag_move)
        self._mic.bind(
            "<ButtonRelease-1>",
            lambda e: self._toggle_mic()
            if not self._dragging and 0 <= e.x < self._mic.winfo_width() and 0 <= e.y < self._mic.winfo_height()
            else None,
        )
        self._mic.bind("<FocusIn>", lambda _e: self._redraw_rich_bar())
        self._mic.bind("<FocusOut>", lambda _e: self._redraw_rich_bar())
        self._redraw_rich_bar()

    def _aim_tools(self) -> None:
        focused = self.root.focus_get()
        keyboard = next((name for name, (label, _) in self._tools.items() if label == focused), None)
        selected = self._hover_tool or keyboard or self._active_drawer
        self._tool_size.target = float(bool(selected))
        if selected:
            self._tool_x.target = float(list(self._tools).index(selected))
            if self._tool_size.value == 0:
                self._tool_x.value = self._tool_x.target
        self._animate_tools()

    def _paint_tools(self) -> None:
        sp, p = self._sp, self.p
        step, h = sp(32), sp(32)
        strip = self._bar_material.crop(
            (self._tool_left, (self._bar_h - h) // 2, self._tool_left + len(self._tools) * step, (self._bar_h - h) // 2 + h)
        )
        size = max(0.0, self._tool_size.value)
        if size > 0.01:
            speed = self._tool_x.speed
            stretch = min(0.42, abs(speed) * 0.023)
            height = max(2, round(sp(29) * (0.68 + 0.32 * size - stretch * 0.25)))
            width = max(2, round(height * (1 + stretch)))
            center = (0.5 + self._tool_x.value - speed * 0.004) * step
            fill = theme.blend_hex(
                p["action"] if self._active_drawer else p["fg"],
                p["bar_bg"],
                (0.22 if self._active_drawer else 0.14) * size,
            )
            bubble = theme.rounded(width, height, height // 2, fill)
            strip.alpha_composite(bubble, (round(center - width / 2), (h - height) // 2))
        for i, (name, (label, icon)) in enumerate(self._tools.items()):
            color = p["fg" if name == self._hover_tool else "secondary"]
            if name == self._active_drawer:
                color = p["action"]
            if getattr(label, "glyph_color", None) != color:
                label.glyph_color = color
                label.glyph = theme.render_icon(icon, sp(17), color)
            piece = strip.crop((i * step, 0, (i + 1) * step, h))
            piece.alpha_composite(label.glyph, ((step - label.glyph.width) // 2, (h - label.glyph.height) // 2))
            _set_image(label, piece)

    def _tool_hover(self, name: str, hover: bool) -> None:
        self._hover_tool = name if hover else None
        self._aim_tools()
        if self._tip_timer:
            self.root.after_cancel(self._tip_timer)
            self._tip_timer = None
        if self._tip:
            self._tip.destroy()
            self._tip = None

        def show_tip() -> None:
            self._tip_timer = None
            label = self._tools[name][0]
            win = self._tip = self._floating_window(interactive=False)
            inner = self._panel(win, radius=7, inset=9, top=5, edge=self.p["border"])
            self._label(inner, self._t("tip_" + name), 12).pack()
            win.update_idletasks()
            x = min(
                self._area[2] - win.winfo_reqwidth(),
                label.winfo_rootx() + (label.winfo_width() - win.winfo_reqwidth()) // 2,
            )
            y = self._bar_xy[1] - win.winfo_reqheight() - self._sp(6)
            win.geometry(f"+{max(self._area[0], x)}+{max(self._area[1], y)}")
            win.deiconify()

        if hover and not self._active_drawer:
            self._tip_timer = self.root.after(480, show_tip)

    def _redraw_rich_bar(self) -> None:
        sp, p, w, h = self._sp, self.p, self._bar_w, self._bar_h
        text, accent, busy, wave = self._status_visual(self.status_label)
        focused = self.root.focus_get() == self.entry
        filled = bool(self._draft.get().strip())
        self.task_active = busy
        key = (
            text,
            accent,
            busy,
            wave,
            focused,
            filled,
            bool(self._draft.get()),
            self._lang(),
            self.live_on,
            self._active_drawer,
            self.root.focus_get() == self._mic,
            p["bar_bg"],
        )
        if key == self._last_bar:
            return
        self._last_bar = key
        mic_focused = self.root.focus_get() == self._mic
        hot = focused or self.status_label.lower() == "hearing"
        self.root.configure(bg=p["bar_bg"])
        self._try_set_alpha(self.root, self._bar_opacity)
        edge_col = p["sky"] if hot else p["border"]
        bar = theme.rounded(w, h, sp(14), p["bar_bg"], edge=edge_col, stroke=1.25 * self.dpi_scale, background=p["bar_bg"])
        canvas = self.bar_canvas
        canvas.configure(bg=p["bar_bg"])
        canvas.delete("all")
        self._bar_material = bar
        canvas.photo = _photo(bar)
        self._bar_image_id = canvas.create_image(0, 0, anchor="nw", image=canvas.photo)
        divider = w - sp(146)
        canvas.create_line(divider, sp(15), divider, h - sp(15), fill=theme.blend_hex(p["fg"], p["bar_bg"], 0.14))
        self._tool_left = divider + sp(8)
        self._paint_tools()
        self._aim_tools()
        for i, (label, _) in enumerate(self._tools.values()):
            label.place(x=self._tool_left + i * sp(32), y=(h - sp(32)) // 2)

        mic = self._mic
        mic.delete("all")
        title = self._type(text, 12 if text.isascii() else 13, accent, bold=True)
        mw, mh = title.width + sp(52), sp(36)
        mic.configure(width=mw, height=mh, bg=p["bar_bg"])
        mic.place(x=sp(9), y=h // 2, anchor="w")
        opacity = 0.14 if self._appearance == "dark" else 0.10
        fill = theme.blend_hex(accent, p["bar_bg"], 0.25 if mic_focused else opacity)
        pill = bar.crop((sp(9), (h - mh) // 2, sp(9) + mw, (h - mh) // 2 + mh))
        pill.alpha_composite(theme.rounded(mw, mh, mh // 2, fill))
        if not wave:
            icon = "mic_off" if not self.live_on else "rerun"
            glyph = theme.render_icon(icon, sp(17), accent)
            pill.alpha_composite(glyph, (sp(10), (mh - glyph.height) // 2))
        pill.alpha_composite(title, (sp(40), (mh - title.height) // 2))
        mic.photo = _photo(pill)
        mic.create_image(0, 0, anchor="nw", image=mic.photo)
        self._wave_color = accent if wave else None
        self._last_wave = 0.0
        self._tick_rich_waveform()

        end = divider - sp(10)
        if filled or busy:
            a = self._action
            a.configure(text="" if filled else self._t("btn_stop"), compound="none", bg=p["bar_bg"])
            aw = sp(30 if filled else 65)
            action = theme.rounded(aw, sp(30), sp(15), p["blue"] if filled else "#FF375F", background=p["bar_bg"])
            if filled:
                glyph = theme.render_icon("send", sp(19), "#FFFFFF")
                action.alpha_composite(glyph, ((aw - glyph.width) // 2, (action.height - glyph.height) // 2))
            else:
                stop = self._type(self._t("btn_stop"), 12, "#FFFFFF", bold=True)
                offset = (aw - stop.width - sp(12)) // 2
                action.alpha_composite(
                    theme.rounded(sp(7), sp(7), sp(2), "#FFFFFF"),
                    (offset, (action.height - sp(7)) // 2),
                )
                action.alpha_composite(stop, (offset + sp(12), (action.height - stop.height) // 2))
            _set_image(a, action)
            a.place(x=end, y=h // 2, anchor="e")
            end -= aw + sp(7)
        else:
            self._action.place_forget()

        start = mw + sp(20)
        position = dict(x=start, y=h // 2, anchor="w", width=max(1, end - start), height=sp(28))
        self.entry.configure(
            font=self._font(14),
            bg=p["bar_bg"],
            fg=p["fg"],
            insertbackground=p["action"],
            selectbackground=p["accent"],
            selectforeground="white",
        )
        self.entry.place(**position)
        if self._draft.get() or focused:
            self._placeholder.place_forget()
        else:
            hint = "bar_placeholder_busy" if busy else "bar_placeholder" if self.live_on else "bar_placeholder_paused"
            self._placeholder.configure(text=self._t(hint), bg=p["bar_bg"], fg=p["muted"])
            prompt = self._type(self._t(hint), 14, p["muted"])
            if prompt.width > position["width"]:
                prompt = self._type(self._t(hint), 13, p["muted"])
            _set_image(self._placeholder, prompt)
            self._placeholder.place(**position)
            self._placeholder.lift()

    def _cancel_animation(self, event: Any) -> None:
        if event.widget is self.root:
            for timer in (self._anim_timer, self._tip_timer):
                if timer is not None:
                    try:
                        self.root.after_cancel(timer)
                    except Exception:
                        pass
            self._anim_timer = self._tip_timer = None

    def _animate_tools(self) -> None:
        if self._anim_timer is None:
            self._animation_time = time.monotonic()
            self._anim_timer = self.root.after(16, self._step_tool_animation)

    def _step_tool_animation(self) -> None:
        self._anim_timer = None
        now = time.monotonic()
        dt = max(0.004, min(0.08, now - self._animation_time))
        self._animation_time = now
        moved = [s.advance(dt) for s in (self._tool_x, self._tool_size)]
        if any(moved):
            self._paint_tools()
            self._anim_timer = self.root.after(16, self._step_tool_animation)

    def _tick_rich_waveform(self) -> None:
        t = time.monotonic()
        if not getattr(self, "_wave_color", None) or t - self._last_wave < 0.075:
            return
        self._last_wave = t
        self._mic.delete("wave")
        hearing = self.status_label.lower() == "hearing"
        for i, weight in enumerate((0.55, 1.0, 0.82, 0.50)):
            wave = abs(math.sin(t * (10.0 if hearing else 3.2) + i * 1.1))
            half = max(1, self._sp((3.8 + wave * 2.7 + (2.0 if hearing else 0.0)) * weight) - 1)
            x, y = self._sp(12 + i * 4.6), self._sp(18)
            self._mic.create_line(
                x, y - half, x, y + half, fill=self._wave_color, width=self._sp(2.4), capstyle="round", tags="wave"
            )

    def _rich_submit_entry(self, _event: Any = None) -> None:
        text = self._draft.get().strip()
        if text and self._send_task(text):
            self._draft.set("")

    def _send_task(self, text: str) -> bool:
        if self._post_net("json", {"type": "input.text.append", "data": {"text": text}}):
            return True
        self._show_reply_card(self._t("msg_not_sent"), is_warning=True)
        return False

    def _rich_on_drag_move(self, event: Any) -> None:
        left, top, right, bottom = self._area
        x = min(max(left, event.x_root - self._drag_origin[0]), right - self._bar_w)
        y = min(max(top, event.y_root - self._drag_origin[1]), bottom - self._bar_h)
        if not self._dragging and math.dist(self._bar_xy, (x, y)) < self._sp(3):
            return
        self._dragging = True
        self._bar_xy = (x, y)
        self.root.geometry(f"+{x}+{y}")
        self._position_cards()

    def _floating_window(self, *, interactive: bool = False) -> Any:
        win = self.tk.Toplevel(self.root)
        win.withdraw()
        if interactive:
            # Keep interactive drawers WM-managed (with Motif borderless hints) so Linux
            # window managers allow keyboard focus and CJK IME inside text entries.
            if callable(getattr(win, "resizable", None)):
                win.resizable(False, False)
            win.attributes("-topmost", True)
            win.bind("<Map>", lambda e: self._apply_borderless(win) if e.widget is win else None)
        else:
            win.overrideredirect(True)
            win.attributes("-topmost", True)
        win.configure(bg=self.p["bar_bg"])
        self._try_set_alpha(win, self._bar_opacity)
        return win

    def _apply_borderless(self, win: Any) -> None:
        fn = getattr(self, "_set_borderless_fn", None)
        if callable(fn) and win.winfo_id():
            fn(int(win.winfo_id()))

    def _on_root_configure(self, event: Any) -> None:
        if event.widget is not self.root or self._dragging:
            return
        try:
            rx, ry = int(self.root.winfo_x()), int(self.root.winfo_y())
        except Exception:
            return
        if (rx, ry) != self._bar_xy and (rx != 0 or ry != 0):
            self._bar_xy = (rx, ry)
            self._position_cards()

    def _position_cards(self) -> None:
        try:
            if not getattr(self, "_dragging", False) and getattr(self, "root", None) is not None:
                rx, ry = int(self.root.winfo_x()), int(self.root.winfo_y())
                if rx != 0 or ry != 0:
                    self._bar_xy = (rx, ry)
        except Exception:
            pass
        x, y = self._bar_xy
        left, top, right, bottom = self._area
        gap = self._sp(12)
        above, below = y, y + self._bar_h
        for win in (self._drawer_win, self._reply_win, self._caption_win):
            if win is None:
                continue
            w = win.winfo_reqwidth() if win is self._caption_win else self._bar_w
            h = win.winfo_reqheight()
            px = max(left, min(right - w, x + (self._bar_w - w) // 2))
            if above - top >= h + gap or above - top >= bottom - below:
                py = above = max(top, above - h - gap)
            else:
                py = min(bottom - h, below + gap)
                below = py + h
            win.geometry(f"{w}x{h}+{px}+{py}")

    def _show_card(self, win: Any) -> None:
        win.update_idletasks()
        self._position_cards()
        win.deiconify()
        win.lift()

    def _close_drawer(self) -> None:
        if self._drawer_win is not None:
            self._drawer_win.destroy()
        self._drawer_win = self._active_drawer = None
        if not self._settings_win:
            self._form = None
        self._position_cards()
        self._redraw_rich_bar()

    def _toggle_drawer(self, kind: str) -> None:
        same = self._active_drawer == kind
        self._tool_hover(kind, False)
        self._close_drawer()
        if same:
            return
        if kind == "api" and self._settings_win:
            self._open_rich_settings_dialog(active_tab="api")
            return
        self._active_drawer = kind
        self._drawer_win = self._floating_window(interactive=(kind == "api"))
        self._drawer_win.bind("<Escape>", lambda _e: self._close_drawer())
        self._redraw_rich_bar()
        if kind == "api":
            self._start_form()
        self._draw_drawer()

    def _card_header(self, parent: Any, title: str, close: Any, accent: str) -> Any:
        row = self._frame(parent)
        row.pack(fill="x", pady=(0, self._sp(5)))
        self._label(row, title, 13, bold=True, color=accent).pack(side="left")
        self._button(row, "", close, kind="quiet", icon="close").pack(side="right")
        return row

    def _draw_drawer(self) -> None:
        win, kind, sp, t = self._drawer_win, self._active_drawer, self._sp, self._t
        if win is None or not kind:
            return
        for child in win.winfo_children():
            child.destroy()
        win.configure(bg=self.p["bar_bg"])
        card = self._panel(win, 16, surface="bar_bg", edge=self.p["border"], inset=18, top=12)
        active = any(item["state"] == "active" for item in self.tasks_history)
        title = {
            "ink": "tip_ink",
            "api": "drawer_api_title",
            "activity": "drawer_act_active" if active else "drawer_act_title",
        }[kind]
        header = self._card_header(card, t(title), self._close_drawer, "action")
        if kind == "ink":
            row = self._frame(card)
            row.pack(fill="x", pady=(sp(6), sp(3)))
            for key, attr in (
                ("lbl_virtual_cursor", "virtual_cursor_enabled"),
                ("lbl_bottom_caption", "route_replies_to_captions"),
            ):
                group = self._frame(row)
                group.pack(side="left", padx=(0, sp(18)))
                self._label(group, t(key), 12).pack(side="left", padx=(0, sp(8)))
                self._switch(group, attr)
            self._button(row, t("btn_clear_ink"), self._clear_ink).pack(side="right")
        elif kind == "activity":
            self._button(header, t("btn_quit"), self._quit_app, kind="danger").pack(side="right", padx=sp(5))
            self._button(header, t("btn_full_history"), self._open_history_window, kind="link").pack(side="right")
            if not self.tasks_history:
                self._label(card, t("act_empty"), 13, color="secondary", anchor="w").pack(fill="x", pady=sp(10))
            for item in self.tasks_history[:4]:
                row = self._frame(card)
                row.pack(fill="x", pady=sp(2))
                state = item["state"]
                color = "sky" if state == "active" else "emerald" if state == "done" else "rose"
                self._label(row, "●", 10, color=color).pack(side="left", padx=(0, sp(8)))
                if state == "active":
                    self._button(row, t("btn_stop"), self._on_stop_clicked, kind="danger").pack(side="right")
                else:
                    self._label(row, self._format_age(item["at"]), 12, color="secondary").pack(side="right")
                    self._button(
                        row, "", lambda i=item: self._send_task(i["title"]), icon="rerun", kind="quiet"
                    ).pack(side="right", padx=sp(6))
                self._label(
                    row, self._short_title(item["title"]), 13.5, bold=state == "active", anchor="w", width=1
                ).pack(side="left", expand=True, fill="x")
            self.tk.Frame(card, height=1, bg=self.p["border"]).pack(fill="x", pady=sp(8))
            self._label(card, t("shortcut_foot"), 11.5, color="secondary").pack(anchor="w")
        elif kind == "api":
            self._api_fields(card, quick=True)
            self._form_footer(card, quick=True)
        self._show_card(win)

    def _clear_reply(self) -> None:
        if self._reply_win:
            self._reply_win.destroy()
            self._reply_win = None
            self._position_cards()

    def _show_reply_card(self, text: str, *, is_warning: bool = False) -> None:
        self._clear_reply()
        self._clear_rich_caption()
        if not text.strip():
            return
        sp, p = self._sp, self.p
        win = self._reply_win = self._floating_window(interactive=False)
        win.message = (text, is_warning)
        voice = text.startswith("🎙")
        accent = "amber" if is_warning else "sky" if voice else "action"
        title = "card_warning" if is_warning else "card_voice_kicker" if voice else "card_reply_kicker"
        card = self._panel(win, 16, surface="bar_bg", inset=18, top=12, edge=p[accent])
        self._card_header(card, self._t(title), self._clear_reply, accent)
        body = self.tk.Text(
            card,
            height=1,
            width=50,
            wrap="word",
            font=self._font(14),
            fg=p["fg"],
            bg=card["bg"],
            relief="flat",
            bd=0,
            highlightthickness=0,
            spacing2=sp(2),
            spacing3=sp(3),
            padx=0,
            pady=0,
            selectbackground=p["accent"],
        )
        body.pack(fill="x")
        body.insert("1.0", text.removeprefix("🎙").strip())
        body.configure(state="disabled")

        def fit_reply(event: Any) -> None:
            if event.width <= 1:
                return
            lines = body.count("1.0", "end-1c", "displaylines")
            height = min(9, 1 + (lines[0] if lines else 0))
            if body["height"] != height:
                body.configure(height=height)
                win.update_idletasks()
                self._position_cards()

        body.bind("<Configure>", fit_reply)
        self._show_card(win)
        self._reply_expiry = time.monotonic() + max(8.0, min(40.0, len(text) / 10.0))

    def _clear_rich_caption(self) -> None:
        if getattr(self, "_caption_win", None):
            self._caption_win.destroy()
            self._caption_win = None

    def _show_rich_caption(self, text: str, ttl_ms: int = 6500) -> None:
        self._clear_reply()
        clean = text.removeprefix("🎙").strip()
        if not clean:
            self._clear_rich_caption()
            return
        if len(clean) > 140 or clean.count("\n") > 3:
            self._show_reply_card(text)
            return
        p, sp = self.p, self._sp
        if not self._caption_win:
            win = self._caption_win = self._floating_window(interactive=False)
            win.configure(bg=p["caption_bg"])
            win.bind(
                "<Map>",
                lambda e: self._set_click_through(int(win.winfo_id())) if e.widget is win and win.winfo_id() else None,
            )
            inner = self._panel(win, radius=16, surface="caption_bg", edge=p["border"], inset=16, top=10)
            waveform = self._label(inner)
            waveform.pack(side="left", padx=(0, sp(10)))
            _set_image(waveform, theme.render_icon("waveform", sp(20), p["cyan_text"]))
            self._caption_text = self._label(inner, size=15, justify="left")
            self._caption_text.pack(side="left")
        available = self._bar_w - 2 * sp(16) - sp(20) - sp(10)
        ink = theme.typography(
            clean,
            sp(15),
            p["fg"],
            appearance=self._appearance,
            max_width=max(sp(32), available),
        )
        self._caption_text.configure(text=clean)
        _set_image(self._caption_text, ink)
        self._show_card(self._caption_win)
        self._caption_expiry = time.monotonic() + ttl_ms / 1000.0

    def _record_task(
        self,
        title: str,
        *,
        state: str = "active",
        note: str | None = None,
        task_id: str | None = None,
        notes: list[Any] | None = None,
    ) -> None:
        """Upsert a task snapshot keyed by session+task_id without duplicating notes."""
        title = title.strip()
        if not title:
            return
        hist = self.tasks_history
        item = next((i for i in hist if task_id and i.get("task_id") == task_id), None)
        if not task_id and hist and hist[0]["title"] == title and hist[0]["state"] == "active":
            item = hist[0]
        if item is None:
            item = {"task_id": task_id, "notes": []}
            hist.insert(0, item)
            del hist[40:]
        item.update(title=title, state=state, at=time.time())
        if isinstance(notes, list):
            item["notes"] = [str(n) for n in notes if n]
        if note and note not in item["notes"]:
            item["notes"].append(note)
        if getattr(self, "_rich_ui", False):
            self._redraw_rich_bar()
            if self._active_drawer == "activity":
                self._draw_drawer()
            if self._history_win:
                self._draw_history()

    def _end_stale_tasks(self) -> None:
        """Mark tasks still active from a dropped WebSocket session as stopped on reconnect."""
        note = self._t("note_interrupted")
        changed = False
        for item in self.tasks_history:
            if item["state"] == "active":
                item["state"] = "stopped"
                if note not in item["notes"]:
                    item["notes"].append(note)
                changed = True
        if changed and getattr(self, "_rich_ui", False):
            self._redraw_rich_bar()
            if self._active_drawer == "activity":
                self._draw_drawer()
            if self._history_win:
                self._draw_history()

    def _format_age(self, ts: float) -> str:
        delta = max(0, int(time.time() - ts))
        if delta < 60:
            return self._t("age_now")
        if delta < 3600:
            return self._t("age_min", n=delta // 60)
        return self._t("age_hour", n=delta // 3600)

    @staticmethod
    def _short_title(title: str) -> str:
        title = " ".join(title.split())
        return title if len(title) <= 31 else title[:19] + "…" + title[-10:]

    def _window(self, title: str, width: int, height: int) -> Any:
        sp = self._sp
        left, top, right, bottom = self._area
        w = min(sp(width), max(sp(420), right - left - sp(24)))
        h = min(sp(height), max(sp(360), bottom - top - sp(62)))
        win = self.tk.Toplevel(self.root)
        win.withdraw()
        win.geometry(f"{w}x{h}+{(right + left - w) // 2}+{(bottom + top - h) // 2}")
        win.minsize(w, h)
        win.title(title)
        win.configure(bg=self.p["win_bg"])
        win.attributes("-topmost", True)
        self._try_set_alpha(win, self._window_opacity)
        win.logo = _photo(theme.load_brand_logo(sp(32)))
        win.iconphoto(False, win.logo)
        win.update_idletasks()
        return win

    def _scroll_body(self, parent: Any) -> Any:
        """Scrollable detail pane supporting both Windows-style MouseWheel and X11 Button-4/5."""
        tk, sp, p = self.tk, self._sp, self.p
        container = self._frame(parent)
        container.pack(fill="both", expand=True)
        canvas = tk.Canvas(container, highlightthickness=0, bg=parent["bg"], bd=0)
        canvas.pack(side="left", fill="both", expand=True)
        rail = tk.Canvas(container, width=sp(7), highlightthickness=0, bg=parent["bg"], bd=0)
        rail.pack(side="right", fill="y")
        inner = self._frame(canvas)
        ident = canvas.create_window(sp(20), 0, window=inner, anchor="nw")

        def thumb(first: str, last: str) -> None:
            rail.delete("all")
            if float(last) - float(first) < 0.999:
                h = canvas.winfo_height()
                rail.create_line(
                    sp(3),
                    h * float(first) + sp(3),
                    sp(3),
                    h * float(last) - sp(3),
                    width=sp(4),
                    fill=p["switch_off"],
                    capstyle="round",
                )

        def resize(e: Any) -> None:
            canvas.itemconfigure(ident, width=max(1, e.width - sp(33)))
            canvas.configure(scrollregion=(0, 0, e.width, max(e.height, inner.winfo_reqheight())))

        def scroll_units(units: int) -> None:
            if inner.winfo_height() > canvas.winfo_height():
                canvas.yview_scroll(units, "units")

        canvas.bind("<Configure>", resize)
        inner.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=(0, 0, canvas.winfo_width(), max(e.height, canvas.winfo_height()))),
        )
        canvas.configure(yscrollcommand=thumb)
        for seq in ("<Button-1>", "<B1-Motion>"):
            rail.bind(seq, lambda e: canvas.yview_moveto(e.y / max(1, rail.winfo_height())))
        top_win = parent.winfo_toplevel()
        top_win.bind("<MouseWheel>", lambda e: scroll_units(-int(e.delta / 120) if e.delta else 0))
        top_win.bind("<Button-4>", lambda _e: scroll_units(-3))
        top_win.bind("<Button-5>", lambda _e: scroll_units(3))
        return inner

    def _open_history_window(self) -> None:
        self._close_drawer()
        if self._history_win:
            self._history_win.deiconify()
            self._history_win.lift()
            return
        win = self._history_win = self._window(self._t("hist_title"), 540, 420)

        def close() -> None:
            self._history_win = None
            win.destroy()

        win.protocol("WM_DELETE_WINDOW", close)
        self._draw_history()
        win.deiconify()
        win.lift()

    def _draw_history(self) -> None:
        win, t, sp = self._history_win, self._t, self._sp
        if win is None:
            return
        for child in win.winfo_children():
            child.destroy()
        win.configure(bg=self.p["win_bg"])
        win.title(t("hist_title"))
        head = self._frame(win, height=sp(52))
        head.pack(fill="x", padx=sp(20))
        head.pack_propagate(False)
        self._label(head, t("hist_count", n=len(self.tasks_history)), 15, bold=True).pack(side="left")

        def clear_done() -> None:
            self.tasks_history[:] = [i for i in self.tasks_history if i["state"] == "active"]
            self._draw_history()
            if self._active_drawer == "activity":
                self._draw_drawer()

        if any(item["state"] != "active" for item in self.tasks_history):
            self._button(head, t("btn_clear_done"), clear_done).pack(side="right")
        if not self.tasks_history:
            center = self._frame(win)
            center.place(relx=0.5, rely=0.47, anchor="center")
            icon = self._label(center)
            _set_image(icon, theme.render_icon("history", sp(46), self.p["muted"]))
            icon.pack(pady=sp(10))
            self._label(center, t("hist_empty_title"), 16, bold=True).pack()
            self._label(center, t("hist_empty_desc"), 13, color="secondary", wraplength=sp(340)).pack(pady=sp(7))
            return
        body = self._scroll_body(win)
        group = self._panel(body, top=4, inset=14)
        for index, item in enumerate(self.tasks_history):
            if index:
                self._rule(group)
            row = self._frame(group)
            row.pack(fill="x", pady=(sp(10), sp(7)))
            state = item["state"]
            active = state == "active"
            color = self.p["action" if active else "emerald" if state == "done" else "rose"]
            text = t("badge_" + state) if state in ("active", "done", "stopped") else state
            tag = self._label(row, text, 11, color=color, bold=True, compound="center")
            fill = theme.blend_hex(color, row["bg"], 0.13)
            _set_image(tag, theme.rounded(tag.winfo_reqwidth() + sp(17), sp(22), sp(11), fill, background=row["bg"]))
            tag.pack(side="right")
            action = self._on_stop_clicked if active else lambda i=item: self._send_task(i["title"])
            self._button(
                row, t("btn_stop" if active else "btn_rerun"), action, kind="danger" if active else "link"
            ).pack(side="right", padx=sp(8))
            self._label(row, item["title"], 13.5, bold=True, wraplength=sp(300), justify="left").pack(side="left")
            for note in item["notes"]:
                self._label(group, "•  " + note, 12, color="secondary", justify="left", wraplength=sp(450)).pack(
                    anchor="w", pady=(0, sp(6))
                )
            self._frame(group, height=sp(4)).pack()
        self._frame(body, height=sp(18)).pack()

    def _start_form(self) -> None:
        if self._form is not None:
            return
        saved = self._load_settings_fn()
        values: dict[str, Any] = {
            "dialect": "deepseek",
            "url": "",
            "model": "",
            "token": "",
            "asr_mode": "local",
            "asr_endpoint": "",
            "asr_model": "",
            "asr_api_key": "",
            "capture_max_edge": self.max_edge,
            "capture_jpeg_quality": self.jpeg_quality,
            "device_target": "linux",
        }
        f = self._form = {
            k: self.tk.StringVar(master=self.root, value=saved.get(k, v) if k not in ("token", "asr_api_key") else "")
            for k, v in values.items()
        }
        initial = {k: var.get() for k, var in f.items()}
        self._has_secret = {k: bool(saved.get(k)) for k in ("token", "asr_api_key")}
        self._notice = ""
        self._reachable = self.out_queue is not None
        self._saving = False
        base = self._http_base()

        def sync() -> None:
            try:
                with self._opener_ref.open(base + "/v1/config", timeout=1.8) as response:
                    cfg = json.loads(response.read())
                with self._opener_ref.open(base + "/v1/device", timeout=1.8) as response:
                    device = json.loads(response.read())
                llm, asr, capture = (cfg.get(key) or {} for key in ("llm", "asr", "capture"))
                live = {
                    "dialect": llm.get("dialect"),
                    "url": llm.get("base_url", cfg.get("url")),
                    "model": llm.get("model", cfg.get("model")),
                    "asr_mode": asr.get("mode"),
                    "asr_endpoint": asr.get("endpoint"),
                    "asr_model": asr.get("model"),
                    "capture_max_edge": capture.get("max_edge"),
                    "capture_jpeg_quality": capture.get("jpeg_quality"),
                    "device_target": "android" if device.get("configured_target") == "android" else "linux",
                }
            except (OSError, ValueError, AttributeError):
                return

            def populate() -> None:
                if self._form is not f or self._notice:
                    return
                self._reachable = True
                if self._settings_win:
                    self._update_connection()
                if any(f[k].get() != val for k, val in initial.items()):
                    return
                for key, value in live.items():
                    if value is not None:
                        f[key].set(value)
                self._has_secret.update(
                    token=bool(cfg.get("has_token") or llm.get("has_api_key")),
                    asr_api_key=bool(cfg.get("asr_has_token") or asr.get("has_api_key")),
                )
                self._refresh_form()

            self.ui_queue.put(("ui_callback", populate))

        threading.Thread(target=sync, daemon=True).start()

    def _refresh_form(self) -> None:
        if self._settings_win:
            self._draw_settings()
        if self._active_drawer == "api":
            self._draw_drawer()

    def _post_config(self, payload: dict[str, Any], target: str | None = None, *, callback: Any = None) -> None:
        def post() -> None:
            try:
                for endpoint, data in (("config", payload), ("device", {"device_target": target} if target else None)):
                    if data:
                        req = urllib.request.Request(
                            self._http_base() + "/v1/" + endpoint,
                            data=json.dumps(data).encode("utf-8"),
                            headers={"Content-Type": "application/json"},
                            method="POST",
                        )
                        with self._opener_ref.open(req, timeout=3) as resp:
                            resp.read()
                ok = True
            except (OSError, ValueError):
                ok = False
            if callback:
                self.ui_queue.put(("ui_callback", lambda: callback(ok)))

        threading.Thread(target=post, daemon=True).start()

    def _save_form(self, quick: bool = False) -> None:
        if self._saving or self._form is None:
            return
        f = self._form
        record: dict[str, Any] = {
            k: self._clean_ascii_fn(v.get())
            for k, v in f.items()
            if k not in ("token", "asr_api_key") or v.get().strip()
        }
        if not quick:
            try:
                edge = int(f["capture_max_edge"].get())
                quality = int(f["capture_jpeg_quality"].get())
                if not (640 <= edge <= 3840 and 30 <= quality <= 95):
                    raise ValueError
            except ValueError:
                self._notice = "saved_bad_capture"
                self._refresh_form()
                return
            record.update(capture_max_edge=edge, capture_jpeg_quality=quality)
            self.max_edge, self.jpeg_quality = edge, quality
        else:
            for k in ("capture_max_edge", "capture_jpeg_quality", "device_target"):
                record.pop(k, None)
        payload: dict[str, Any] = {k: record[k] for k in ("url", "model", "dialect", "token") if k in record}
        payload["asr"] = {k[4:]: v for k, v in record.items() if k.startswith("asr_") and (v or k == "asr_mode")}
        if not quick:
            payload["capture"] = {"max_edge": edge, "jpeg_quality": quality}
        self._save_settings_fn(record)
        for k in self._has_secret:
            if record.get(k):
                self._has_secret[k] = True
                f[k].set("")
        self._saving = True
        self._notice = "applying"
        self._refresh_form()

        def finished(ok: bool) -> None:
            if self._form is f:
                self._reachable = ok
                self._saving = False
                self._notice = "saved_synced" if ok else "saved_local_offline"
                self._refresh_form()

        self._post_config(payload, record.get("device_target"), callback=finished)

    def _change_appearance(self) -> None:
        if not getattr(self, "_rich_ui", False):
            return
        self.p = self._palette()
        self._redraw_rich_bar()
        for win in (self._settings_win, self._history_win):
            if win:
                self._try_set_alpha(win, self._window_opacity)
        if self._settings_win:
            self._draw_settings()
        if self._history_win:
            self._draw_history()
        if self._drawer_win:
            self._draw_drawer()
        if self._reply_win:
            text, warning = self._reply_win.message
            expiry = self._reply_expiry
            self._show_reply_card(text, is_warning=warning)
            self._reply_expiry = expiry
        if self._caption_win:
            remaining = self._caption_expiry - time.monotonic()
            text = self._caption_text["text"]
            self._clear_rich_caption()
            if remaining > 0:
                self._show_rich_caption(text, ttl_ms=int(remaining * 1000))

    def set_ui_language(self, pref: str) -> None:
        self.ui_language_pref = pref
        self._save_settings_fn({"ui_language": pref})
        self._change_appearance()

    def set_theme(self, pref: str) -> None:
        self.theme_pref = pref
        self._save_settings_fn({"theme": pref})
        self._change_appearance()

    def _group(self, parent: Any, key: str) -> Any:
        self._label(parent, self._t(key), 12, color="secondary", bold=True).pack(
            anchor="w", padx=self._sp(3), pady=(self._sp(14), self._sp(6))
        )
        return self._panel(parent)

    def _row(self, parent: Any, label: str = "", height: int = 40) -> Any:
        if parent.winfo_children():
            self._rule(parent)
        row = self._frame(parent, height=self._sp(height))
        row.pack(fill="x")
        row.pack_propagate(False)
        if label:
            self._label(row, self._t(label), 13).pack(side="left", padx=(0, self._sp(12)))
        return row

    def _entry(self, row: Any, key: str, *, width: int | None = None, placeholder: str = "") -> Any:
        p, sp, var = self.p, self._sp, self._form[key]
        secret = key in self._has_secret
        holder = self._frame(row, height=sp(27), width=sp(width or 1))
        holder.pack(side="right", fill=None if width else "x", expand=not width)
        bg = self._label(holder)
        bg.place(relwidth=1, relheight=1)
        entry = self.tk.Entry(
            holder,
            textvariable=var,
            font=self._font(12, mono=True),
            relief="flat",
            highlightthickness=0,
            bd=0,
            bg=p["field"],
            fg=p["fg"],
            insertbackground=p["action"],
            selectbackground=p["accent"],
            show="•" if secret else "",
        )
        self._bind_entry_shortcuts(entry)
        entry.place(x=sp(8), rely=0.5, relwidth=1, width=-sp(16), anchor="w")
        if secret and self._has_secret[key]:
            placeholder = self._t("ph_key_keep")
        hint = self._label(holder, placeholder, 12, color="muted", anchor="w", cursor="xterm")
        hint.configure(bg=p["field"])
        hint.bind("<Button-1>", lambda _e: entry.focus_set())

        def paint(_e: Any = None) -> None:
            if holder.winfo_width() <= sp(12):
                return
            focused = entry.focus_get() == entry
            _set_image(
                bg,
                theme.rounded(
                    holder.winfo_width(),
                    sp(27),
                    sp(10),
                    p["field"],
                    edge=p["accent"] if focused else None,
                    background=row["bg"],
                ),
            )
            if placeholder and not focused and not var.get():
                hint.place(x=sp(8), rely=0.5, relwidth=1, width=-sp(16), anchor="w")
                hint.lift()
            else:
                hint.place_forget()

        holder.bind("<Configure>", paint)
        entry.bind("<FocusIn>", paint)
        entry.bind("<FocusOut>", paint)
        return entry

    def _api_fields(self, parent: Any, *, quick: bool = False) -> None:
        sp, t, f = self._sp, self._t, self._form
        group = parent if quick else self._group(parent, "grp_llm")

        def select_protocol(value: str) -> None:
            defaults = DIALECTS[value]
            for i, name in enumerate(("url", "model")):
                if f[name].get().strip() in {"", "your-vision-model", *(pair[i] for pair in DIALECTS.values())}:
                    f[name].set(defaults[i])
            f["dialect"].set(value)
            self._notice = ""
            self._refresh_form()

        if not quick:
            row = self._row(group, "lbl_protocol")
            self._segmented(
                row,
                [("deepseek", "HTTP VLM"), ("openai_realtime", "OpenAI Realtime"), ("gemini_live", "Gemini Live")],
                f["dialect"].get(),
                select_protocol,
            )

        def field(container: Any, label: str, key: str, hint: str = "") -> None:
            row = self._row(container, height=37)
            title = self._frame(row, width=sp(110), height=sp(30))
            title.pack(side="left")
            title.pack_propagate(False)
            self._label(title, t(label), 12, color="secondary").pack(side="left")
            self._entry(row, key, placeholder=hint)

        realtime = f["dialect"].get() != "deepseek"
        field(group, "lbl_ws" if realtime else "lbl_llm_url", "url", "wss://…" if realtime else "https://…")
        field(group, "lbl_model", "model", t("ph_model"))
        field(group, "lbl_llm_key", "token", t("lbl_key_placeholder"))

        def select_asr(value: str) -> None:
            f["asr_mode"].set(value)
            self._notice = ""
            self._refresh_form()

        asr = parent if quick else self._group(parent, "grp_asr")
        row = self._row(asr, "lbl_asr_short" if quick else "lbl_asr_engine", 41)
        self._segmented(row, [("local", t("asr_local")), ("http", t("asr_remote"))], f["asr_mode"].get(), select_asr)
        if f["asr_mode"].get() == "local":
            self._label(asr, t("desc_asr_local"), 12, color="secondary").pack(anchor="w", pady=(0, sp(7)))
        else:
            field(asr, "lbl_asr_endpoint", "asr_endpoint", "https://…")
            field(asr, "lbl_asr_model", "asr_model")
            field(asr, "lbl_asr_key", "asr_api_key", t("lbl_key_placeholder"))
        if quick:
            return
        row = self._row(self._group(parent, "grp_capture"), height=42)
        for name, key, unit in (("lbl_cap_edge", "capture_max_edge", "px"), ("lbl_cap_quality", "capture_jpeg_quality", "%")):
            part = self._frame(row)
            part.pack(side="left", fill="x", expand=True, padx=(0, sp(9)))
            self._label(part, t(name), 12).pack(side="left")
            self._label(part, unit, 12, color="secondary").pack(side="right", padx=(sp(5), sp(4)))
            self._entry(part, key, width=63)

    def _form_footer(self, parent: Any, *, quick: bool = False) -> None:
        sp, t = self._sp, self._t
        row = self._frame(parent, height=sp(38 if quick else 54))
        row.pack(side="bottom", fill="x", padx=0 if quick else sp(20))
        row.pack_propagate(False)
        if quick:
            self._button(
                row, t("btn_all_settings"), lambda: self._open_rich_settings_dialog(active_tab="api"), kind="link"
            ).pack(side="left", padx=(0, sp(8)))
        self._button(
            row, t("applying" if self._saving else "btn_save_apply"), lambda: self._save_form(quick), kind="primary"
        ).pack(side="right")
        if not quick:
            self._button(row, t("btn_close"), self._close_settings).pack(side="right", padx=sp(8))
        if self._notice and self._notice != "applying":
            color = "emerald" if self._notice == "saved_synced" else "amber"
            self._label(row, t(self._notice), 11, color=color, wraplength=sp(255), justify="left").pack(side="left")

    def _close_settings(self) -> None:
        if self._settings_win is not None:
            self._settings_win.destroy()
        self._settings_win = self._form = None

    def _open_rich_settings_dialog(self, *, active_tab: str = "api") -> None:
        self._tool_hover("settings", False)
        self._settings_tab = active_tab
        if self._settings_win is None:
            self._settings_win = self._window(self._t("settings_title"), 680, 500)
            self._settings_win.protocol("WM_DELETE_WINDOW", self._close_settings)
        self._close_drawer()
        self._start_form()
        self._draw_settings()
        self._settings_win.deiconify()
        self._settings_win.lift()

    def _draw_settings(self) -> None:
        win, sp, p, t = self._settings_win, self._sp, self.p, self._t
        if win is None:
            return
        style = (self._lang(), p["win_bg"])
        if getattr(win, "style_key", None) == style:
            for paint in win.nav_painters.values():
                paint()
            self._update_connection()
            self._draw_detail(win.detail)
            return
        win.style_key = style
        win.nav_painters = {}
        for child in win.winfo_children():
            child.destroy()
        win.title(t("settings_title"))
        win.configure(bg=p["win_bg"])
        sidebar = self.tk.Frame(win, width=sp(170), bg=p["sidebar_bg"])
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)
        self.tk.Frame(win, width=1, bg=p["border"]).pack(side="left", fill="y")
        brand = self._frame(sidebar)
        brand.pack(fill="x", padx=sp(16), pady=(sp(20), sp(22)))
        logo = self._label(brand)
        _set_image(logo, theme.load_brand_logo(sp(30)))
        logo.pack(side="left", padx=(0, sp(9)))
        self._label(brand, "MiniSkydive", 14, bold=True).pack(side="left")

        def choose(tab: str) -> None:
            if tab != self._settings_tab:
                self._settings_tab = tab
                self._draw_settings()

        for tab, glyph, badge in (
            ("api", "key", "#0DAAC4"),
            ("general", "gear", "#81818A"),
            ("permissions", "lock", "#10B981"),
            ("shortcuts", "keyboard", "#85858E"),
        ):
            active = self._settings_tab == tab
            nav = self._frame(sidebar, height=sp(35), takefocus=True)
            nav.pack(fill="x", padx=sp(10), pady=sp(1))
            bg = self._label(nav)
            bg.place(relwidth=1, relheight=1)
            icon = self._label(nav)
            icon.place(x=sp(9), rely=0.5, anchor="w")
            label = self._label(nav, t("tab_" + tab), 13, color="#FFFFFF" if active else "fg")
            label.place(x=sp(38), rely=0.5, anchor="w")

            def paint(
                hover: bool = False,
                tab_id: str = tab,
                text: Any = label,
                backing: Any = bg,
                small: Any = icon,
                name: str = glyph,
                tint: str = badge,
            ) -> None:
                selected = tab_id == self._settings_tab
                color = p["blue"] if selected else p["hover"] if hover else p["sidebar_bg"]
                if getattr(backing, "fill", None) == color:
                    return
                backing.fill = color
                w, h = sp(170) - 2 * sp(10), sp(35)
                if selected or hover:
                    _set_image(backing, theme.rounded(w, h, h // 2, color, background=sidebar["bg"]))
                else:
                    _set_image(backing, Image.new("RGBA", (w, h), sidebar["bg"]))
                text.configure(bg=color, fg="#FFFFFF" if selected else p["fg"])
                _set_image(text, self._type(text["text"], 13, text["fg"], bold=selected))
                tile = theme.rounded(sp(21), sp(21), sp(6), tint, background=color)
                mark = theme.render_icon(name, sp(16), "#FFFFFF")
                tile.alpha_composite(mark, ((tile.width - mark.width) // 2, (tile.height - mark.height) // 2))
                _set_image(small, tile)

            win.nav_painters[tab] = paint
            paint()
            for widget in (nav, bg, icon, label):
                widget.configure(cursor="hand2")
                widget.bind("<Button-1>", lambda _e, k=tab: choose(k))
            nav.bind("<Enter>", lambda _e, draw=paint: draw(True))
            nav.bind("<Leave>", lambda _e, draw=paint: draw())
            nav.bind("<Return>", lambda _e, k=tab: choose(k))
        self._connection = self._frame(sidebar)
        self._connection.pack(side="bottom", fill="x", padx=sp(18), pady=sp(18))
        self._update_connection()

        win.detail = self._frame(win)
        win.detail.pack(fill="both", expand=True)
        self._draw_detail(win.detail)

    def _draw_detail(self, detail: Any) -> None:
        sp, t = self._sp, self._t
        for child in detail.winfo_children():
            child.destroy()
        if self._settings_tab == "api":
            self._form_footer(detail)
        body = self._scroll_body(detail)
        self._label(body, t("tab_" + self._settings_tab), 19, bold=True).pack(anchor="w", pady=(sp(16), 0))
        if self._settings_tab == "api":
            self._api_fields(body)
        elif self._settings_tab == "general":
            self._general_fields(body)
        elif self._settings_tab == "permissions":
            self._permissions(body)
        else:
            self._shortcuts(body)
        self._frame(body, height=sp(10)).pack()

    def _update_connection(self) -> None:
        status = getattr(self, "_connection", None)
        if status is None:
            return
        for child in status.winfo_children():
            child.destroy()
        self._label(status, "●", 10, color="emerald" if self._reachable else "amber").pack(side="left")
        self._label(
            status, self._t("runtime_connected" if self._reachable else "runtime_offline"), 12, color="secondary"
        ).pack(side="left", padx=self._sp(7))

    def _general_fields(self, body: Any) -> None:
        sp, t = self._sp, self._t
        group = self._group(body, "grp_lang_theme")
        self._segmented(
            self._row(group, "lbl_ui_lang", 43),
            [("auto", t("opt_auto")), ("en", "English"), ("zh-CN", "简体中文")],
            self.ui_language_pref,
            self.set_ui_language,
        )
        self._segmented(
            self._row(group, "lbl_theme", 43),
            [("auto", t("opt_auto")), ("light", t("opt_light")), ("dark", t("opt_dark"))],
            self.theme_pref,
            self.set_theme,
        )
        group = self._group(body, "grp_target")

        def target(value: str) -> None:
            self._form["device_target"].set(value)
            self._save_settings_fn({"device_target": value})
            self._post_config({}, value)
            self._draw_settings()

        self._segmented(
            self._row(group, "lbl_target", 43),
            [("linux", t("opt_linux")), ("android", t("opt_android"))],
            self._form["device_target"].get(),
            target,
        )
        row = self._row(group, height=46)
        self._button(row, t("btn_web_mirror"), lambda: webbrowser.open(self._http_base() + "/console")).pack(side="right")
        self._label(
            row, self.ws_url.split("?")[0], 12, color="secondary", mono=True, anchor="w", width=1
        ).pack(side="left", fill="x", expand=True, padx=(0, sp(6)))
        group = self._group(body, "grp_behavior")
        self._switch(self._row(group, "sw_cursor", 42), "virtual_cursor_enabled")
        self._switch(self._row(group, "sw_caption", 42), "route_replies_to_captions")

    def _refresh_linux_permissions(self, *, force: bool = False) -> None:
        if getattr(self, "_perms_loading", False):
            return
        if not force and getattr(self, "_cached_linux_perms", None) is not None:
            return
        self._perms_loading = True

        def probe() -> None:
            try:
                perms = check_linux_permissions()
            except Exception:
                perms = {}

            def apply() -> None:
                self._cached_linux_perms = perms
                self._perms_loading = False
                if getattr(self, "_settings_win", None) and getattr(self, "_settings_tab", None) == "permissions":
                    self._draw_settings()

            self.ui_queue.put(("ui_callback", apply))

        threading.Thread(target=probe, daemon=True).start()

    def _permissions(self, body: Any) -> None:
        sp, t = self._sp, self._t
        group = self._group(body, "perm_group")
        perms = getattr(self, "_cached_linux_perms", None)
        if perms is None:
            self._refresh_linux_permissions()
            perms = {}

        def row(title_key: str, detail_text: str, status_text: str, status_color: str) -> None:
            holder = self._row(group, height=86)
            info = self._frame(holder)
            info.pack(side="left", fill="x", expand=True, padx=(0, sp(10)))
            self._label(info, t(title_key), 13, bold=True).pack(anchor="w")
            self._label(
                info, detail_text, 12, color="secondary", wraplength=sp(310), justify="left"
            ).pack(anchor="w", pady=(sp(3), 0))
            self._label(holder, status_text, 12, color=status_color, bold=True).pack(side="right")

        session_type = str(perms.get("session_type") or "")
        if not session_type:
            row("perm_session", "…", t("st_unknown"), "secondary")
            row("perm_capture", "…", t("st_unknown"), "secondary")
            row("perm_input", "…", t("st_unknown"), "secondary")
            row("perm_mic", t("perm_mic_desc"), t("st_unknown"), "secondary")
            self._button(body, t("btn_refresh"), lambda: self._refresh_linux_permissions(force=True)).pack(
                anchor="e", pady=sp(12)
            )
            return

        display_info = str(perms.get("wayland_display") or perms.get("display") or "headless")
        row("perm_session", f"{session_type.upper()} ({display_info})", session_type.upper(), "action")

        cap_backend = str(perms.get("capture_backend") or "none")
        portal_reason = perms.get("portal_capture_unavailable_reason")
        if cap_backend == "portal_screencast":
            cap_desc = t("perm_capture_portal")
        elif portal_reason:
            cap_desc = t("perm_capture_fallback", backend=cap_backend, reason=portal_reason)
        else:
            cap_desc = t("perm_capture_ready", backend=cap_backend)
        cap_ok = bool(perms.get("screen_recording"))
        row("perm_capture", cap_desc, t("st_ready" if cap_ok else "st_missing"), "emerald" if cap_ok else "amber")

        inp_backend = str(perms.get("input_backend") or "none")
        if inp_backend == "portal_remote_desktop":
            inp_desc = t("perm_input_portal")
        elif inp_backend != "none":
            inp_desc = t("perm_input_ready", backend=inp_backend)
        else:
            inp_desc = t("perm_input_missing")
        inp_ok = bool(perms.get("accessibility"))
        row("perm_input", inp_desc, t("st_ready" if inp_ok else "st_missing"), "emerald" if inp_ok else "rose")

        row("perm_mic", t("perm_mic_desc"), t("st_unknown"), "secondary")
        self._button(body, t("btn_refresh"), lambda: self._refresh_linux_permissions(force=True)).pack(
            anchor="e", pady=sp(12)
        )

    def _shortcuts(self, body: Any) -> None:
        sp, t, p = self._sp, self._t, self.p
        for title, keys in (
            ("hk_group_bar", [("Enter", "hk_send"), ("Ctrl + Space", "hk_voice"), ("Ctrl + ,", "tip_settings")]),
            ("hk_group_global", [("Esc", "hk_esc"), ("Esc × 2", "hk_esc2")]),
        ):
            group = self._group(body, title)
            for shortcut, key in keys:
                row = self._row(group, key, 49)
                keycap = self._label(row, shortcut, 12, mono=True, compound="center")
                _set_image(
                    keycap,
                    theme.rounded(
                        keycap.winfo_reqwidth() + sp(18),
                        sp(25),
                        sp(6),
                        p["field"],
                        edge=p["border"],
                        background=row["bg"],
                    ),
                )
                keycap.pack(side="right")

    def _close_rich_windows(self) -> None:
        for attr in ("_tip", "_drawer_win", "_reply_win", "_caption_win", "_settings_win", "_history_win"):
            win = getattr(self, attr, None)
            setattr(self, attr, None)
            if win is not None:
                try:
                    win.destroy()
                except Exception:
                    pass
