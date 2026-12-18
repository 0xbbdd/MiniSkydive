"""MiniSkydive Native Windows 10/11 Floating Companion & Click-Through Ink Overlay.

Zero Electron / zero heavy Qt dependency — runs directly on standard Python (`tkinter` + Win32 `ctypes` + `websockets` + `sounddevice`):
  - Full-screen click-through topmost overlay (`WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST`)
    for on-screen ink (`pen`, `marker`, `label`, `caption`, `clear`) with automatic smooth expiry
  - Draggable bottom-center dark floating bar (`Listening` / `Working` / `Paused`, Live Mic, Text bar, `Stop`)
  - Full `/v1/session` protocol client: 24 kHz live microphone streaming, change-gated screen streaming,
    on-demand `media.frame.request` (`fresh_frame`), and Win32 `SendInput` command execution
"""
from __future__ import annotations

import argparse
import asyncio
import ctypes
import json
import queue
import struct
import sys
import threading
import time
import urllib.request
import webbrowser
from typing import Any

import numpy as np
from PIL import Image

from skydive_agent.actions.parser import parse_action_line
from skydive_agent.actions.windows_executor import (
    WindowsExecutor,
    capture_windows_screen,
    enable_windows_dpi_awareness,
    get_windows_primary_bounds,
)
from skydive_agent.types import ScreenFrame

MEDIA_HEADER = struct.Struct(">BdI")

INK_PALETTE: dict[str, str] = {
    "coral": "#FF685C",
    "amber": "#FFB547",
    "gold": "#F5C451",
    "sky": "#38BDF8",
    "cyan": "#22D3EE",
    "mint": "#34D399",
    "emerald": "#10B981",
    "green": "#22C55E",
    "rose": "#F472B6",
    "pink": "#EC4899",
    "red": "#EF4444",
    "violet": "#A78BFA",
    "purple": "#9333EA",
    "blue": "#3B82F6",
    "orange": "#FB923C",
    "yellow": "#FACC15",
    "white": "#F8FAFC",
    "ink": "#162235",
    "black": "#111827",
    "gray": "#94A3B8",
    "grey": "#94A3B8",
    "brown": "#92400E",
}

TRANSPARENT_KEY = "#010203"


def _resolve_hex_color(name: str | None, default: str = "#FF685C") -> str:
    if not name:
        return default
    s = name.strip()
    if s.startswith("#") and len(s) == 7:
        return s
    return INK_PALETTE.get(s.lower(), default)


def _make_win32_click_through(hwnd: int) -> None:
    """Apply `WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE` to an overlay HWND."""
    if sys.platform != "win32" or not hwnd:
        return
    GWL_EXSTYLE = -20
    WS_EX_LAYERED = 0x00080000
    WS_EX_TRANSPARENT = 0x00000020
    WS_EX_TOOLWINDOW = 0x00000080
    WS_EX_NOACTIVATE = 0x08000000
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    user32.SetWindowLongW(
        hwnd,
        GWL_EXSTYLE,
        style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
    )


class MiniSkydiveWindowsClient:
    def __init__(self, ws_url: str, *, max_edge: int = 1280, tk_module: Any = None) -> None:
        enable_windows_dpi_awareness()
        if tk_module is None:
            import tkinter as tk_mod

            self.tk = tk_mod
        else:
            self.tk = tk_module
        self.ws_url = ws_url
        self.max_edge = max_edge
        self.ui_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.out_queue: asyncio.Queue[tuple[str, Any]] | None = None
        self.net_loop: asyncio.AbstractEventLoop | None = None
        self.stop_flag = threading.Event()

        self.live_on = True
        self.task_active = False
        self.status_label = "Connecting"
        self.executor = WindowsExecutor(coord_space="pixel")

        _, _, self.screen_w, self.screen_h = get_windows_primary_bounds()
        self.root = self.tk.Tk()
        self.root.title("MiniSkydive")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg="#111622")

        bar_w, bar_h = 610, 56
        bx = max(20, (self.screen_w - bar_w) // 2)
        by = max(40, self.screen_h - bar_h - 68)
        self.root.geometry(f"{bar_w}x{bar_h}+{bx}+{by}")

        self._drag_origin = (0, 0)
        self._build_floating_bar()
        self._build_overlay_window()

        self._ink_items: list[tuple[list[int], float]] = []
        self._caption_expiry: float = 0.0
        self._caption_ids: list[int] = []

    def _build_floating_bar(self) -> None:
        tk = self.tk
        bar = tk.Frame(self.root, bg="#111622", highlightthickness=1, highlightbackground="#2A3548")
        bar.pack(fill="both", expand=True)
        bar.bind("<ButtonPress-1>", self._on_drag_start)
        bar.bind("<B1-Motion>", self._on_drag_move)

        self.dot_lbl = tk.Label(bar, text="●", fg="#34D399", bg="#111622", font=("Segoe UI", 12, "bold"))
        self.dot_lbl.pack(side="left", padx=(12, 4))
        self.dot_lbl.bind("<ButtonPress-1>", self._on_drag_start)
        self.dot_lbl.bind("<B1-Motion>", self._on_drag_move)

        self.state_lbl = tk.Label(bar, text="LISTENING", fg="#E2E8F0", bg="#111622", font=("Segoe UI", 9, "bold"), width=11, anchor="w")
        self.state_lbl.pack(side="left", padx=(0, 6))
        self.state_lbl.bind("<ButtonPress-1>", self._on_drag_start)
        self.state_lbl.bind("<B1-Motion>", self._on_drag_move)

        self.entry = tk.Entry(
            bar,
            bg="#1B2335",
            fg="#F8FAFC",
            insertbackground="#38BDF8",
            relief="flat",
            font=("Segoe UI", 10),
        )
        self.entry.pack(side="left", fill="x", expand=True, padx=6, pady=12, ipady=4)
        self.entry.insert(0, "")
        self.entry.bind("<Return>", self._on_submit_text)
        self.entry.bind("<Escape>", lambda _e: self._on_stop_clicked())

        self.stop_btn = tk.Button(
            bar,
            text="■ Stop",
            command=self._on_stop_clicked,
            bg="#EF4444",
            fg="#FFFFFF",
            activebackground="#DC2626",
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            padx=8,
        )

        self.mic_btn = tk.Button(
            bar,
            text="🎙 Mic ON",
            command=self._toggle_mic,
            bg="#1D4ED8",
            fg="#FFFFFF",
            activebackground="#2563EB",
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            padx=8,
        )
        self.mic_btn.pack(side="right", padx=(4, 4), pady=11)

        self.settings_btn = tk.Button(
            bar,
            text="⚙",
            command=self._open_settings_dialog,
            bg="#1E293B",
            fg="#E2E8F0",
            activebackground="#334155",
            relief="flat",
            font=("Segoe UI", 10),
            padx=7,
        )
        self.settings_btn.pack(side="right", padx=(2, 2), pady=11)

        self.clear_btn = tk.Button(
            bar,
            text="✕",
            command=self._quit_app,
            bg="#1E293B",
            fg="#94A3B8",
            activebackground="#334155",
            relief="flat",
            font=("Segoe UI", 9),
            padx=6,
        )
        self.clear_btn.pack(side="right", padx=(2, 10), pady=11)

    def _build_overlay_window(self) -> None:
        tk = self.tk
        ov = tk.Toplevel(self.root)
        ov.overrideredirect(True)
        ov.attributes("-topmost", True)
        ov.geometry(f"{self.screen_w}x{self.screen_h}+0+0")
        ov.configure(bg=TRANSPARENT_KEY)
        if sys.platform == "win32":
            ov.wm_attributes("-transparentcolor", TRANSPARENT_KEY)
        self.canvas = tk.Canvas(ov, width=self.screen_w, height=self.screen_h, bg=TRANSPARENT_KEY, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        ov.update_idletasks()
        if sys.platform == "win32":
            hwnd = ctypes.windll.user32.GetParent(ov.winfo_id()) or ov.winfo_id()  # type: ignore[attr-defined]
            _make_win32_click_through(hwnd)
        self.overlay_win = ov

    def _on_drag_start(self, event: Any) -> None:
        self._drag_origin = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def _on_drag_move(self, event: Any) -> None:
        nx = event.x_root - self._drag_origin[0]
        ny = event.y_root - self._drag_origin[1]
        self.root.geometry(f"+{nx}+{ny}")

    def _post_net(self, kind: str, payload: Any) -> None:
        if self.net_loop and self.out_queue and not self.net_loop.is_closed():
            self.net_loop.call_soon_threadsafe(self.out_queue.put_nowait, (kind, payload))

    def _on_submit_text(self, _event: Any = None) -> None:
        txt = self.entry.get().strip()
        if not txt:
            return
        self.entry.delete(0, "end")
        self._post_net("json", {"type": "input.text.append", "data": {"text": txt}})

    def _on_stop_clicked(self) -> None:
        self.clear_ink()
        self._post_net("json", {"type": "computer.input.nack", "data": {"scope": "user"}})

    def _toggle_mic(self) -> None:
        self.live_on = not self.live_on
        self.mic_btn.configure(
            text="🎙 Mic ON" if self.live_on else "🔇 Mic OFF",
            bg="#1D4ED8" if self.live_on else "#334155",
        )
        self._post_net("json", {"type": "live.start" if self.live_on else "live.stop", "data": {}})

    def _quit_app(self) -> None:
        self.stop_flag.set()
        self.root.destroy()

    def _http_base(self) -> str:
        base = self.ws_url.replace("wss://", "https://").replace("ws://", "http://")
        return base.split("/v1/")[0].rstrip("/")

    def _open_settings_dialog(self) -> None:
        tk = self.tk
        http_base = self._http_base()
        cfg_data: dict[str, Any] = {}
        dev_data: dict[str, Any] = {}
        try:
            with urllib.request.urlopen(f"{http_base}/v1/config", timeout=2.0) as r:
                cfg_data = json.loads(r.read())
            with urllib.request.urlopen(f"{http_base}/v1/device", timeout=2.0) as r:
                dev_data = json.loads(r.read())
        except Exception:
            pass

        win = tk.Toplevel(self.root)
        win.title("MiniSkydive Settings")
        win.geometry("500x430")
        win.configure(bg="#111622")
        win.attributes("-topmost", True)

        def add_field(label_txt: str, initial: str, *, secret: bool = False) -> Any:
            tk.Label(win, text=label_txt, fg="#94A3B8", bg="#111622", font=("Segoe UI", 9, "bold"), anchor="w").pack(fill="x", padx=18, pady=(10, 2))
            ent = tk.Entry(win, bg="#1B2335", fg="#F8FAFC", insertbackground="#38BDF8", relief="flat", font=("Segoe UI", 10), show="•" if secret else "")
            ent.pack(fill="x", padx=18, ipady=4)
            if initial:
                ent.insert(0, initial)
            return ent

        llm_sec = cfg_data.get("llm") or {}
        asr_sec = cfg_data.get("asr") or {}
        url_e = add_field("Vision LLM API Base URL (OpenAI-Compatible)", str(llm_sec.get("base_url") or cfg_data.get("url") or "http://127.0.0.1:8000/v1"))
        mod_e = add_field("Vision Model ID", str(llm_sec.get("model") or cfg_data.get("model") or ""))
        key_e = add_field("Vision LLM API Key (leave blank to keep existing)", "", secret=True)
        asr_mode_var = tk.StringVar(value=str(asr_sec.get("mode") or "local"))
        tk.Label(win, text="Speech Recognition (ASR)", fg="#94A3B8", bg="#111622", font=("Segoe UI", 9, "bold"), anchor="w").pack(fill="x", padx=18, pady=(10, 2))
        asr_row = tk.Frame(win, bg="#111622")
        asr_row.pack(fill="x", padx=18)
        tk.Radiobutton(asr_row, text="Built-in Local (SenseVoice int8)", variable=asr_mode_var, value="local", bg="#111622", fg="#F8FAFC", selectcolor="#1E293B").pack(side="left")
        tk.Radiobutton(asr_row, text="Remote ASR API", variable=asr_mode_var, value="http", bg="#111622", fg="#F8FAFC", selectcolor="#1E293B").pack(side="left", padx=12)
        asr_key_e = add_field("Remote ASR API Key (optional)", "", secret=True)

        tgt_var = tk.StringVar(value="android" if dev_data.get("configured_target") == "android" else "windows")
        tk.Label(win, text="Control Target", fg="#94A3B8", bg="#111622", font=("Segoe UI", 9, "bold"), anchor="w").pack(fill="x", padx=18, pady=(10, 2))
        tgt_row = tk.Frame(win, bg="#111622")
        tgt_row.pack(fill="x", padx=18)
        tk.Radiobutton(tgt_row, text="🪟 Windows Desktop", variable=tgt_var, value="windows", bg="#111622", fg="#F8FAFC", selectcolor="#1E293B").pack(side="left")
        tk.Radiobutton(tgt_row, text="📱 Android Phone (ADB)", variable=tgt_var, value="android", bg="#111622", fg="#F8FAFC", selectcolor="#1E293B").pack(side="left", padx=12)

        btn_row = tk.Frame(win, bg="#111622")
        btn_row.pack(fill="x", padx=18, pady=18)

        def save_all() -> None:
            payload: dict[str, Any] = {
                "url": url_e.get().strip(),
                "model": mod_e.get().strip(),
                "asr": {"mode": asr_mode_var.get()},
            }
            if key_e.get().strip():
                payload["token"] = key_e.get().strip()
            if asr_key_e.get().strip():
                payload["asr"]["api_key"] = asr_key_e.get().strip()
            try:
                req1 = urllib.request.Request(f"{http_base}/v1/config", data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}, method="POST")
                urllib.request.urlopen(req1, timeout=3.0).read()
                req2 = urllib.request.Request(f"{http_base}/v1/device", data=json.dumps({"device_target": tgt_var.get()}).encode(), headers={"Content-Type": "application/json"}, method="POST")
                urllib.request.urlopen(req2, timeout=3.0).read()
            except Exception as exc:
                print(f"[WIN-SETTINGS] Save failed: {exc}", flush=True)
            win.destroy()

        tk.Button(btn_row, text="Open Web Mirror", command=lambda: webbrowser.open(f"{http_base}/console"), bg="#1E293B", fg="#E2E8F0", relief="flat", padx=10, pady=5).pack(side="left")
        tk.Button(btn_row, text="Save & Apply", command=save_all, bg="#0284C7", fg="#FFFFFF", relief="flat", font=("Segoe UI", 9, "bold"), padx=14, pady=5).pack(side="right")

    def clear_ink(self) -> None:
        self.canvas.delete("all")
        self._ink_items.clear()
        self._caption_ids.clear()
        self._caption_expiry = 0.0

    def _show_caption(self, text: str, ttl_ms: int = 6500) -> None:
        for cid in self._caption_ids:
            self.canvas.delete(cid)
        self._caption_ids.clear()
        if not text.strip():
            return
        cx = self.screen_w // 2
        cy = self.screen_h - 148
        tid = self.canvas.create_text(
            cx,
            cy,
            text=text.strip(),
            fill="#F8FAFC",
            font=("Segoe UI", 13, "bold"),
            width=min(760, self.screen_w - 120),
            justify="center",
        )
        bbox = self.canvas.bbox(tid) or (cx - 160, cy - 20, cx + 160, cy + 20)
        pad_x, pad_y = 20, 11
        rid = self.canvas.create_rectangle(
            bbox[0] - pad_x,
            bbox[1] - pad_y,
            bbox[2] + pad_x,
            bbox[3] + pad_y,
            fill="#0F172A",
            outline="#38BDF8",
            width=1,
        )
        self.canvas.tag_lower(rid, tid)
        self._caption_ids = [rid, tid]
        self._caption_expiry = time.monotonic() + max(2.0, min(20.0, ttl_ms / 1000.0))

    def _apply_ink(self, data: dict[str, Any]) -> None:
        shape = str(data.get("shape", "")).lower()
        if shape == "clear":
            self.clear_ink()
            return
        params = data.get("params") or {}
        raw_ttl = int(data.get("ttl_ms") or 10_000)
        eff_ttl_s = min(20.0, max(2.0, (raw_ttl if raw_ttl > 0 else 10_000) / 1000.0))
        expiry = time.monotonic() + eff_ttl_s

        if shape == "caption":
            self._show_caption(str(params.get("text", "")), int(eff_ttl_s * 1000))
            return

        color = _resolve_hex_color(data.get("color"), "#FFB547" if shape == "marker" else "#FF685C")
        fw = float(params.get("frame_w") or self.screen_w)
        fh = float(params.get("frame_h") or self.screen_h)

        if shape == "label":
            txt = str(params.get("text", "")).strip()
            if not txt:
                return
            nx = params.get("nx")
            ny = params.get("ny")
            if nx is not None and ny is not None:
                lx, ly = int(float(nx) * self.screen_w), int(float(ny) * self.screen_h)
            else:
                lx = int(float(params.get("x", 0)) / max(1.0, fw) * self.screen_w)
                ly = int(float(params.get("y", 0)) / max(1.0, fh) * self.screen_h)
            tid = self.canvas.create_text(lx, ly, text=txt, fill="#FFFFFF", font=("Segoe UI", 12, "bold"), anchor="nw")
            bbox = self.canvas.bbox(tid) or (lx, ly, lx + 80, ly + 24)
            rid = self.canvas.create_rectangle(
                bbox[0] - 10, bbox[1] - 5, bbox[2] + 10, bbox[3] + 5, fill="#111827", outline=color, width=2
            )
            self.canvas.tag_lower(rid, tid)
            self._extend_and_record([rid, tid], expiry)
            return

        npts = params.get("norm_points") or []
        pts: list[int] = []
        if npts:
            for pair in npts:
                if len(pair) >= 2:
                    pts.extend((int(float(pair[0]) * self.screen_w), int(float(pair[1]) * self.screen_h)))
        else:
            for pair in params.get("points") or []:
                if len(pair) >= 2:
                    pts.extend((
                        int(float(pair[0]) / max(1.0, fw) * self.screen_w),
                        int(float(pair[1]) / max(1.0, fh) * self.screen_h),
                    ))
        if len(pts) >= 4:
            width = max(2, int(round(float(params.get("width") or (22 if shape == "marker" else 5)))))
            lid = self.canvas.create_line(*pts, fill=color, width=width, capstyle="round", joinstyle="round", smooth=True)
            self._extend_and_record([lid], expiry)

    def _extend_and_record(self, ids: list[int], expiry: float) -> None:
        self._ink_items = [(old_ids, max(old_exp, expiry)) for old_ids, old_exp in self._ink_items]
        self._ink_items.append((ids, expiry))

    def _show_ripple(self, px: int, py: int) -> None:
        r = 18
        oid = self.canvas.create_oval(px - r, py - r, px + r, py + r, outline="#22D3EE", width=2)
        self._ink_items.append(([oid], time.monotonic() + 0.45))

    def _ui_tick(self) -> None:
        now = time.monotonic()
        # Drain incoming events from network thread
        while True:
            try:
                kind, payload = self.ui_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "status":
                lbl = str(payload)
                self.state_lbl.configure(text=lbl.upper()[:12])
                is_work = lbl.lower() in ("working", "action", "thinking")
                self.dot_lbl.configure(fg="#38BDF8" if is_work else ("#94A3B8" if lbl.lower() == "paused" else "#34D399"))
                if is_work and not self.task_active:
                    self.task_active = True
                    self.stop_btn.pack(side="right", padx=(2, 2), pady=11)
                elif not is_work and self.task_active:
                    self.task_active = False
                    self.stop_btn.pack_forget()
            elif kind == "ink":
                self._apply_ink(payload)
            elif kind == "say":
                self._show_caption(str(payload), 7000)
            elif kind == "ripple":
                self._show_ripple(int(payload[0]), int(payload[1]))

        # Auto-expire on-screen drawings & captions
        if self._ink_items:
            keep: list[tuple[list[int], float]] = []
            for ids, exp in self._ink_items:
                if now >= exp:
                    for cid in ids:
                        self.canvas.delete(cid)
                else:
                    keep.append((ids, exp))
            self._ink_items = keep

        if self._caption_ids and now >= self._caption_expiry:
            for cid in self._caption_ids:
                self.canvas.delete(cid)
            self._caption_ids.clear()

        if not self.stop_flag.is_set():
            self.root.after(40, self._ui_tick)

    async def _network_main(self) -> None:
        import websockets

        self.net_loop = asyncio.get_running_loop()
        self.out_queue = asyncio.Queue()
        seq = 0
        t0 = time.monotonic()

        while not self.stop_flag.is_set():
            try:
                async with websockets.connect(self.ws_url, max_size=24 * 1024 * 1024) as ws:
                    self.ui_queue.put(("status", "Listening"))
                    await ws.send(json.dumps({
                        "type": "session.create",
                        "id": "win_init",
                        "ts": 0.0,
                        "data": {
                            "client": "MiniSkydive-Windows/0.1",
                            "mode": "drive",
                            "modes": ["drive", "dry-run"],
                            "drive_consent": True,
                            "capabilities": ["fresh_frame"],
                            "displays": [{
                                "id": 1,
                                "width_pt": self.screen_w,
                                "height_pt": self.screen_h,
                                "scale": 1.0,
                                "origin": [0, 0],
                            }],
                        },
                    }))

                    latest_sent_frame: dict[str, ScreenFrame | None] = {"frame": None}

                    async def sender_loop() -> None:
                        assert self.out_queue is not None
                        while not self.stop_flag.is_set():
                            kind, payload = await self.out_queue.get()
                            if kind == "json":
                                await ws.send(json.dumps(payload))
                            elif kind == "bytes":
                                await ws.send(payload)

                    async def screen_loop() -> None:
                        nonlocal seq
                        prev_gray: np.ndarray | None = None
                        last_emit = 0.0
                        while not self.stop_flag.is_set():
                            await asyncio.sleep(0.24)
                            try:
                                frame = await asyncio.to_thread(
                                    capture_windows_screen,
                                    max_edge=self.max_edge,
                                    jpeg_quality=58,
                                    seq=seq + 1,
                                )
                            except Exception:
                                continue
                            with Image.open(__import__("io").BytesIO(frame.jpeg_bytes)) as im:
                                gray = np.asarray(im.convert("L").resize((64, 36)), dtype=np.int16)
                            now = time.monotonic()
                            ratio = 1.0 if prev_gray is None else float(np.mean(np.abs(gray - prev_gray) >= 14))
                            if prev_gray is not None and ratio < 0.005 and (now - last_emit) < 2.0:
                                continue
                            prev_gray = gray
                            last_emit = now
                            seq += 1
                            latest_sent_frame["frame"] = frame
                            pkt = MEDIA_HEADER.pack(1, now - t0, seq) + frame.jpeg_bytes
                            await ws.send(pkt)
                            await ws.send(json.dumps({
                                "type": "media.frame.meta",
                                "data": {
                                    "seq": seq,
                                    "display": 1,
                                    "width": frame.width,
                                    "height": frame.height,
                                    "change_ratio": round(ratio, 4),
                                },
                            }))

                    async def mic_loop() -> None:
                        try:
                            import sounddevice as sd
                        except ImportError:
                            return
                        audio_q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=48)
                        loop = asyncio.get_running_loop()

                        def cb(indata: Any, _frames: int, _time_info: Any, _status: Any) -> None:
                            if self.live_on and not self.stop_flag.is_set():
                                data = bytes(indata)
                                try:
                                    loop.call_soon_threadsafe(audio_q.put_nowait, data)
                                except Exception:
                                    pass

                        aud_seq = 0
                        try:
                            with sd.RawInputStream(samplerate=24000, blocksize=960, channels=1, dtype="int16", callback=cb):
                                while not self.stop_flag.is_set():
                                    pcm = await audio_q.get()
                                    if not self.live_on:
                                        continue
                                    aud_seq += 1
                                    pkt = MEDIA_HEADER.pack(2, time.monotonic() - t0, aud_seq) + pcm
                                    await ws.send(pkt)
                        except Exception as exc:
                            print(f"[WIN-AUDIO] Microphone stream unavailable: {exc}", flush=True)

                    tasks = [
                        asyncio.create_task(sender_loop()),
                        asyncio.create_task(screen_loop()),
                        asyncio.create_task(mic_loop()),
                    ]
                    try:
                        async for raw in ws:
                            if not isinstance(raw, str):
                                continue
                            msg = json.loads(raw)
                            etype = msg.get("type", "")
                            d = msg.get("data") or {}
                            if etype == "computer.label.updated":
                                lbl = d.get("detail") or d.get("label") or "Listening"
                                self.ui_queue.put(("status", lbl))
                            elif etype == "ink.draw":
                                self.ui_queue.put(("ink", d))
                            elif etype == "say":
                                self.ui_queue.put(("say", d.get("text", "")))
                            elif etype == "media.frame.request":
                                req_id = d.get("request_id", "")
                                try:
                                    seq += 1
                                    fresh = await asyncio.to_thread(
                                        capture_windows_screen,
                                        max_edge=self.max_edge,
                                        jpeg_quality=58,
                                        seq=seq,
                                    )
                                    latest_sent_frame["frame"] = fresh
                                    await ws.send(MEDIA_HEADER.pack(1, time.monotonic() - t0, seq) + fresh.jpeg_bytes)
                                    await ws.send(json.dumps({
                                        "type": "media.frame.result",
                                        "data": {"request_id": req_id, "ok": True, "seq": seq},
                                    }))
                                except Exception:
                                    await ws.send(json.dumps({
                                        "type": "media.frame.result",
                                        "data": {"request_id": req_id, "ok": False},
                                    }))
                            elif etype == "computer.commands":
                                results = []
                                for item in d.get("cmds") or []:
                                    cid = item.get("cmd_id", "")
                                    line = str(item.get("line", ""))
                                    # Wire lines from SkydiveAppSession are translated into frame pixels
                                    wire_norm = line.strip()
                                    if wire_norm.startswith("double "):
                                        wire_norm = "double_click " + wire_norm[7:]
                                    elif wire_norm.startswith("click ") and wire_norm.endswith(" right"):
                                        wire_norm = "right_click " + wire_norm[6:-6].strip()
                                    parsed = parse_action_line(wire_norm)
                                    ok, err = True, None
                                    if parsed is not None:
                                        tgt = item.get("target")
                                        f_ref = latest_sent_frame["frame"]
                                        if tgt and f_ref and f_ref.width > 0:
                                            rx = int(float(tgt.get("x", 0)) / f_ref.width * self.screen_w)
                                            ry = int(float(tgt.get("y", 0)) / f_ref.height * self.screen_h)
                                            self.ui_queue.put(("ripple", (rx, ry)))
                                        res = await self.executor.execute(parsed, latest_sent_frame["frame"])
                                        ok, err = res.ok, res.error
                                    results.append({"cmd_id": cid, "ok": ok, "error": err, "at": time.time()})
                                await ws.send(json.dumps({"type": "computer.command.results", "data": {"results": results}}))
                    finally:
                        for t in tasks:
                            t.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)
            except Exception:
                self.ui_queue.put(("status", "Reconnecting"))
                await asyncio.sleep(1.5)

    def run(self) -> None:
        net_thread = threading.Thread(target=lambda: asyncio.run(self._network_main()), daemon=True)
        net_thread.start()
        self.root.after(40, self._ui_tick)
        self.root.mainloop()
        self.stop_flag.set()


class _HeadlessTkStub:
    """Minimal UI stub used when a minimal Python distribution lacks `_tkinter` (falls back to Edge/Browser `--app` UI)."""

    class _Widget:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            self._text = ""

        def pack(self, *_a: Any, **_kw: Any) -> None: pass
        def pack_forget(self) -> None: pass
        def bind(self, *_a: Any, **_kw: Any) -> None: pass
        def configure(self, **_kw: Any) -> None: pass
        def title(self, *_a: Any) -> None: pass
        def overrideredirect(self, *_a: Any) -> None: pass
        def attributes(self, *_a: Any) -> None: pass
        def wm_attributes(self, *_a: Any) -> None: pass
        def geometry(self, *_a: Any) -> None: pass
        def update_idletasks(self) -> None: pass
        def winfo_id(self) -> int: return 0
        def winfo_x(self) -> int: return 0
        def winfo_y(self) -> int: return 0
        def insert(self, *_a: Any) -> None: pass
        def get(self) -> str: return self._text
        def delete(self, *_a: Any) -> None: self._text = ""
        def create_text(self, *_a: Any, **_kw: Any) -> int: return 1
        def create_rectangle(self, *_a: Any, **_kw: Any) -> int: return 2
        def create_line(self, *_a: Any, **_kw: Any) -> int: return 3
        def create_oval(self, *_a: Any, **_kw: Any) -> int: return 4
        def bbox(self, *_a: Any) -> tuple[int, int, int, int]: return (0, 0, 100, 24)
        def tag_lower(self, *_a: Any) -> None: pass

    class StringVar:
        def __init__(self, value: str = "") -> None: self._v = value
        def get(self) -> str: return self._v
        def set(self, v: str) -> None: self._v = v

    class Tk(_Widget):
        def __init__(self) -> None:
            super().__init__()
            self._stopped = False

        def after(self, ms: int, fn: Any) -> None:
            if not self._stopped:
                threading.Timer(ms / 1000.0, fn).start()

        def mainloop(self) -> None:
            while not self._stopped:
                time.sleep(0.2)

        def destroy(self) -> None:
            self._stopped = True

    Toplevel = Frame = Label = Entry = Button = Radiobutton = Canvas = _Widget


def _load_tk_or_fallback(http_console_url: str) -> Any:
    try:
        import tkinter as tk

        return tk, False
    except Exception as exc:
        print(f"[WIN-UI] tkinter unavailable ({exc}); opening Web Console at {http_console_url}", flush=True)
        try:
            webbrowser.open(http_console_url)
        except Exception:
            pass
        return _HeadlessTkStub, True


def main() -> None:
    ap = argparse.ArgumentParser(description="MiniSkydive Native Windows Companion")
    ap.add_argument("--url", default="ws://127.0.0.1:8790/v1/session")
    ap.add_argument("--max-edge", type=int, default=1280)
    args = ap.parse_args()
    http_console = args.url.replace("wss://", "https://").replace("ws://", "http://").split("/v1/")[0] + "/console"
    tk_mod, _ = _load_tk_or_fallback(http_console)
    MiniSkydiveWindowsClient(args.url, max_edge=args.max_edge, tk_module=tk_mod).run()


if __name__ == "__main__":
    main()
