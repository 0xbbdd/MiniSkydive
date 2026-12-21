#!/usr/bin/env python3
"""Official-protocol SkyDive-Arena runner (5 categories x 13 games, ladder L1-L5 / 10-round cups,
real-time causal WebAudio speech + pitch ear, decoupled 85ms continuous motion-frame perception,
and official SkyDive-Arena-Exp JSON export).
"""

from __future__ import annotations

import argparse
import base64
import functools
import http.server
import io
import json
import math
import re
import socketserver
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import requests
from PIL import Image, ImageDraw

from methods import ALL_METHODS, DEFAULT_ASR_URL, DesktopMethodAgent, compute_image_diff_pct

_ARENA_VAD_MODEL = None
_NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")


def _midi_to_name(midi: int) -> str:
    n = int(midi)
    return f"{_NOTE_NAMES[n % 12]}{(n // 12) - 1}({n})"


def _has_human_speech(pcm_int16_bytes: bytes, sr: int = 16000) -> bool:
    """End-side Silero ONNX VAD (~0.1ms CPU) filters out non-speech sound effects/music before ASR."""
    global _ARENA_VAD_MODEL
    try:
        import torch
        from silero_vad import get_speech_timestamps, load_silero_vad

        if _ARENA_VAD_MODEL is None:
            _ARENA_VAD_MODEL = load_silero_vad(onnx=True)
        pcm_f32 = np.frombuffer(pcm_int16_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        if len(pcm_f32) < 3200:
            return False
        ts = get_speech_timestamps(
            torch.from_numpy(pcm_f32),
            _ARENA_VAD_MODEL,
            sampling_rate=sr,
            threshold=0.35,
            min_speech_duration_ms=200,
        )
        return len(ts) > 0
    except Exception:
        return True


# Official 5 categories x 13 interactive tasks
ALL_13_GAMES = (
    "cups",      # A1: Dynamic Vision
    "penguin",   # A2: Dynamic Vision
    "that",      # B1: Audio-Visual
    "chorus",    # B2: Audio-Visual
    "foley",     # B3: Audio-Visual
    "stop",      # C1: Real-Time Collaboration
    "studio",    # C2: Real-Time Collaboration
    "courier",   # D1: Long-Horizon Memory
    "festival",  # D2: Long-Horizon Memory
    "duet",      # E1: Comprehensive Challenge
    "desk",      # E2: Comprehensive Challenge
    "mask",      # E3: Comprehensive Challenge
    "robot",     # E4: Comprehensive Challenge (MuJoCo Conveyor Robot)
)


GAME_CATEGORY = {
    "cups": "A_dynamic_vision",
    "penguin": "A_dynamic_vision",
    "that": "B_audio_visual",
    "chorus": "B_audio_visual",
    "foley": "B_audio_visual",
    "stop": "C_realtime_collab",
    "studio": "C_realtime_collab",
    "courier": "D_long_memory",
    "festival": "D_long_memory",
    "duet": "E_comprehensive",
    "desk": "E_comprehensive",
    "mask": "E_comprehensive",
    "robot": "E_comprehensive",
}


class _QuietHTTPRequestHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def start_local_arena_server(arena_dir: Path) -> Tuple[_ThreadedHTTPServer, str]:
    """Serve SkyDive-Arena over http://127.0.0.1:<port> so Web Crypto, Web Workers, and WASM have a secure origin."""
    handler = functools.partial(_QuietHTTPRequestHandler, directory=str(arena_dir.resolve()))
    httpd = _ThreadedHTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, f"http://127.0.0.1:{port}"

PLAYWRIGHT_KEY_MAP = {
    "enter": "Enter",
    "return": "Enter",
    "space": "Space",
    " ": "Space",
    "esc": "Escape",
    "escape": "Escape",
    "tab": "Tab",
    "backspace": "Backspace",
    "delete": "Delete",
    "del": "Delete",
    "up": "ArrowUp",
    "arrowup": "ArrowUp",
    "down": "ArrowDown",
    "arrowdown": "ArrowDown",
    "left": "ArrowLeft",
    "arrowleft": "ArrowLeft",
    "right": "ArrowRight",
    "arrowright": "ArrowRight",
    "home": "Home",
    "end": "End",
    "pageup": "PageUp",
    "pagedown": "PageDown",
    "ctrl": "Control",
    "control": "Control",
    "cmd": "Meta",
    "meta": "Meta",
    "alt": "Alt",
    "shift": "Shift",
}


def normalize_pw_key(k: str) -> str:
    s = str(k or "").strip()
    if not s:
        return ""
    low = s.lower()
    if low in PLAYWRIGHT_KEY_MAP:
        return PLAYWRIGHT_KEY_MAP[low]
    if len(s) == 1:
        return s
    return s[0].upper() + s[1:]


def annotate_pointer_marker(
    jpeg_bytes: bytes,
    ptr_xy: Optional[Tuple[int, int]],
    held: bool = False,
) -> bytes:
    """Draw red crosshair at last pointer position (plus green outer ring while mouse_down is held),
    matching MiniSkydive runtime._annotate_pointer_marker."""
    if ptr_xy is None:
        return jpeg_bytes
    try:
        with Image.open(io.BytesIO(jpeg_bytes)) as im:
            im = im.convert("RGB")
            draw = ImageDraw.Draw(im)
            cx, cy = int(ptr_xy[0]), int(ptr_xy[1])
            rad = 13
            if held:
                draw.ellipse((cx - 20, cy - 20, cx + 20, cy + 20), outline=(34, 230, 110), width=3)
            draw.ellipse((cx - rad - 1, cy - rad - 1, cx + rad + 1, cy + rad + 1), outline=(255, 255, 255), width=2)
            draw.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), outline=(255, 32, 32), width=3)
            draw.line((cx - rad - 6, cy, cx + rad + 6, cy), fill=(255, 32, 32), width=2)
            draw.line((cx, cy - rad - 6, cx, cy + rad + 6), fill=(255, 32, 32), width=2)
            draw.ellipse((cx - 3, cy - 3, cx + 3, cy + 3), fill=(255, 32, 32))
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=85)
            return buf.getvalue()
    except Exception:
        return jpeg_bytes


def inject_arena_hooks(context) -> None:
    """Inject download JSON interceptor + strictly causal WebAudio speech & musical pitch capture."""
    context.add_init_script("""
    (() => {
      // 1. Default role to 'agent' matching SkyDive-Arena-Exp official agent logs
      try {
        localStorage.setItem('lca.2.role', JSON.stringify('agent'));
      } catch (e) {}

      // 2. Intercept Blob JSON downloads in top window AND iframes (#cupGame)
      window.__skydiveCapturedLogs = [];
      const origCreateObjectURL = URL.createObjectURL.bind(URL);
      URL.createObjectURL = function(blob) {
        try {
          if (blob && (blob.type === 'application/json' || blob.size < 2000000)) {
            blob.text().then(txt => {
              try {
                const parsed = JSON.parse(txt);
                window.__skydiveCapturedLogs.push(parsed);
                try {
                  if (window.top && window.top !== window) {
                    window.top.__skydiveCapturedLogs = window.top.__skydiveCapturedLogs || [];
                    window.top.__skydiveCapturedLogs.push(parsed);
                  }
                } catch (e2) {}
              } catch (e) {}
            });
          }
        } catch (e) {}
        return origCreateObjectURL(blob);
      };

      // 3. Strictly causal WebAudio PCM capture for speech clips (AudioBufferSourceNode)
      window.__skydiveAudioQueue = [];
      window.__skydiveToneQueue = [];
      window.__skydiveSelfActionAt = -1e9;
      let clipSeq = 0;
      let toneSeq = 0;

      for (const evType of ['keydown', 'pointerdown', 'mousedown']) {
        window.addEventListener(evType, () => {
          window.__skydiveSelfActionAt = performance.now();
        }, true);
      }

      function downsampleToInt16B64(floatArr, inRate, outRate) {
        const ratio = inRate / outRate;
        const outLen = Math.max(1, Math.floor(floatArr.length / ratio));
        const bytes = new Uint8Array(outLen * 2);
        const view = new DataView(bytes.buffer);
        for (let i = 0; i < outLen; i++) {
          const idx = Math.min(floatArr.length - 1, Math.floor(i * ratio));
          const s = Math.max(-1, Math.min(1, floatArr[idx]));
          view.setInt16(i * 2, s < 0 ? s * 0x8000 : s * 0x7FFF, true);
        }
        let bin = '';
        const chunk = 8192;
        for (let i = 0; i < bytes.length; i += chunk) {
          bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
        }
        return btoa(bin);
      }

      if (typeof AudioBufferSourceNode !== 'undefined') {
        const origStart = AudioBufferSourceNode.prototype.start;
        const origStop = AudioBufferSourceNode.prototype.stop;
        AudioBufferSourceNode.prototype.start = function(when, offset, duration) {
          try {
            const buf = this.buffer;
            const ctx = this.context;
            // SkyDive-Arena say() voice clips ALWAYS use 24000 Hz mono buffers (arena.js:465);
            // synthesized noise/foley SFX buffers use ctx.sampleRate (44100/48000 Hz) and must NOT trigger speech hold/ASR!
            if (buf && ctx && buf.length > 800 && buf.sampleRate === 24000) {
              const sr = 24000;
              const offSec = Math.max(0, Number(offset) || 0);
              const startSample = Math.min(buf.length, Math.floor(offSec * sr));
              const maxSamples = duration ? Math.min(buf.length - startSample, Math.floor(Number(duration) * sr)) : (buf.length - startSample);
              if (maxSamples >= Math.floor(sr * 0.28)) {
                const raw = buf.getChannelData(0).subarray(startSample, startSample + maxSamples);
                const nowCtx = ctx.currentTime || 0;
                const delaySec = Math.max(0, (Number(when) || 0) - nowCtx);
                const durMs = (maxSamples / sr) * 1000;
                const playAtPerfMs = performance.now() + delaySec * 1000;
                const entry = {
                  id: ++clipSeq,
                  playAtPerfMs,
                  endAtPerfMs: playAtPerfMs + durMs,
                  durMs: Math.round(durMs),
                  cancelled: false,
                  consumed: false,
                  b64: downsampleToInt16B64(raw, sr, 16000),
                };
                this.__skydiveClipEntry = entry;
                window.__skydiveAudioQueue.push(entry);
              }
            }
          } catch (e) {}
          return origStart.apply(this, arguments);
        };
        AudioBufferSourceNode.prototype.stop = function() {
          try {
            if (this.__skydiveClipEntry && performance.now() < this.__skydiveClipEntry.playAtPerfMs) {
              this.__skydiveClipEntry.cancelled = true;
            }
          } catch (e) {}
          return origStop.apply(this, arguments);
        };
      }

      // 4. Strictly causal WebAudio musical tone ear (OscillatorNode -> GainNode chain)
      if (typeof AudioNode !== 'undefined' && typeof AudioParam !== 'undefined' && typeof OscillatorNode !== 'undefined') {
        const origConnect = AudioNode.prototype.connect;
        AudioNode.prototype.connect = function(dest) {
          try { if (dest) this.__skydiveDest = dest; } catch (e) {}
          return origConnect.apply(this, arguments);
        };
        const origSetVal = AudioParam.prototype.setValueAtTime;
        AudioParam.prototype.setValueAtTime = function(v, t) {
          try {
            const nv = Number(v);
            if (Number.isFinite(nv)) {
              if (this.__skydiveInitVal === undefined) this.__skydiveInitVal = nv;
              this.__skydivePeak = Math.max(this.__skydivePeak || 0, nv);
            }
          } catch (e) {}
          return origSetVal.apply(this, arguments);
        };
        for (const fnName of ['linearRampToValueAtTime', 'exponentialRampToValueAtTime']) {
          const origRamp = AudioParam.prototype[fnName];
          if (origRamp) {
            AudioParam.prototype[fnName] = function(v, t) {
              try {
                const nv = Number(v);
                if (Number.isFinite(nv)) {
                  this.__skydivePeak = Math.max(this.__skydivePeak || 0, nv);
                  if (this.__skydiveInitVal !== undefined && Math.abs(nv - this.__skydiveInitVal) > 15) {
                    this.__skydiveRamped = true;
                  }
                }
              } catch (e) {}
              return origRamp.apply(this, arguments);
            };
          }
        }
        const origOscStart = OscillatorNode.prototype.start;
        const origOscStop = OscillatorNode.prototype.stop;
        OscillatorNode.prototype.start = function(when) {
          try {
            const nowCtx = this.context ? (this.context.currentTime || 0) : 0;
            this.__skydiveStartCtx = (when !== undefined && Number(when) > nowCtx) ? Number(when) : nowCtx;
          } catch (e) {}
          return origOscStart.apply(this, arguments);
        };
        OscillatorNode.prototype.stop = function(stopWhen) {
          try {
            const ctx = this.context;
            if (ctx && this.frequency && !this.frequency.__skydiveRamped) {
              const nowCtx = ctx.currentTime || 0;
              const startCtx = this.__skydiveStartCtx !== undefined ? this.__skydiveStartCtx : nowCtx;
              const endCtx = (stopWhen !== undefined && Number(stopWhen) > startCtx) ? Number(stopWhen) : (startCtx + 0.18);
              const durMs = (endCtx - startCtx) * 1000;
              const freq = Number(this.frequency.__skydiveInitVal !== undefined ? this.frequency.__skydiveInitVal : this.frequency.value) || 0;
              let effGain = 1.0;
              let cur = this.__skydiveDest;
              for (let hop = 0; hop < 4 && cur; hop++) {
                if (cur.gain) {
                  const pk = cur.gain.__skydivePeak !== undefined ? cur.gain.__skydivePeak : Number(cur.gain.value);
                  if (Number.isFinite(pk) && pk > 0) effGain *= pk;
                }
                cur = cur.__skydiveDest;
              }
              if (freq >= 220 && freq <= 1700 && effGain >= 0.13 && durMs >= 95 && durMs <= 2500) {
                const playAtPerfMs = performance.now() + Math.max(0, startCtx - nowCtx) * 1000;
                // Suppress self-generated keypress/click feedback echo triggered within 85ms of user input
                if (Math.abs(playAtPerfMs - (window.__skydiveSelfActionAt || -1e9)) < 85) {
                  return origOscStop.apply(this, arguments);
                }
                const midi = Math.round(69 + 12 * Math.log2(freq / 440));
                window.__skydiveToneQueue.push({
                  id: ++toneSeq,
                  playAtPerfMs,
                  endAtPerfMs: playAtPerfMs + durMs,
                  durMs: Math.round(durMs),
                  freqHz: Math.round(freq),
                  midi,
                  gain: +effGain.toFixed(3),
                  consumed: false,
                });
              }
            }
          } catch (e) {}
          return origOscStop.apply(this, arguments);
        };
      }
    })();
    """)


def is_streaming_audio_method(method: str) -> bool:
    """Methods with continuous streaming duplex audio perception (Design 1 enabled)."""
    return method in (
        "miniskydive_ours",
        "miniskydive_fast",
        "miniskydive_no_mem",
        "miniskydive_split_ctx",
        "open_skydive",
        "minicpm_o",
        "qwen_omni_30b",
    )


def has_active_unconsumed_speech(page, endpoint_ms: int = 650) -> bool:
    """Check if a speech utterance is currently playing (used by half-duplex speech hold)."""
    try:
        return bool(page.evaluate("""(epMs) => {
          const now = performance.now();
          const q = window.__skydiveAudioQueue || [];
          return q.some(c => !c.cancelled && !c.consumed && now >= c.playAtPerfMs && now < (c.endAtPerfMs + epMs));
        }""", endpoint_ms))
    except Exception:
        return False


def poll_causal_asr(
    page,
    asr_url: str,
    asr_model: str,
    method: str,
    transcript_history: List[Tuple[float, str]],
    t_game_start: float,
) -> List[str]:
    """Pull strictly causal live speech clips that have already played and transcribe via Qwen3-ASR."""
    is_streaming = is_streaming_audio_method(method)
    endpoint_ms = 650
    try:
        clips = page.evaluate("""([isStreaming, epMs]) => {
          const now = performance.now();
          const out = [];
          const q = window.__skydiveAudioQueue || [];
          for (const c of q) {
            if (c.cancelled || c.consumed) continue;
            const readyAt = isStreaming ? (c.playAtPerfMs + Math.min(c.durMs, 350)) : (c.endAtPerfMs + epMs);
            if (now >= readyAt) {
              c.consumed = true;
              out.push({id: c.id, durMs: c.durMs, b64: c.b64});
            }
          }
          return out;
        }""", [is_streaming, endpoint_ms])
    except Exception:
        clips = []

    newly_heard: List[str] = []
    for c in (clips or [])[-4:]:
        try:
            pcm_bytes = base64.b64decode(c["b64"])
            if len(pcm_bytes) < 3200:
                continue
            if not _has_human_speech(pcm_bytes, sr=16000):
                continue
            buf = io.BytesIO()
            with wave.open(buf, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(pcm_bytes)
            r = requests.post(
                f"{asr_url.rstrip('/')}/audio/transcriptions",
                files={"file": ("clip.wav", buf.getvalue(), "audio/wav")},
                data={"model": asr_model},
                timeout=10,
            )
            if r.status_code == 200:
                txt = str(r.json().get("text") or "").strip()
                if txt:
                    rel_t = round(time.perf_counter() - t_game_start, 1)
                    transcript_history.append((rel_t, txt))
                    newly_heard.append(f"[t={rel_t}s] {txt}")
        except Exception:
            continue
    return newly_heard


def poll_causal_tones(
    page,
    method: str,
    tone_history: List[Tuple[float, int]],
    t_game_start: float,
) -> List[str]:
    """Pull strictly causal musical notes that have already played (deduplicating simultaneous harmonics)."""
    is_streaming = is_streaming_audio_method(method)
    try:
        res = page.evaluate("""(isStreaming) => {
          const now = performance.now();
          const out = [];
          const q = window.__skydiveToneQueue || [];
          for (const c of q) {
            if (c.consumed) continue;
            const readyAt = isStreaming ? c.playAtPerfMs : c.endAtPerfMs;
            if (now >= readyAt) {
              c.consumed = true;
              out.push({playAtPerfMs: c.playAtPerfMs, midi: c.midi, gain: c.gain, durMs: c.durMs});
            }
          }
          return {now, out};
        }""", is_streaming)
        now_perf = float(res["now"])
        raw_tones = res["out"]
    except Exception:
        now_perf = None
        raw_tones = []

    if not raw_tones:
        return []
    raw_tones.sort(key=lambda x: x["playAtPerfMs"])
    grouped: List[List[Dict[str, Any]]] = []
    for item in raw_tones:
        if grouped and abs(item["playAtPerfMs"] - grouped[-1][0]["playAtPerfMs"]) <= 45.0:
            grouped[-1].append(item)
        else:
            grouped.append([item])

    now_rel = time.perf_counter() - t_game_start
    notes_out: List[str] = []
    for grp in grouped[-16:]:
        fundamental = max(grp, key=lambda x: (x["gain"], -x["midi"]))
        if now_perf is not None:
            note_rel = max(0.0, now_rel - max(0.0, (now_perf - fundamental["playAtPerfMs"]) / 1000.0))
        else:
            note_rel = now_rel
        midi_val = int(fundamental["midi"])
        prev_midi = tone_history[-1][1] if (tone_history and (note_rel - tone_history[-1][0]) < 2.2) else None
        tone_history.append((note_rel, midi_val))
        if len(tone_history) > 200:
            del tone_history[:-200]
        delta_str = f",Δ={midi_val - prev_midi:+d}" if prev_midi is not None else ""
        notes_out.append(f"t={note_rel:.2f}s:{_midi_to_name(midi_val)}{delta_str}")
    return notes_out


def execute_playwright_action(
    page,
    action: Dict[str, Any],
    mouse_state: Dict[str, Any],
    is_chained: bool = False,
    already_waited_ms: float = 0.0,
    on_wait_slice=None,
) -> None:
    """Execute one action while preserving persistent mouse_down state and smooth pointer trajectories."""
    t = action["type"]
    try:
        if t == "click":
            if mouse_state["held"]:
                page.mouse.up()
                mouse_state["held"] = False
            page.mouse.click(action["x"], action["y"])
            mouse_state["xy"] = (action["x"], action["y"])
        elif t == "double_click":
            if mouse_state["held"]:
                page.mouse.up()
                mouse_state["held"] = False
            page.mouse.dblclick(action["x"], action["y"])
            mouse_state["xy"] = (action["x"], action["y"])
        elif t == "right_click":
            if mouse_state["held"]:
                page.mouse.up()
                mouse_state["held"] = False
            page.mouse.click(action["x"], action["y"], button="right")
            mouse_state["xy"] = (action["x"], action["y"])
        elif t == "move":
            steps = 8 if mouse_state["held"] else 3
            page.mouse.move(action["x"], action["y"], steps=steps)
            mouse_state["xy"] = (action["x"], action["y"])
        elif t == "mouse_down":
            page.mouse.move(action["x"], action["y"], steps=8 if mouse_state["held"] else 3)
            if not mouse_state["held"]:
                page.mouse.down()
                mouse_state["held"] = True
            mouse_state["xy"] = (action["x"], action["y"])
        elif t == "mouse_up":
            page.mouse.move(action["x"], action["y"], steps=4)
            if mouse_state["held"]:
                page.mouse.up()
                mouse_state["held"] = False
            mouse_state["xy"] = (action["x"], action["y"])
        elif t == "drag":
            if mouse_state["held"]:
                page.mouse.up()
                mouse_state["held"] = False
            x1, y1, x2, y2 = action["x1"], action["y1"], action["x2"], action["y2"]
            page.mouse.move(x1, y1)
            page.mouse.down()
            for step_i in range(1, 15):
                frac = step_i / 14.0
                page.mouse.move(x1 + (x2 - x1) * frac, y1 + (y2 - y1) * frac)
                page.wait_for_timeout(12)
            # Hold briefly at drag destination so rate-limited continuous/physics cursors reach (x2, y2) before mouseup
            dist_px = math.hypot(x2 - x1, y2 - y1)
            hold_rem = min(840, max(560, int(dist_px * 2.6)))
            while hold_rem > 0:
                sl = min(80, hold_rem)
                page.wait_for_timeout(sl)
                hold_rem -= sl
                if on_wait_slice is not None:
                    on_wait_slice()
            page.mouse.up()
            mouse_state["xy"] = (x2, y2)
        elif t == "stroke":
            if mouse_state["held"]:
                page.mouse.up()
                mouse_state["held"] = False
            pts = action["points"]
            page.mouse.move(pts[0][0], pts[0][1])
            page.mouse.down()
            for px, py in pts[1:]:
                page.mouse.move(px, py, steps=5)
            page.mouse.up()
            mouse_state["xy"] = (pts[-1][0], pts[-1][1])
        elif t == "type":
            page.keyboard.type(action["text"], delay=15)
        elif t == "key":
            raw_k = str(action.get("key") or "").strip()
            if "+" in raw_k:
                keys = [normalize_pw_key(p) for p in raw_k.split("+") if normalize_pw_key(p)]
                if keys:
                    has_arrow = any(k in ("ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight") for k in keys)
                    page.keyboard.press("+".join(keys), delay=180 if has_arrow else 0)
            else:
                k = normalize_pw_key(raw_k)
                if k:
                    hold_ms = 150 if k in ("ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight") else 0
                    page.keyboard.press(k, delay=hold_ms)
        elif t == "hotkey":
            keys = [normalize_pw_key(k) for k in action["keys"] if normalize_pw_key(k)]
            if keys:
                has_arrow = any(k in ("ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight") for k in keys)
                page.keyboard.press("+".join(keys), delay=180 if has_arrow else 0)
        elif t == "scroll":
            page.mouse.wheel(0, -int(action["dy"]) * 80)
        elif t == "wait":
            if is_chained:
                total_ms = int(min(max(float(action["seconds"]), 0.03), 1.20) * 1000)
            else:
                req_ms = int(min(max(float(action["seconds"]), 0.04), 0.16) * 1000)
                total_ms = max(12, req_ms - int(already_waited_ms * 0.85))
            rem = total_ms
            while rem > 0:
                sl = min(80, rem)
                page.wait_for_timeout(sl)
                rem -= sl
                if on_wait_slice is not None:
                    on_wait_slice()
    except Exception:
        pass


def extract_live_dom_cues_and_round(page, game: str) -> Tuple[str, str]:
    """Single-IPC (~1.5ms) extraction of visible HUD captions and current round label."""
    try:
        res = page.evaluate("""(game) => {
          const sel = game === 'cups'
            ? '#hudLevel, #hudLevelName, #hudTags, #capMain, #capSub, #hudRound, #hudScore, #bannerIn, [aria-live]'
            : '.playinfo, .hud, .rb-hud, .rb-rules, .rb-grip, .rb-toast, .rb-card, .rb-guide, .note, .cue, .dt-msg, .status, .caption, .banner, .toast, .prompt, .eyebrow, [aria-live], canvas[aria-label]';
          const out = [];
          const els = document.querySelectorAll(sel);
          for (let i = 0; i < els.length && out.length < 10; i++) {
            const el = els[i];
            if (!el || el.hidden) continue;
            if (el.tagName === 'BUTTON' && el.disabled) continue;
            const st = getComputedStyle(el);
            if (st.display === 'none' || st.visibility === 'hidden') continue;
            if (el.offsetParent === null && st.position !== 'fixed' && st.position !== 'absolute') continue;
            let t = (el.innerText || el.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim();
            if (t && !out.includes(t)) out.push(t);
          }
          const rEl = game === 'cups' ? document.querySelector('#hudRound') : null;
          const rTxt = rEl ? (rEl.innerText || '').trim() : '';
          return {cues: out.slice(0, 8).join(' | ').slice(0, 520), round: rTxt};
        }""", game)
        return str(res.get("cues") or ""), str(res.get("round") or "")
    except Exception:
        return "", ""


def _read_vllm_prefix_cache_counters(metrics_url: str = "http://127.0.0.1:8000/metrics") -> Optional[Tuple[float, float]]:
    """Read ground-truth vLLM prefix cache (hits, queries) from local Prometheus /metrics."""
    try:
        r = requests.get(metrics_url, timeout=1.5)
        if r.status_code != 200:
            return None
        hits = queries = None
        for ln in r.text.splitlines():
            if ln.startswith("vllm:prefix_cache_hits_total"):
                hits = float(ln.rsplit(" ", 1)[-1])
            elif ln.startswith("vllm:prefix_cache_queries_total"):
                queries = float(ln.rsplit(" ", 1)[-1])
        if hits is not None and queries is not None:
            return hits, queries
    except Exception:
        pass
    return None


def safe_screenshot(page, cdp=None, quality: int = 85, retries: int = 3) -> bytes:
    last_err: Optional[Exception] = None
    for _ in range(retries):
        try:
            if cdp is not None:
                res = cdp.send("Page.captureScreenshot", {"format": "jpeg", "quality": quality})
                return base64.b64decode(res["data"])
            return page.screenshot(type="jpeg", quality=quality, timeout=10000)
        except Exception as e:
            last_err = e
            cdp = None
            try:
                page.wait_for_timeout(80)
            except Exception:
                pass
    raise last_err  # type: ignore[misc]


def detect_screen_state(page, game: str) -> str:
    """Returns 'final_result', 'level_countdown', or 'playing'."""
    try:
        if game == "cups":
            return page.evaluate("""() => {
              const dl = document.querySelector('#rDownload');
              if (dl && dl.offsetParent !== null) return 'final_result';
              const res = document.querySelector('#resultsCard');
              if (res && res.offsetParent !== null) return 'final_result';
              return 'playing';
            }""")
        return page.evaluate("""() => {
          if (document.querySelector('#stopRun')) return 'level_countdown';
          if (document.querySelector('#download')) return 'final_result';
          return 'playing';
        }""")
    except Exception:
        return "playing"


def capture_official_report(page, game: str) -> Optional[Dict[str, Any]]:
    """Click the official Export/Save Log button and read the captured SkyDive-Arena-Exp JSON."""
    try:
        if game == "cups":
            page.evaluate("() => { const b = document.querySelector('#rDownload'); if (b) b.click(); }")
            page.wait_for_timeout(450)
        else:
            page.evaluate("""() => {
              const st = document.querySelector('#stopRun');
              if (st && st.offsetParent !== null) st.click();
            }""")
            page.wait_for_timeout(300)
            has_dl = page.evaluate("() => !!document.querySelector('#download')")
            if not has_dl:
                page.evaluate("() => { const ex = document.querySelector('#exit'); if (ex) ex.click(); }")
                page.wait_for_timeout(450)
            page.evaluate("() => { const dl = document.querySelector('#download'); if (dl) dl.click(); }")
            page.wait_for_timeout(450)
        logs = page.evaluate("() => window.__skydiveCapturedLogs || []")
        if logs:
            return logs[-1]
    except Exception:
        pass
    return None


def extract_official_score(official_report: Optional[Dict[str, Any]], result_text: str) -> Optional[int]:
    if isinstance(official_report, dict):
        if official_report.get("average") is not None:
            return int(round(float(official_report["average"])))
        if official_report.get("score") is not None:
            return int(round(float(official_report["score"])))
    m = re.search(r"(\d+)\s*/\s*1000", result_text or "")
    return int(m.group(1)) if m else None


def read_official_prompt_and_start(page, game: str) -> str:
    """Open the official 'Skydive 提示词' modal (#agentGuide -> #prompt), copy & switch role to Agent, and click Start."""
    official_prompt = ""
    try:
        page.wait_for_selector("#agentGuide", state="visible", timeout=8000)
        page.locator("#agentGuide").click(timeout=4000)
        page.wait_for_selector("#prompt", state="visible", timeout=4000)
        official_prompt = (page.locator("#prompt").input_value() or "").strip()
        copy_btn = page.locator("#copy")
        if game != "cups" and copy_btn.count() > 0 and copy_btn.first.is_visible():
            copy_btn.first.click(timeout=3000)
            page.wait_for_timeout(150)
        close_sel = "#guideClose" if game == "cups" else "#close"
        close_loc = page.locator(close_sel)
        if close_loc.count() > 0 and close_loc.first.is_visible():
            close_loc.first.click(timeout=3000)
        page.wait_for_timeout(120)
    except Exception:
        try:
            official_prompt = " ".join(page.locator(".how-steps li, #entryRule li").all_text_contents()).strip()
        except Exception:
            official_prompt = ""

    # Click Start once to launch the official continuous ladder
    start_sel = "#btnStart" if game == "cups" else "#start"
    try:
        page.wait_for_selector(start_sel, state="visible", timeout=5000)
        page.locator(start_sel).click(timeout=5000)
    except Exception:
        for sel in ("#start", "#btnStart", "button.primary", ".start-btn"):
            loc = page.locator(sel).first
            if loc.is_visible():
                loc.click()
                break

    # Wait briefly if an embedded engine (e.g. WebGL2 / WASM worker) displays a startup loading overlay
    try:
        for _ in range(25):
            loading = page.evaluate("""() => {
                const g = document.querySelector('.rb-guide');
                return !!(g && !g.hidden);
            }""")
            if not loading:
                break
            page.wait_for_timeout(160)
    except Exception:
        pass

    # Guard top-bar navigation/quit/mute chrome from stray clicks during active play (fair across all baselines!)
    try:
        page.add_style_tag(
            content="#exit,#backHome,#home,#btnBack,#btnQuit,#btnRecords,#btnSound,#wordmark,#stopRun,#gear,#lang{pointer-events:none!important}"
        )
    except Exception:
        pass

    # Strip only the meta "click Start once" sentence since Start has just been clicked
    cleaned_lines = []
    for ln in official_prompt.splitlines():
        s = ln.strip()
        if not s:
            continue
        s = re.sub(r"点击[“\"]?开始(?:按钮)?[”\"]?一次[。.]?\s*", "", s)
        s = re.sub(r"Click Start once\.\s*", "", s)
        if s:
            cleaned_lines.append(s)
    return " ".join(cleaned_lines)


def run_one_game(
    page,
    arena_index: Path,
    game: str,
    agent: DesktopMethodAgent,
    asr_url: str,
    asr_model: str = "Qwen3-ASR-1.7B",
    lang: str = "zh",
    max_steps: int = 5000,
    max_seconds: float = 1800.0,
    base_http_url: Optional[str] = None,
    disable_recall: bool = False,
) -> Dict[str, Any]:
    agent.reset()
    try:
        page.evaluate("() => { window.__skydiveCapturedLogs = []; window.__skydiveAudioQueue = []; window.__skydiveToneQueue = []; }")
    except Exception:
        pass

    if base_http_url:
        if game == "cups":
            url = f"{base_http_url}/cups.html?lang={lang}"
        else:
            url = f"{base_http_url}/index.html?lang={lang}#{game}"
    else:
        if game == "cups":
            cups_html = arena_index.parent / "cups.html"
            url = f"{cups_html.resolve().as_uri()}?lang={lang}"
        else:
            url = f"{arena_index.resolve().as_uri()}?lang={lang}#{game}"

    try:
        page.goto("about:blank", wait_until="load")
    except Exception:
        pass
    page.goto(url, wait_until="load")
    page.wait_for_timeout(300)

    instructions = read_official_prompt_and_start(page, game)
    goal = (
        f"Play SkyDive-Arena official continuous ladder '{game}' (category: {GAME_CATEGORY.get(game, 'unknown')}). "
        f"Start has ALREADY been clicked and the ladder is live now. "
        f"Official Game Guide: {instructions or 'Follow on-screen visual and live audio cues accurately and fast.'} "
        "IMPORTANT: As the ladder advances across levels (L1, L2, ...), always follow the CURRENT level's live on-screen HUD/task panel and spoken audio cues! "
        "Actively play every round using mouse/keyboard actions (click, drag, stroke, mouse_down/move/mouse_up, key, type). "
        "Pay close attention to [LIVE AUDIO HEARD] speech instructions and [LIVE MUSICAL NOTES HEARD] melodies! "
        "Do NOT output DONE while the ladder is running; while watching a demo/shuffle/animation or waiting for a cue, "
        "update \"state\" with your tracked object/melody state and output wait 0.12 so you observe motion continuously."
    )

    try:
        cdp = page.context.new_cdp_session(page)
    except Exception:
        cdp = None
    vllm_kv_start = _read_vllm_prefix_cache_counters() if ("127.0.0.1" in agent.client.base_url or "localhost" in agent.client.base_url) else None

    # Design 1: decoupled continuous background perception during LLM inference/reflection & wait
    use_decoupled_stream = agent.method in ("miniskydive_ours", "miniskydive_fast", "miniskydive_no_mem", "miniskydive_split_ctx")
    is_half_duplex = not is_streaming_audio_method(agent.method)

    t_start = time.perf_counter()
    step_logs: List[Dict[str, Any]] = []
    ttfas: List[float] = []
    step_ms: List[float] = []
    prompt_toks = 0
    cached_toks = 0
    completion_toks = 0
    reasoning_toks = 0
    transcript_history: List[Tuple[float, str]] = []
    tone_history: List[Tuple[float, int]] = []
    pending_audio_for_reflect: List[str] = []
    total_asr_clips = 0
    total_tone_notes = 0
    llm_pool = ThreadPoolExecutor(max_workers=1)
    reflect_pool = ThreadPoolExecutor(max_workers=1)
    active_ref_fut = None
    last_state = "playing"
    last_cups_round = ""
    prev_png: Optional[bytes] = None
    mouse_state: Dict[str, Any] = {"held": False, "xy": None}
    round_frame_archive: List[Tuple[float, bytes]] = []
    last_motion_small: Optional[np.ndarray] = None
    prev_live_small: Optional[np.ndarray] = None
    motion_burst_frames: int = 0
    burst_recalled: bool = False
    nonwait_burst: int = 0
    actions_since_reflect: int = 0
    static_wait_streak: int = 0
    had_nonwait: bool = False
    last_nonwait_t: float = -1e9
    recent_motion_max_diff: float = 0.0

    def _fast_thumb(jbytes: bytes) -> Optional[np.ndarray]:
        try:
            with Image.open(io.BytesIO(jbytes)) as im:
                # Crop out top HUD/timer bar (top 14%) so shrinking countdown bars never mask stage settling
                w, h = im.size
                stage_im = im.crop((0, int(h * 0.14), w, h))
                return np.asarray(stage_im.convert("L").resize((160, 90)), dtype=np.int16)
        except Exception:
            return None

    def sample_background_motion() -> None:
        nonlocal last_motion_small, recent_motion_max_diff, motion_burst_frames, burst_recalled
        if not use_decoupled_stream:
            return
        try:
            raw_f = safe_screenshot(page, cdp=cdp, quality=62, retries=1)
            rel_t = time.perf_counter() - t_start
            th = _fast_thumb(raw_f)
            if th is None:
                return
            if last_motion_small is None:
                last_motion_small = th
                round_frame_archive.append((rel_t, raw_f))
                return
            dp = float((np.abs(th - last_motion_small) > 12).mean() * 100.0)
            if dp > recent_motion_max_diff:
                recent_motion_max_diff = dp
            if dp >= 0.9:
                last_motion_small = th
                round_frame_archive.append((rel_t, raw_f))
                if len(round_frame_archive) > 96:
                    del round_frame_archive[2:18]  # preserve initial reveal frames [0:2]
                if dp >= 1.4 and (rel_t - last_nonwait_t) >= 1.6:
                    motion_burst_frames += 1
                    if motion_burst_frames >= 4:
                        burst_recalled = False
        except Exception:
            pass

    try:
        for step in range(1, max_steps + 1):
            elapsed = time.perf_counter() - t_start
            if elapsed >= max_seconds:
                break

            if is_half_duplex:
                hd_wait_t0 = time.perf_counter()
                while has_active_unconsumed_speech(page, endpoint_ms=650) and (time.perf_counter() - hd_wait_t0) < 1.6:
                    page.wait_for_timeout(80)

            newly_heard = poll_causal_asr(page, asr_url, asr_model, agent.method, transcript_history, t_start)
            newly_tones = poll_causal_tones(page, agent.method, tone_history, t_start)
            total_asr_clips += len(newly_heard)
            total_tone_notes += len(newly_tones)
            if newly_heard:
                pending_audio_for_reflect.extend(newly_heard)

            state = detect_screen_state(page, game)
            if state == "final_result":
                break
            if state == "level_countdown":
                if last_state != "level_countdown":
                    try:
                        lvl_txt = page.evaluate("""() => {
                            const r = document.querySelector('.result');
                            return r ? r.innerText.replace(/\\s+/g, ' ').trim().slice(0, 180) : '';
                        }""")
                        print(f"    [{agent.method}/{game}] ROUND_END step={step} elapsed={elapsed:.1f}s -> {lvl_txt}", flush=True)
                    except Exception:
                        pass
                    try:
                        if mouse_state["held"]:
                            page.mouse.up()
                    except Exception:
                        pass
                    mouse_state["held"] = False
                    mouse_state["xy"] = None
                    agent.reset()
                    transcript_history.clear()
                    tone_history.clear()
                    pending_audio_for_reflect.clear()
                    round_frame_archive.clear()
                    last_motion_small = None
                    prev_live_small = None
                    motion_burst_frames = 0
                    burst_recalled = False
                    prev_png = None
                    nonwait_burst = 0
                    actions_since_reflect = 0
                    static_wait_streak = 0
                    last_nonwait_t = -1e9
                    try:
                        page.evaluate("() => { window.__skydiveAudioQueue = []; window.__skydiveToneQueue = []; }")
                    except Exception:
                        pass
                last_state = state
                page.wait_for_timeout(300)
                continue
            last_state = state

            cues, cups_round = extract_live_dom_cues_and_round(page, game)
            if game == "cups" and cups_round and cups_round != "—":
                if last_cups_round and cups_round != last_cups_round:
                    agent.reset()
                    round_frame_archive.clear()
                    last_motion_small = None
                    prev_live_small = None
                    motion_burst_frames = 0
                    burst_recalled = False
                    prev_png = None
                    nonwait_burst = 0
                    actions_since_reflect = 0
                    static_wait_streak = 0
                    last_nonwait_t = -1e9
                last_cups_round = cups_round

            now_rel = time.perf_counter() - t_start
            raw_live_png = safe_screenshot(page, cdp=cdp, quality=90)
            live_png = annotate_pointer_marker(raw_live_png, mouse_state["xy"], held=mouse_state["held"])
            cur_small = _fast_thumb(raw_live_png)
            live_diff = (
                float((np.abs(cur_small - prev_live_small) > 12).mean() * 100.0)
                if (cur_small is not None and prev_live_small is not None)
                else 0.0
            )
            prev_live_small = cur_small
            if not use_decoupled_stream:
                # Non-streaming ablation records only synchronous turn-start frames (no background sampling during inference)
                if live_diff >= 1.2 or not round_frame_archive:
                    round_frame_archive.append((now_rel, raw_live_png))
                    if live_diff >= 1.5 and (now_rel - last_nonwait_t) >= 1.6:
                        motion_burst_frames += 1
                        if motion_burst_frames >= 3:
                            burst_recalled = False
            elif cur_small is not None:
                if last_motion_small is None or float((np.abs(cur_small - last_motion_small) > 12).mean() * 100.0) >= 0.8:
                    round_frame_archive.append((now_rel, raw_live_png))
                last_motion_small = cur_small

            turn_peak_motion = max(recent_motion_max_diff, live_diff)
            recent_motion_max_diff = 0.0

            extra_parts = [f"Elapsed: {now_rel:.2f}s."]
            if mouse_state["held"] and mouse_state["xy"] is not None:
                if agent.use_pixel_coords:
                    hx, hy = int(mouse_state["xy"][0]), int(mouse_state["xy"][1])
                else:
                    hx = int(round(mouse_state["xy"][0] * 1000.0 / 1280.0))
                    hy = int(round(mouse_state["xy"][1] * 1000.0 / 800.0))
                extra_parts.append(
                    f"[MOUSE STATE: LEFT BUTTON CURRENTLY HELD DOWN at ({hx}, {hy}) — emit move(x,y) to smoothly follow a moving target, or mouse_up(x,y) to release]"
                )
            if cues:
                extra_parts.append(
                    f"Visible HUD/captions: {cues} "
                    "(Note: transient single-cue feedback such as 'No match / Miss / 没有匹配 / 错过时机' does NOT end the round; keep responding to all subsequent cues until the summary screen!)"
                )
            if newly_heard:
                extra_parts.append(f"LIVE AUDIO HEARD NOW (causal ASR): {' | '.join(newly_heard)}")
            if newly_tones:
                extra_parts.append(f"LIVE MUSICAL NOTES HEARD NOW (causal pitch ear): {', '.join(newly_tones)}")
            if turn_peak_motion >= 0.35 or newly_heard or newly_tones:
                static_wait_streak = 0
            if static_wait_streak >= 5:
                extra_parts.append(
                    "[STATIC SCREEN NOTICE: The screen and audio have been completely stationary with no ongoing demo or incoming cue — execute your next mouse/keyboard action now rather than waiting.]"
                )
            if tone_history:
                # Segment causal tone history into acoustic phrases separated by >= 0.62s silence,
                # keeping anchor phrases (P1 + any phrase immediately after spoken audio) right above the latest phrases
                # so exact adjacent-interval vector comparison is effortless without intermediate clutter!
                phrases: List[List[Tuple[float, int]]] = []
                for t_n, m_n in tone_history:
                    if phrases and (t_n - phrases[-1][-1][0]) < 0.62:
                        phrases[-1].append((t_n, m_n))
                    else:
                        phrases.append([(t_n, m_n)])
                anchor_idxs = [0]
                for t_sp, _ in transcript_history:
                    for idx_ph, ph_cand in enumerate(phrases):
                        if ph_cand[0][0] >= t_sp - 0.2:
                            if idx_ph not in anchor_idxs:
                                anchor_idxs.append(idx_ph)
                            break
                tail_idxs = list(range(max(0, len(phrases) - 2), len(phrases)))
                show_idxs = sorted(set(anchor_idxs + tail_idxs))
                p_lines: List[str] = []
                for idx_ph in show_idxs:
                    ph = phrases[idx_ph]
                    p_num = idx_ph + 1
                    adj_deltas = [ph[k][1] - ph[k - 1][1] for k in range(1, len(ph))]
                    if len(ph) <= 9:
                        notes_s = " ".join(f"{_NOTE_NAMES[m % 12]}{(m // 12) - 1}" for _, m in ph)
                        d_s = ",".join(f"{d:+d}" for d in adj_deltas) if adj_deltas else "none"
                        p_lines.append(f"  P{p_num} ({len(ph)} notes) intervals=[{d_s}] | notes: {notes_s}")
                    else:
                        tail_ph = ph[-16:]
                        tail_notes = " ".join(f"{_NOTE_NAMES[m % 12]}{(m // 12) - 1}" for _, m in tail_ph)
                        last4 = ",".join(f"{d:+d}" for d in adj_deltas[-4:]) if len(adj_deltas) >= 4 else ""
                        last6 = ",".join(f"{d:+d}" for d in adj_deltas[-6:]) if len(adj_deltas) >= 6 else ""
                        p_lines.append(
                            f"  P{p_num} (continuous {len(ph)} notes) latest_4_intervals=[{last4}] latest_6_intervals=[{last6}] | recent notes: {tail_notes}"
                        )
                extra_parts.append(
                    "Causal acoustic melody stream (ONLY trigger when EVERY single integer in the current phrase's intervals=[...] "
                    "is IDENTICAL to the active demo's intervals=[...]; if ANY single interval differs or fewer notes have played, wait!):\n"
                    + "\n".join(p_lines)
                )
            extra = "\n".join(extra_parts)

            # Design 2 + Design 3: When a sustained rapid visual animation/shuffle burst (>= 10 motion frames) settles
            # into a stationary decision stage (stationary across 165ms, excluding HUD timer bars), invoke on-demand
            # System 2 deliberation over the recalled motion archive BEFORE System 1 acts!
            recall_info = None
            is_settled_after_burst = False
            if (
                (not disable_recall)
                and agent._use_post_reflect()
                and agent._use_memory()
                and (not mouse_state["held"])
                and (not burst_recalled)
                and motion_burst_frames >= 6
                and nonwait_burst == 0
                and (now_rel - last_nonwait_t) >= 2.2
                and len(round_frame_archive) >= 6
            ):
                # Quick 165ms instantaneous-velocity check (>120ms inter-step gaps) to verify motion truly stopped
                if live_diff < 0.8:
                    is_settled_after_burst = True
                else:
                    try:
                        page.wait_for_timeout(165)
                        chk_raw = safe_screenshot(page, cdp=cdp, quality=85)
                        chk_th = _fast_thumb(chk_raw)
                        if chk_th is not None and cur_small is not None:
                            inst_dp = float((np.abs(chk_th - cur_small) > 12).mean() * 100.0)
                            if inst_dp < 0.75:
                                is_settled_after_burst = True
                                raw_live_png = chk_raw
                                live_png = annotate_pointer_marker(raw_live_png, mouse_state["xy"], held=mouse_state["held"])
                                prev_live_small = chk_th
                            else:
                                round_frame_archive.append((time.perf_counter() - t_start, chk_raw))
                                motion_burst_frames += 1
                    except Exception:
                        pass

            if is_settled_after_burst:
                burst_recalled = True
                motion_burst_frames = 0
                cues, _ = extract_live_dom_cues_and_round(page, game)
                if cues:
                    extra = re.sub(r"Visible HUD/captions:.*", f"Visible HUD/captions: {cues}", extra)
                try:
                    rec_fut = llm_pool.submit(
                        agent.recall_motion_archive,
                        goal,
                        list(round_frame_archive),
                        live_png,
                        extra,
                    )
                    while not rec_fut.done():
                        page.wait_for_timeout(85)
                        sample_background_motion()
                    recall_info, rec_tel = rec_fut.result()
                    if rec_tel:
                        prompt_toks += rec_tel.prompt_tokens
                        cached_toks += rec_tel.cached_tokens
                        completion_toks += rec_tel.completion_tokens
                        reasoning_toks += rec_tel.reasoning_tokens
                except Exception:
                    pass

            # Attach up to 2 recent intermediate motion frames ONLY during rapid un-held visual motion (e.g. cup swaps / falling notes),
            # keeping continuous drag/hold (mask) and GUI boards at 1 image/turn for sub-250ms latency!
            turn_motion_frames: Optional[List[Tuple[str, Any]]] = None
            if (
                use_decoupled_stream
                and (not mouse_state["held"])
                and (not is_settled_after_burst)
                and turn_peak_motion >= 6.0
                and len(round_frame_archive) >= 3
            ):
                recent_arch = [(ts_f, img_f) for ts_f, img_f in round_frame_archive[-6:-1] if (now_rel - ts_f) <= 1.1 and (now_rel - ts_f) >= 0.05]
                if recent_arch:
                    picked_mf = [recent_arch[0], recent_arch[-1]] if len(recent_arch) >= 2 else recent_arch
                    turn_motion_frames = [(f"t={ts_f:.2f}s", img_f) for ts_f, img_f in picked_mf]

            turn_onset_png = None

            early_queue: List[List[Dict[str, Any]]] = []
            early_executed = False

            def _on_early_actions(chunk_line: str) -> None:
                if not use_decoupled_stream or early_queue:
                    return
                try:
                    from methods import parse_line_actions as _pla
                    e_acts, _, _ = _pla(
                        chunk_line,
                        1280,
                        800,
                        coord_space="pixel" if agent.use_pixel_coords else "norm1000",
                    )
                    if e_acts and any(ea.get("type") != "wait" for ea in e_acts):
                        early_queue.append(e_acts)
                except Exception:
                    pass

            act_t0 = time.perf_counter()
            last_bg_sample_t = act_t0
            act_fut = llm_pool.submit(
                agent.act,
                goal=goal,
                screenshot=live_png,
                extra_context=extra,
                on_action_line=_on_early_actions if use_decoupled_stream else None,
                motion_frames=turn_motion_frames,
                onset_screenshot=turn_onset_png,
            )
            while not act_fut.done():
                if early_queue and not early_executed:
                    early_executed = True
                    e_acts = early_queue[0]
                    e_chained = len(e_acts) > 1
                    for ea in e_acts:
                        execute_playwright_action(
                            page,
                            ea,
                            mouse_state=mouse_state,
                            is_chained=e_chained,
                            already_waited_ms=(time.perf_counter() - act_t0) * 1000.0,
                            on_wait_slice=sample_background_motion,
                        )
                now_poll = time.perf_counter()
                if (now_poll - last_bg_sample_t) >= 0.095:
                    last_bg_sample_t = now_poll
                    sample_background_motion()
                else:
                    page.wait_for_timeout(12)
            res = act_fut.result()

            if not early_executed:
                is_chained = len(res.actions) > 1
                for a in res.actions:
                    execute_playwright_action(
                        page,
                        a,
                        mouse_state=mouse_state,
                        is_chained=is_chained,
                        already_waited_ms=res.act_telemetry.total_ms,
                        on_wait_slice=sample_background_motion,
                    )

            had_nonwait = any(a.get("type") != "wait" for a in res.actions)
            if had_nonwait:
                nonwait_burst += 1
                actions_since_reflect += 1
                static_wait_streak = 0
                last_nonwait_t = time.perf_counter() - t_start
            else:
                nonwait_burst = 0
                if turn_peak_motion < 0.35 and (not newly_heard) and (not newly_tones):
                    static_wait_streak += 1
                else:
                    static_wait_streak = 0

            ttfas.append(res.act_telemetry.ttfa_ms)
            step_ms.append(res.act_telemetry.total_ms)
            prompt_toks += res.act_telemetry.prompt_tokens
            cached_toks += res.act_telemetry.cached_tokens
            completion_toks += res.act_telemetry.completion_tokens
            reasoning_toks += res.act_telemetry.reasoning_tokens

            # Harvest any finished asynchronous background System 2 reflection non-blockingly
            reflect_info = None
            if active_ref_fut is not None and active_ref_fut.done():
                try:
                    reflect_info, ref_tel = active_ref_fut.result()
                    if ref_tel:
                        prompt_toks += ref_tel.prompt_tokens
                        cached_toks += ref_tel.cached_tokens
                        completion_toks += ref_tel.completion_tokens
                        reasoning_toks += ref_tel.reasoning_tokens
                except Exception:
                    pass
                active_ref_fut = None

            # On-demand System 2 reflection (Design 2):
            # Decoupled streaming methods (Design 1) run declarative memory reflection asynchronously in background (0ms pause);
            # non-streaming w/o-Design-1 ablation blocks synchronously.
            can_pause_for_reflect = (
                (not mouse_state["held"])
                and (max(turn_peak_motion, recent_motion_max_diff) < 3.5)
                and (game != "stop")
            )
            should_reflect = (
                agent._use_post_reflect()
                and (use_decoupled_stream or can_pause_for_reflect)
                and (active_ref_fut is None)
                and (
                    bool(pending_audio_for_reflect)
                    or (had_nonwait and agent._noop_streak >= 2)
                    or (actions_since_reflect >= 3)
                    or (static_wait_streak == 5)
                )
            )
            if should_reflect:
                try:
                    after_raw = safe_screenshot(page, cdp=cdp, quality=80)
                    after_annot = annotate_pointer_marker(after_raw, mouse_state["xy"], held=mouse_state["held"])
                    ref_extra = extra
                    if pending_audio_for_reflect:
                        ref_extra = ref_extra + "\nSPOKEN AUDIO TO CONSOLIDATE INTO MEMORY: " + " | ".join(pending_audio_for_reflect)
                        pending_audio_for_reflect.clear()
                    nonwait_burst = 0
                    actions_since_reflect = 0
                    if use_decoupled_stream:
                        active_ref_fut = reflect_pool.submit(
                            agent.post_action_reflect,
                            goal,
                            res.actions,
                            after_annot,
                            prev_png if prev_png is not None else live_png,
                            True,
                            ref_extra,
                        )
                    else:
                        ref_fut = llm_pool.submit(
                            agent.post_action_reflect,
                            goal,
                            res.actions,
                            after_annot,
                            prev_png if prev_png is not None else live_png,
                            True,
                            ref_extra,
                        )
                        while not ref_fut.done():
                            page.wait_for_timeout(85)
                            sample_background_motion()
                        reflect_info, ref_tel = ref_fut.result()
                        if ref_tel:
                            prompt_toks += ref_tel.prompt_tokens
                            cached_toks += ref_tel.cached_tokens
                            completion_toks += ref_tel.completion_tokens
                            reasoning_toks += ref_tel.reasoning_tokens
                except Exception:
                    pending_audio_for_reflect.clear()

            prev_png = live_png
            if step == 1 or step % 20 == 0 or newly_heard or recall_info:
                print(
                    f"    [{agent.method}/{game}] step={step} t={now_rel:.1f}s ttfa={res.act_telemetry.ttfa_ms:.0f}ms "
                    f"acts={res.actions} heard={newly_heard} cues={cues[:110]}",
                    flush=True,
                )
            step_logs.append({
                "step": step,
                "elapsed_s": round(now_rel, 2),
                "actions": res.actions,
                "state_note": agent.last_state_note,
                "archive_frames_n": len(round_frame_archive),
                "newly_heard": newly_heard,
                "newly_tones": newly_tones,
                "ttfa_ms": round(res.act_telemetry.ttfa_ms, 1),
                "act_ms": round(res.act_telemetry.total_ms, 1),
                "kv_hit": round(res.act_telemetry.kv_hit_rate, 4),
                "recall": recall_info,
                "reflect": reflect_info,
            })

            if res.fail:
                break
            page.wait_for_timeout(5)
    finally:
        try:
            if mouse_state["held"]:
                page.mouse.up()
        except Exception:
            pass
        llm_pool.shutdown(wait=False)
        reflect_pool.shutdown(wait=False)

    official_report = capture_official_report(page, game)
    result_text = ""
    try:
        r_loc = page.locator("#resultsCard").first if game == "cups" else page.locator(".result").first
        if r_loc.is_visible(timeout=500):
            result_text = r_loc.inner_text().strip()[:500]
    except Exception:
        pass

    final_score = extract_official_score(official_report, result_text)
    if final_score is None and len(step_logs) > 0:
        # Agent ran cleanly for the full budget without completing >=1 valid round -> official score is 0
        final_score = 0
        if official_report is None:
            official_report = {"passed": 0, "valid": 0, "complete": False, "average": 0, "timeout_zero_valid_rounds": True}
    kv_hit_final = round(cached_toks / prompt_toks, 4) if prompt_toks > 0 else 0.0
    if kv_hit_final == 0.0 and vllm_kv_start is not None:
        vllm_kv_end = _read_vllm_prefix_cache_counters()
        if vllm_kv_end is not None:
            dh = max(0.0, vllm_kv_end[0] - vllm_kv_start[0])
            dq = max(0.0, vllm_kv_end[1] - vllm_kv_start[1])
            if dq > 0:
                kv_hit_final = round(min(1.0, dh / dq), 4)
    return {
        "game": game,
        "category": GAME_CATEGORY.get(game, "unknown"),
        "method": agent.method,
        "lang": lang,
        "mode": "ladder",
        "score": final_score,
        "passed": (official_report or {}).get("passed"),
        "valid_rounds": (official_report or {}).get("valid") or (len((official_report or {}).get("rounds") or []) or None),
        "complete": (official_report or {}).get("complete"),
        "wall_s": round(time.perf_counter() - t_start, 2),
        "steps": len(step_logs),
        "asr_clips_heard": total_asr_clips,
        "tone_notes_heard": total_tone_notes,
        "avg_ttfa_ms": round(sum(ttfas) / len(ttfas), 1) if ttfas else 0.0,
        "avg_step_ms": round(sum(step_ms) / len(step_ms), 1) if step_ms else 0.0,
        "prompt_tokens": prompt_toks,
        "completion_tokens": completion_toks,
        "reasoning_tokens": reasoning_toks,
        "total_tokens": prompt_toks + completion_toks,
        "kv_hit_rate": kv_hit_final,
        "official_report": official_report,
        "result_text": result_text,
        "trajectory": step_logs,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Run official-protocol SkyDive-Arena benchmark (5 categories x 13 games)")
    ap.add_argument("--method", required=True, choices=ALL_METHODS)
    ap.add_argument("--arena-dir", type=Path, default=Path(__file__).resolve().parent.parent, help="Path to Skydive-Arena directory containing index.html")
    ap.add_argument("--out-dir", type=Path, default=Path("runs/skydive-arena"), help="Output directory for evaluation logs")
    ap.add_argument("--games", nargs="+", default=list(ALL_13_GAMES))
    ap.add_argument("--lang", default="en", choices=("en", "zh"))
    ap.add_argument("--asr-url", default=DEFAULT_ASR_URL)
    ap.add_argument("--asr-model", default="Qwen3-ASR-1.7B")
    ap.add_argument("--max-steps", type=int, default=6000)
    ap.add_argument("--max-seconds", type=float, default=2400.0)
    ap.add_argument("--force", action="store_true", help="Re-run even if game JSON already has an official_report")
    ap.add_argument("--backbone-url", type=str, default="", help="Optional custom OpenAI-compatible base URL")
    ap.add_argument("--backbone-model", type=str, default="", help="Optional custom model name")
    ap.add_argument("--backbone-key", type=str, default="EMPTY", help="Optional API key for custom backbone")
    ap.add_argument("--disable-recall", action="store_true", help="Ablation: disable on-demand raw keyframe recall while keeping rolling memory")
    ap.add_argument("--max-turns", type=int, default=32, help="Rolling context window size W")
    args = ap.parse_args()

    index_html = args.arena_dir / "index.html"
    if not index_html.exists():
        raise FileNotFoundError(f"index.html not found at {index_html}")

    out_dir = args.out_dir / args.method
    out_dir.mkdir(parents=True, exist_ok=True)
    # Native 1280x800 grounding + compact rolling context (32 turns, evict 10; well below 128-image limit & >92% KV hit!)
    agent_kwargs = dict(
        method=args.method,
        screen_w=1280,
        screen_h=800,
        max_turns=args.max_turns,
        evict_block=min(10, max(1, args.max_turns // 3)),
        img_max_edge=1280,
        img_quality=85,
    )
    if args.backbone_url and args.backbone_model:
        agent_kwargs["deepseek_base_url"] = args.backbone_url
        agent_kwargs["deepseek_api_key"] = args.backbone_key
        agent_kwargs["deepseek_model"] = args.backbone_model
    agent = DesktopMethodAgent(**agent_kwargs)

    httpd, base_http_url = start_local_arena_server(args.arena_dir)
    from playwright.sync_api import sync_playwright
    all_results: List[Dict[str, Any]] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=[
                    "--autoplay-policy=no-user-gesture-required",
                    "--disable-dev-shm-usage",
                    "--use-gl=egl",
                    "--enable-webgl",
                    "--enable-webgl2",
                    "--ignore-gpu-blocklist",
                ],
            )
            context = browser.new_context(
                viewport={"width": 1280, "height": 800},
                permissions=["clipboard-read", "clipboard-write"],
            )
            inject_arena_hooks(context)
            page = context.new_page()

            for game in args.games:
                out_file = out_dir / f"{game}.json"
                if not args.force and out_file.exists():
                    try:
                        prev = json.loads(out_file.read_text(encoding="utf-8"))
                        if prev.get("score") is None and prev.get("steps", 0) > 0 and not prev.get("error"):
                            prev["score"] = 0
                            prev["passed"] = 0
                            prev["valid_rounds"] = 0
                            prev["complete"] = False
                            if prev.get("official_report") is None:
                                prev["official_report"] = {"passed": 0, "valid": 0, "complete": False, "average": 0, "timeout_zero_valid_rounds": True}
                            out_file.write_text(json.dumps(prev, ensure_ascii=False, indent=2), encoding="utf-8")
                        if prev.get("score") is not None and not prev.get("error"):
                            print(f"[SkyDive-Arena] SKIP {args.method}/{game} score={prev.get('score')} passed={prev.get('passed')}/{prev.get('valid_rounds')}")
                            all_results.append(prev)
                            continue
                    except Exception:
                        pass

                print(f"[SkyDive-Arena] method={args.method} game={game} ({GAME_CATEGORY.get(game)}) lang={args.lang} mode=ladder ...")
                try:
                    rec = run_one_game(
                        page, index_html, game, agent,
                        asr_url=args.asr_url,
                        asr_model=args.asr_model,
                        lang=args.lang,
                        max_steps=args.max_steps,
                        max_seconds=args.max_seconds,
                        base_http_url=base_http_url,
                        disable_recall=args.disable_recall,
                    )
                except Exception as e:
                    print(f"  -> {game}: ERROR {e}")
                    rec = {
                        "game": game, "category": GAME_CATEGORY.get(game, "unknown"),
                        "method": agent.method, "lang": args.lang, "mode": "ladder",
                        "score": None, "passed": None, "valid_rounds": None, "complete": False,
                        "wall_s": 0.0, "steps": 0, "asr_clips_heard": 0, "tone_notes_heard": 0,
                        "avg_ttfa_ms": 0.0, "avg_step_ms": 0.0, "kv_hit_rate": 0.0,
                        "official_report": None, "result_text": "", "error": str(e), "trajectory": [],
                    }
                    try:
                        page.close()
                    except Exception:
                        pass
                    page = context.new_page()

                out_file.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
                print(
                    f"  -> {game}: score={rec.get('score')} passed={rec.get('passed')}/{rec.get('valid_rounds')} "
                    f"steps={rec['steps']} asr={rec.get('asr_clips_heard',0)} tones={rec.get('tone_notes_heard',0)} "
                    f"wall={rec['wall_s']}s ttfa={rec['avg_ttfa_ms']}ms kv={rec['kv_hit_rate']}"
                )
                all_results.append(rec)
            browser.close()
    finally:
        try:
            httpd.shutdown()
            httpd.server_close()
        except Exception:
            pass

    # Load all existing game JSONs among the 13 selected games so partial --games re-runs produce a full 13-game summary!
    merged_by_game: Dict[str, Dict[str, Any]] = {}
    for g in ALL_13_GAMES:
        gf = out_dir / f"{g}.json"
        if gf.exists():
            try:
                merged_by_game[g] = json.loads(gf.read_text(encoding="utf-8"))
            except Exception:
                pass
    for r in all_results:
        if r["game"] in ALL_13_GAMES:
            merged_by_game[r["game"]] = r
    ordered_results = [merged_by_game[g] for g in ALL_13_GAMES if g in merged_by_game]

    valid_scores = [r["score"] for r in ordered_results if r.get("score") is not None]
    all13_scores = [int(r["score"]) if r.get("score") is not None else 0 for r in ordered_results]
    by_cat: Dict[str, List[int]] = {}
    for r in ordered_results:
        by_cat.setdefault(r.get("category", "unknown"), []).append(int(r["score"]) if r.get("score") is not None else 0)

    summary = {
        "method": args.method,
        "mode": "ladder",
        "games": len(ordered_results),
        "scored_games": len(valid_scores),
        "avg_score_all13": round(sum(all13_scores) / max(1, len(all13_scores)), 1),
        "avg_score_all14": round(sum(all13_scores) / max(1, len(all13_scores)), 1),
        "avg_score_completed_only": round(sum(valid_scores) / len(valid_scores), 1) if valid_scores else None,
        "category_avg_all13": {k: round(sum(v) / len(v), 1) for k, v in sorted(by_cat.items())},
        "category_avg_all14": {k: round(sum(v) / len(v), 1) for k, v in sorted(by_cat.items())},
        "avg_ttfa_ms": round(sum(r.get("avg_ttfa_ms", 0.0) for r in ordered_results) / max(1, len(ordered_results)), 1),
        "avg_step_ms": round(sum(r.get("avg_step_ms", 0.0) for r in ordered_results) / max(1, len(ordered_results)), 1),
        "results": [{k: v for k, v in r.items() if k != "trajectory"} for r in ordered_results],
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[SkyDive-Arena] Done! avg_all13={summary['avg_score_all13']} (scored={summary['scored_games']}/13) cat={summary['category_avg_all13']} -> {out_dir / 'summary.json'}")


if __name__ == "__main__":
    main()
