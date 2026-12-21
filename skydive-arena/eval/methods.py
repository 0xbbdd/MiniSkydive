"""Unified agent & baseline implementations for all 8 paper comparison lines.

Supported method names:
  1. miniskydive_ours   : Fast no-think streaming action + post-action low-think visual reflect + Block Hysteresis KV memory
  2. miniskydive_fast   : Ablation - Fast-Only (always no-think, no post-action reflect)
  3. miniskydive_slow   : Ablation - Slow-Only (always high-think before action, blocking)
  4. turn_based_cua     : Traditional half-duplex turn-based CUA (single-frame, high-think, no history/streaming)
  5. open_skydive       : Valen-Team/open-skydive v0.6.0 faithful baseline (0..1000 JSON, single-frame + click-review pass)
  6. freefall           : FreeFall baseline (utterance-end blocking trigger, stateless fast no-think, no visual reflection)
  7. minicpm_o          : MiniCPM-o 4.5 (local OpenAI-compatible multimodal server)
  8. qwen_omni_30b      : Qwen3-Omni-30B-A3B (local OpenAI-compatible multimodal server)
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests
from PIL import Image

ALL_METHODS = (
    "miniskydive_ours",
    "miniskydive_fast",
    "miniskydive_slow",
    "miniskydive_no_stream",
    "miniskydive_no_mem",
    "miniskydive_split_ctx",
    "turn_based_cua",
    "open_skydive",
    "freefall",
    "gui_owl_15_32b",
    "opencua_72b",
    "minicpm_o",
    "qwen_omni_30b",
)

DEFAULT_DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL") or os.getenv("SKYDIVE_API_BASE_URL", "https://api.deepseek.com/v1")
DEFAULT_DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY") or os.getenv("SKYDIVE_API_TOKEN", "")
DEFAULT_DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-flash")
DEFAULT_JUDGE_MODEL = os.getenv("JUDGE_API_MODEL", "deepseek-v4-pro")

DEFAULT_QWEN_OMNI_URL = os.getenv("QWEN_OMNI_BASE_URL", "http://127.0.0.1:8101/v1")
DEFAULT_MINICPM_URL = os.getenv("MINICPM_BASE_URL", "http://127.0.0.1:8102/v1")
DEFAULT_ASR_URL = os.getenv("QWEN_ASR_BASE_URL", "http://127.0.0.1:8103/v1")
DEFAULT_GUI_OWL_URL = os.getenv("GUI_OWL_BASE_URL", "http://127.0.0.1:8201/v1")
DEFAULT_OPENCUA_URL = os.getenv("OPENCUA_BASE_URL", "http://127.0.0.1:8202/v1")


def encode_image_b64(img_bytes_or_pil: Any, max_edge: int = 1920, quality: int = 92) -> str:
    """Convert raw PNG/JPEG bytes or PIL.Image into a compact base64 JPEG data URL."""
    if isinstance(img_bytes_or_pil, (bytes, bytearray)):
        # Fast zero-reencode path for already-compact JPEG screenshots (saves ~20ms/step in real-time loops)
        if max_edge >= 1280 and len(img_bytes_or_pil) >= 4 and img_bytes_or_pil[:2] == b"\xff\xd8" and len(img_bytes_or_pil) <= 350_000:
            return "data:image/jpeg;base64," + base64.b64encode(img_bytes_or_pil).decode("ascii")
        im = Image.open(io.BytesIO(img_bytes_or_pil)).convert("RGB")
    elif isinstance(img_bytes_or_pil, Image.Image):
        im = img_bytes_or_pil.convert("RGB")
    else:
        raise TypeError(f"Unsupported image type: {type(img_bytes_or_pil)}")
    w, h = im.size
    if max(w, h) > max_edge:
        scale = max_edge / float(max(w, h))
        im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=quality)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


@dataclass
class CallTelemetry:
    ttft_ms: float = 0.0
    ttfa_ms: float = 0.0
    total_ms: float = 0.0
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    raw_content: str = ""
    raw_reasoning: str = ""

    @property
    def kv_hit_rate(self) -> float:
        return (self.cached_tokens / self.prompt_tokens) if self.prompt_tokens > 0 else 0.0


@dataclass
class StepResult:
    actions: List[Dict[str, Any]] = field(default_factory=list)
    done: bool = False
    fail: bool = False
    text_response: str = ""
    act_telemetry: CallTelemetry = field(default_factory=CallTelemetry)
    reflect_telemetry: Optional[CallTelemetry] = None
    reflect_json: Optional[Dict[str, Any]] = None
    step_wall_ms: float = 0.0


class OpenAICompatClient:
    """Streaming/non-streaming OpenAI-compatible client supporting DeepSeek thinking modes
    and session-isolated image_dedup_proxy (:8002) cache://<sha256> deduplication."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout: float = 120.0,
        session_id: Optional[str] = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self._tls = threading.local()
        self.use_image_dedup = (":8002" in self.base_url) or (os.getenv("USE_IMAGE_DEDUP_PROXY") == "1")
        self.session_id = session_id or f"skydive_{uuid.uuid4().hex[:10]}"
        self._dedup_lock = threading.Lock()
        self._uploaded_keys: set[str] = set()

    def _get_session(self) -> requests.Session:
        s = getattr(self._tls, "session", None)
        if s is None:
            s = requests.Session()
            self._tls.session = s
        return s

    def reset_dedup_session(self) -> None:
        if not self.use_image_dedup:
            return
        old_sid = self.session_id
        with self._dedup_lock:
            self._uploaded_keys.clear()
            self.session_id = f"skydive_{uuid.uuid4().hex[:10]}"
        try:
            root = self.base_url[:-3] if self.base_url.endswith("/v1") else self.base_url
            self._get_session().delete(f"{root}/_dedup_session/{old_sid}", timeout=3.0)
        except Exception:
            pass

    def _dedup_messages(self, messages: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str]]:
        """Rewrite image_url entries for image_dedup_proxy (:8002) without mutating caller's messages."""
        if not self.use_image_dedup:
            return messages, []
        new_keys: List[str] = []
        out_msgs: List[Dict[str, Any]] = []
        with self._dedup_lock:
            known = set(self._uploaded_keys)
        for m in messages:
            content = m.get("content")
            if not isinstance(content, list):
                out_msgs.append(m)
                continue
            new_parts: List[Any] = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    iu = part.get("image_url") or {}
                    u = iu.get("url") or ""
                    if isinstance(u, str) and u.startswith("data:image/"):
                        ck = hashlib.sha256(u.encode("ascii")).hexdigest()[:24]
                        if ck in known:
                            new_parts.append({"type": "image_url", "image_url": {"url": f"cache://{ck}"}})
                        else:
                            new_parts.append({"type": "image_url", "image_url": {"url": u, "cache_key": ck}})
                            known.add(ck)
                            new_keys.append(ck)
                        continue
                new_parts.append(part)
            out_msgs.append({**m, "content": new_parts})
        return out_msgs, new_keys

    def chat(
        self,
        messages: List[Dict[str, Any]],
        max_tokens: int = 512,
        temperature: float = 0.0,
        thinking_mode: Optional[str] = None,  # None | "disabled" | "low" | "high"
        stream: bool = True,
        on_line: Optional[Callable[[str], None]] = None,
        response_format: Optional[Dict[str, Any]] = None,
    ) -> CallTelemetry:
        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        if self.use_image_dedup:
            headers["X-SkyDive-Session-Id"] = self.session_id

        base_payload: Dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": stream,
        }
        if response_format is not None:
            base_payload["response_format"] = response_format
        if stream:
            base_payload["stream_options"] = {"include_usage": True}

        is_local = ("127.0.0.1" in self.base_url) or ("localhost" in self.base_url)
        if thinking_mode == "disabled":
            base_payload["thinking"] = {"type": "disabled"}
            if is_local:
                base_payload["reasoning_effort"] = "none"
                base_payload["chat_template_kwargs"] = {
                    "thinking_mode": "chat",
                    "enable_thinking": False,
                    "reasoning_effort": "none",
                }
        elif thinking_mode in ("low", "high", "max"):
            base_payload["thinking"] = {"type": "enabled", "effort": thinking_mode}
            if is_local:
                eff = 15 if thinking_mode == "low" else thinking_mode
                base_payload["chat_template_kwargs"] = {
                    "thinking_mode": "thinking",
                    "enable_thinking": True,
                    "reasoning_effort": eff,
                }

        last_err: Optional[Exception] = None
        for attempt in range(4):
            try:
                wire_msgs, new_keys = self._dedup_messages(messages)
                payload = {**base_payload, "messages": wire_msgs}
                tel = self._chat_once(url, headers, payload, stream, on_line)
                if new_keys:
                    with self._dedup_lock:
                        self._uploaded_keys.update(new_keys)
                return tel
            except requests.HTTPError as e:
                if e.response is not None and e.response.status_code == 409 and self.use_image_dedup:
                    try:
                        missing = (e.response.json() or {}).get("missing_keys") or []
                        with self._dedup_lock:
                            if missing:
                                self._uploaded_keys.difference_update(missing)
                            else:
                                self._uploaded_keys.clear()
                    except Exception:
                        with self._dedup_lock:
                            self._uploaded_keys.clear()
                    continue
                last_err = e
                if attempt < 3:
                    time.sleep(1.5 * (2 ** attempt))
            except Exception as e:
                last_err = e
                if attempt < 3:
                    time.sleep(1.5 * (2 ** attempt))
        raise last_err  # type: ignore[misc]

    def _chat_once(
        self,
        url: str,
        headers: Dict[str, str],
        payload: Dict[str, Any],
        stream: bool,
        on_line: Optional[Callable[[str], None]],
    ) -> CallTelemetry:
        t0 = time.perf_counter()
        tel = CallTelemetry()
        sess = self._get_session()

        if not stream:
            resp = sess.post(url, headers=headers, json=payload, timeout=self.timeout)
            resp.raise_for_status()
            data = resp.json()
            tel.total_ms = (time.perf_counter() - t0) * 1000.0
            tel.ttft_ms = tel.total_ms
            tel.ttfa_ms = tel.total_ms
            msg = data["choices"][0]["message"]
            tel.raw_content = msg.get("content") or ""
            tel.raw_reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
            self._fill_usage(tel, data.get("usage") or {})
            return tel

        resp = sess.post(url, headers=headers, json=payload, timeout=self.timeout, stream=True)
        resp.raise_for_status()

        # Gracefully handle local non-SSE OpenAI-compatible servers
        ctype = (resp.headers.get("content-type") or "").lower()
        if "text/event-stream" not in ctype:
            data = resp.json()
            tel.total_ms = (time.perf_counter() - t0) * 1000.0
            tel.ttft_ms = tel.total_ms
            tel.ttfa_ms = tel.total_ms
            msg = data["choices"][0]["message"]
            tel.raw_content = msg.get("content") or ""
            tel.raw_reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
            self._fill_usage(tel, data.get("usage") or {})
            if on_line is not None:
                for ln in tel.raw_content.splitlines():
                    if ln.strip():
                        on_line(ln.strip())
            return tel

        content_parts: List[str] = []
        reasoning_parts: List[str] = []
        line_buf = ""
        first_token = False
        first_action_seen = False
        early_actions_emitted = False

        def _extract_closed_actions_json(s: str) -> Optional[str]:
            pos = s.find('"actions"')
            if pos < 0:
                return None
            b0 = s.find("[", pos + 9)
            if b0 < 0:
                return None
            depth = 0
            in_str = False
            esc = False
            for idx in range(b0, len(s)):
                ch = s[idx]
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                else:
                    if ch == '"':
                        in_str = True
                    elif ch == "[":
                        depth += 1
                    elif ch == "]":
                        depth -= 1
                        if depth == 0:
                            return '{"actions":' + s[b0 : idx + 1] + "}"
            return None

        for raw_line in resp.iter_lines(decode_unicode=True):
            if not raw_line or not raw_line.startswith("data:"):
                continue
            chunk_str = raw_line[5:].strip()
            if chunk_str == "[DONE]":
                break
            try:
                chunk = json.loads(chunk_str)
            except json.JSONDecodeError:
                continue

            usage = chunk.get("usage")
            if usage:
                self._fill_usage(tel, usage)

            choices = chunk.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            rc = delta.get("reasoning_content") or delta.get("reasoning") or ""
            cc = delta.get("content") or ""

            if (rc or cc) and not first_token:
                tel.ttft_ms = (time.perf_counter() - t0) * 1000.0
                first_token = True
            if rc:
                reasoning_parts.append(rc)
            if cc:
                content_parts.append(cc)
                line_buf += cc
                if not early_actions_emitted:
                    closed_act = _extract_closed_actions_json("".join(content_parts))
                    if closed_act is not None:
                        early_actions_emitted = True
                        if not first_action_seen:
                            tel.ttfa_ms = (time.perf_counter() - t0) * 1000.0
                            first_action_seen = True
                        if on_line is not None:
                            on_line(closed_act)
                while "\n" in line_buf:
                    completed, line_buf = line_buf.split("\n", 1)
                    stripped = completed.strip()
                    if stripped and not first_action_seen:
                        tel.ttfa_ms = (time.perf_counter() - t0) * 1000.0
                        first_action_seen = True
                    if stripped and on_line is not None and not early_actions_emitted:
                        on_line(stripped)

        if line_buf.strip():
            if not first_action_seen:
                tel.ttfa_ms = (time.perf_counter() - t0) * 1000.0
            if on_line is not None and not early_actions_emitted:
                on_line(line_buf.strip())

        tel.total_ms = (time.perf_counter() - t0) * 1000.0
        if tel.ttft_ms <= 0:
            tel.ttft_ms = tel.total_ms
        if tel.ttfa_ms <= 0:
            tel.ttfa_ms = tel.total_ms
        tel.raw_content = "".join(content_parts)
        tel.raw_reasoning = "".join(reasoning_parts)
        return tel

    @staticmethod
    def _fill_usage(tel: CallTelemetry, usage: Dict[str, Any]) -> None:
        tel.prompt_tokens = int(usage.get("prompt_tokens") or 0)
        tel.completion_tokens = int(usage.get("completion_tokens") or 0)
        ptd = usage.get("prompt_tokens_details") or {}
        ctd = usage.get("completion_tokens_details") or {}
        tel.cached_tokens = int(
            usage.get("prompt_cache_hit_tokens")
            or ptd.get("cached_tokens")
            or 0
        )
        tel.reasoning_tokens = int(ctd.get("reasoning_tokens") or 0)


class BlockHysteresisMemory:
    """Pins initial frame and evicts in contiguous blocks to preserve prefix KV-cache."""

    def __init__(self, max_turns: int = 12, evict_block: int = 4, pin_initial: bool = True):
        self.max_turns = max_turns
        self.evict_block = evict_block
        self.pin_initial = pin_initial
        self.initial_msg: Optional[Dict[str, Any]] = None
        self.turns: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
        self.eviction_count: int = 0
        self._lock = threading.Lock()

    def reset(self) -> None:
        with self._lock:
            self.initial_msg = None
            self.turns.clear()
            self.eviction_count = 0

    def record_turn(self, user_msg: Dict[str, Any], assistant_msg: Dict[str, Any]) -> None:
        with self._lock:
            if self.pin_initial and self.initial_msg is None:
                self.initial_msg = user_msg
            self.turns.append((user_msg, assistant_msg))
            if len(self.turns) > self.max_turns:
                drop = min(self.evict_block, max(1, len(self.turns) - 2))
                self.turns = self.turns[drop:]
                self.eviction_count += 1

    def prune_passive_wait_turns(self) -> None:
        """Compact rolling context after a raw-archive recall consolidates an observation/animation burst."""
        with self._lock:
            self.turns = [
                (u, a)
                for (u, a) in self.turns
                if not ('"wait"' in str(a.get("content", "")) and '"click"' not in str(a.get("content", "")) and '"key"' not in str(a.get("content", "")) and '"drag"' not in str(a.get("content", "")) and '"stroke"' not in str(a.get("content", "")) and '"type"' not in str(a.get("content", "")))
            ]

    def build_messages(self, system_prompt: str, current_user_msg: Dict[str, Any]) -> List[Dict[str, Any]]:
        with self._lock:
            msgs: List[Dict[str, Any]] = [{"role": "system", "content": system_prompt}]
            if self.pin_initial and self.initial_msg is not None and (
                not self.turns or self.turns[0][0] is not self.initial_msg
            ):
                msgs.append(self.initial_msg)
                msgs.append({"role": "assistant", "content": "[Initial state pinned]"})
            for u, a in self.turns:
                msgs.append(u)
                msgs.append(a)
            msgs.append(current_user_msg)
            return msgs


SYSTEM_GUI_UNIFIED = """You are a real-time desktop computer-use agent operating a screen.
All coordinates (x, y) MUST be integers in [0, 1000] normalized from top-left (0, 0) to bottom-right (1000, 1000).
CRITICAL: Always ground ALL coordinates strictly on the LATEST screenshot (the final image in the conversation). Never click coordinates from earlier outdated frames.
Return ONLY minified JSON (no markdown fences, no commentary):
{"state":"optional concise live tracking note (<15 words)","actions":[{"name":"click","x":500,"y":320}]}
Supported action names:
- click (x, y), double_click (x, y), right_click (x, y), move (x, y)
- mouse_down (x, y) [holds left button down continuously across turns until mouse_up], mouse_up (x, y)
- drag (x1, y1, x2, y2), stroke (points: [[x,y],...])
- type (text), key (key), hotkey (keys: ["ctrl","l"])
- scroll (dy), wait (seconds), done (text), fail (text)
When tracking moving objects, swaps, melodies, or spoken instructions across wait/observation steps, always update "state" concisely so you carry the exact current tracked position/facts forward. A red crosshair on the screenshot marks your last pointer position (with a green ring while mouse_down is held). You may chain 1-4 immediate or timed consecutive actions when needed.
"""

SYSTEM_GUI_UNIFIED_PIXEL = """You are a real-time desktop computer-use agent operating a {screen_w}x{screen_h} screen.
All coordinates (x, y) MUST be exact integer PIXEL coordinates matching the {screen_w}x{screen_h} screenshot resolution: top-left is (0, 0) and bottom-right is ({screen_w}, {screen_h}).
CRITICAL: Always ground ALL pixel coordinates strictly on the LATEST {screen_w}x{screen_h} screenshot (the final image in the conversation). Never click coordinates from earlier outdated frames.
Return ONLY minified JSON (no markdown fences, no commentary):
{{"state":"concise live tracking note (<15 words)","actions":[{{"name":"click","x":640,"y":400}}]}}
Supported action names:
- click (x, y), double_click (x, y), right_click (x, y), move (x, y)
- mouse_down (x, y) [holds left button down continuously across turns until mouse_up], mouse_up (x, y)
- drag (x1, y1, x2, y2), stroke (points: [[x,y],...])
- type (text), key (key), hotkey (keys: ["ctrl","l"])
- scroll (dy), wait (seconds), done (text), fail (text)
When tracking moving objects, swaps, melodies, or spoken instructions across wait/observation steps, keep "state" ultra-concise (<18 words) to carry the exact current tracked positions/facts forward. A red crosshair on the screenshot marks your last pointer position (with a green ring while mouse_down is held). You may chain 1-4 immediate or timed consecutive actions when needed.
"""

SYSTEM_REFLECTOR = """You are the post-action visual verifier and planner for a desktop computer-use agent.
You receive: (1) the initial task screenshot, (2) the screenshot right BEFORE the last action (if available), (3) the UPDATED screenshot right AFTER the last action, plus the executed action log and pixel-change percentage.
Inspect the UPDATED screenshot carefully and return STRICT minified JSON ONLY (never return an "actions" key):
{"completed": true/false, "need_continue": true/false, "error_detected": true/false, "next_plan": "concise next step with exact [0..1000] coordinates or keyboard shortcut, or empty if completed"}
Rules:
- Set "completed": true ONLY if the Goal's required final state is VISIBLY confirmed on the UPDATED screenshot.
- If pixel change is near 0% or the previous click missed / hit the wrong element, set "error_detected": true and specify a DIFFERENT corrected [0..1000] coordinate or keyboard shortcut in "next_plan".
- Never tell the agent to repeat the exact same failed click.
"""

SYSTEM_ASYNC_MEMORY_REFLECTOR = """You are the asynchronous background working-memory and self-correction module (System 2) for a real-time interactive agent.
Because the live environment continues changing while you reflect in the background, NEVER output transient timing commands (such as "wait", "do not click yet", or outdated phase instructions) — the fast actor (System 1) ALWAYS decides immediate timing and coordinates from the CURRENT live screen and latest audio.
CRITICAL RULES:
1. COORDINATE SPACE: EVERY coordinate you mention in memory_note MUST strictly be an integer in [0, 1000] normalized space (top-left=0,0, bottom-right=1000,1000). NEVER write raw pixel coordinates (never write numbers >1000 like 1160 or 1280).
2. AUDIO-VISUAL BINDING: Whenever LIVE AUDIO arrives, record BOTH the exact spoken instruction/constraint AND a brief description of the key visual object/state on screen at that moment so it can be accurately recalled later.
3. Return STRICT minified JSON ONLY:
{"completed": false, "need_continue": true, "error_detected": true/false, "memory_note": "concise persistent facts, audio-anchored visual descriptions, constraints, or [0..1000] coordinate corrections (<= 70 words; NO transient wait commands; NO raw pixel coords >1000)"}
"""

SYSTEM_OPEN_SKYDIVE = """Locate the next UI target on the screen. Return minified JSON ONLY with integer coordinates 0..1000 from top-left. No narration.
Format: {"actions":[{"name":"click","x":500,"y":320}]}
Supported action names: click, double_click, right_click, move, mouse_down, mouse_up, drag (x1,y1,x2,y2), stroke (points: [[x,y],...]), type (text), key (key), hotkey (keys), scroll (dy), wait (seconds), done (text), fail (text).
"""

SYSTEM_OPEN_SKYDIVE_PIXEL = """Locate the next UI target on the {screen_w}x{screen_h} screen. Return minified JSON ONLY with exact integer PIXEL coordinates (0..{screen_w}, 0..{screen_h}) from top-left (0, 0). No narration.
Format: {{"actions":[{{"name":"click","x":640,"y":400}}]}}
Supported action names: click, double_click, right_click, move, mouse_down, mouse_up, drag (x1,y1,x2,y2), stroke (points: [[x,y],...]), type (text), key (key), hotkey (keys), scroll (dy), wait (seconds), done (text), fail (text).
"""

SYSTEM_GUI_OWL_NATIVE = """# Tools

You may call one or more functions to assist with the user query.

You are provided with function signatures within <tools></tools> XML tags:
<tools>
{"type": "function", "function": {"name": "computer_use", "description": "Use a mouse and keyboard to interact with a computer screen. All coordinates are integers in [0, 1000] normalized from top-left (0, 0) to bottom-right (1000, 1000). Always ground coordinates on the LATEST screenshot.", "parameters": {"properties": {"action": {"description": "The action to perform: left_click, double_click, right_click, mouse_move, left_click_drag, type, key, scroll, wait, terminate.", "enum": ["key", "type", "mouse_move", "left_click", "left_click_drag", "right_click", "double_click", "scroll", "wait", "terminate"], "type": "string"}, "keys": {"description": "Key list for action=key (e.g. [\"space\"]).", "type": "array"}, "text": {"description": "Text for action=type.", "type": "string"}, "coordinate": {"description": "[x, y] in [0, 1000].", "type": "array"}, "coordinate2": {"description": "[x2, y2] end point for drag in [0, 1000].", "type": "array"}, "pixels": {"description": "Scroll amount.", "type": "number"}, "time": {"description": "Seconds to wait.", "type": "number"}, "status": {"description": "Status for terminate.", "type": "string", "enum": ["success", "failure"]}}, "required": ["action"], "type": "object"}}}
</tools>

For each function call, return a json object with function name and arguments within <tool_call></tool_call> XML tags:
<tool_call>
{"name": "computer_use", "arguments": <args-json-object>}
</tool_call>

Response format for every step:
1) Action: a short imperative describing what to do.
2) A single <tool_call>...</tool_call> block containing only the JSON."""

REFLECT_PROMPT_TEMPLATE = """Goal: {goal}
Action history so far (0..1000 coords):
{history}
Just executed actions: {executed}
Screen pixel change after last action: {diff_note}
Inspect the UPDATED screenshot (the last image) and output STRICT JSON with keys: completed, need_continue, error_detected, next_plan.
"""


def compute_image_diff_pct(before_img: Any, after_img: Any) -> float:
    """Fast normalized pixel difference (%) between two screenshots to detect no-op/missed clicks."""
    try:
        import numpy as np
        def to_small_arr(x: Any):
            if isinstance(x, (bytes, bytearray)):
                im = Image.open(io.BytesIO(x)).convert("RGB")
            elif isinstance(x, Image.Image):
                im = x.convert("RGB")
            else:
                return None
            return np.asarray(im.resize((240, 135)), dtype=np.int16)
        a = to_small_arr(before_img)
        b = to_small_arr(after_img)
        if a is None or b is None:
            return -1.0
        changed = (np.abs(a - b).max(axis=2) > 12).mean() * 100.0
        return float(changed)
    except Exception:
        return -1.0


def extract_state_note(text: str) -> str:
    """Extract optional 'state' tracking note from JSON or '# state:' line."""
    raw = (text or "").strip()
    if not raw:
        return ""
    if "{" in raw:
        try:
            first_obj = raw.find("{")
            last_obj = raw.rfind("}")
            if first_obj != -1 and last_obj > first_obj:
                obj = json.loads(raw[first_obj : last_obj + 1])
                if isinstance(obj, dict) and obj.get("state"):
                    return str(obj["state"]).strip()[:180]
        except Exception:
            m = re.search(r'"state"\s*:\s*"([^"]{1,180})"', raw)
            if m:
                return m.group(1).strip()
    for ln in raw.splitlines():
        s = ln.strip()
        if s.lower().startswith("# state:"):
            return s[8:].strip()[:180]
    return ""


def parse_line_actions(
    text: str,
    screen_w: int = 1920,
    screen_h: int = 1080,
    coord_space: str = "norm1000",
) -> Tuple[List[Dict[str, Any]], bool, bool]:
    """Parse Mini-Skydive line-by-line action protocol OR JSON fallback."""
    actions: List[Dict[str, Any]] = []
    done = False
    fail = False
    raw = text.strip()
    force_pixel = (coord_space == "pixel")

    def _clamp_x(v: float) -> int:
        if force_pixel:
            return max(0, min(screen_w - 1, int(round(v))))
        return max(0, min(screen_w - 1, int(v * screen_w / 1000.0)))

    def _clamp_y(v: float) -> int:
        if force_pixel:
            return max(0, min(screen_h - 1, int(round(v))))
        return max(0, min(screen_h - 1, int(v * screen_h / 1000.0)))

    if "<tool_call>" in raw:
        tc_blocks = re.findall(r"<tool_call>(.*?)</tool_call>", raw, flags=re.DOTALL)
        if tc_blocks:
            tc_acts: List[Any] = []
            for blk in tc_blocks:
                try:
                    tc_obj = json.loads(blk.strip())
                    if isinstance(tc_obj, dict) and isinstance(tc_obj.get("arguments"), dict):
                        tc_acts.append(tc_obj["arguments"])
                    elif isinstance(tc_obj, dict):
                        tc_acts.append(tc_obj)
                except Exception:
                    pass
            if tc_acts:
                raw = json.dumps({"actions": tc_acts})

    if "{" in raw or "[" in raw:
        try:
            # Handle top-level JSON array [...] as well as JSON object {...}
            first_obj = raw.find("{")
            first_arr = raw.find("[")
            if first_arr != -1 and (first_obj == -1 or first_arr < first_obj):
                blob = raw[first_arr : raw.rfind("]") + 1]
            else:
                blob = raw[first_obj : raw.rfind("}") + 1]
            blob = re.sub(r'([,{]\s*)([A-Za-z_]\w*)\s*=\s*(-?\d+(?:\.\d+)?)', r'\1"\2":\3', blob)
            blob = re.sub(r'([,{]\s*)([A-Za-z_]\w*)\s*=\s*("[^"]*")', r'\1"\2":\3', blob)
            blob = re.sub(r'([,{]\s*)([A-Za-z_]\w*)\s*:\s*(-?\d+(?:\.\d+)?)', r'\1"\2":\3', blob)
            blob = re.sub(r'("x"\s*:\s*-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\b', r'\1,"y":\2', blob)
            obj = json.loads(blob)
            act_list: List[Any] = []
            if isinstance(obj, dict):
                if isinstance(obj.get("actions"), list):
                    act_list = obj["actions"]
                elif isinstance(obj.get("action"), list):
                    act_list = obj["action"]
                elif isinstance(obj.get("action"), dict):
                    act_list = [obj["action"]]
                elif "name" in obj or "type" in obj:
                    act_list = [obj]
            elif isinstance(obj, list):
                act_list = obj

            alias_map = {
                "left_click": "click",
                "single_click": "click",
                "tap": "click",
                "dblclick": "double_click",
                "doubleclick": "double_click",
                "rightclick": "right_click",
                "context_click": "right_click",
                "mousemove": "move",
                "move_to": "move",
                "hover": "move",
                "mousedown": "mouse_down",
                "mouseup": "mouse_up",
                "drag_and_drop": "drag",
                "left_click_drag": "drag",
                "type_text": "type",
                "typewrite": "type",
                "write": "type",
                "input": "type",
                "press": "key",
                "press_key": "key",
                "key_press": "key",
                "shortcut": "hotkey",
                "key_combination": "hotkey",
                "sleep": "wait",
                "finish": "done",
                "complete": "done",
                "terminate": "done",
            }
            known_actions = set(alias_map.keys()) | set(alias_map.values()) | {
                "click", "double_click", "right_click", "move", "mouse_down", "mouse_up",
                "drag", "stroke", "type", "key", "hotkey", "scroll", "wait", "done", "fail",
            }
            is_raw_px = force_pixel
            if not is_raw_px and (screen_w > 1000 or screen_h > 1000):
                for _a in act_list[:24]:
                    if not isinstance(_a, dict):
                        continue
                    for _k in ("x", "x1", "x2", "start_x", "end_x", "y", "y1", "y2", "start_y", "end_y"):
                        _v = _a.get(_k)
                        if isinstance(_v, (int, float)) and float(_v) > 1000.0:
                            is_raw_px = True
                            break
                    if not is_raw_px and isinstance(_a.get("coordinate"), (list, tuple)):
                        if any(isinstance(_v, (int, float)) and float(_v) > 1000.0 for _v in _a["coordinate"][:2]):
                            is_raw_px = True
                    if not is_raw_px and isinstance(_a.get("points"), list):
                        if any(
                            isinstance(_pt, (list, tuple)) and len(_pt) >= 2 and (float(_pt[0]) > 1000.0 or float(_pt[1]) > 1000.0)
                            for _pt in _a["points"]
                        ):
                            is_raw_px = True
                    if is_raw_px:
                        break

            def _map_x(v: float) -> int:
                return max(0, min(screen_w - 1, int(round(v)))) if is_raw_px else _clamp_x(v)

            def _map_y(v: float) -> int:
                return max(0, min(screen_h - 1, int(round(v)))) if is_raw_px else _clamp_y(v)

            for a in act_list[:24]:
                if not isinstance(a, dict):
                    continue
                # Unwrap nested single-key format like {"hotkey": {"keys": ["ctrl","shift","t"]}} or {"press": "enter"}
                if "name" not in a and "type" not in a and "action" not in a and len(a) == 1:
                    k0, v0 = next(iter(a.items()))
                    k0_low = str(k0).lower()
                    if k0_low in known_actions:
                        k0_norm = alias_map.get(k0_low, k0_low)
                        if isinstance(v0, dict):
                            a = {"name": k0_norm, **v0}
                        elif isinstance(v0, list) and k0_norm == "hotkey":
                            a = {"name": k0_norm, "keys": v0}
                        elif isinstance(v0, list) and k0_norm == "stroke":
                            a = {"name": "stroke", "points": v0}
                        elif isinstance(v0, list) and k0_norm == "drag" and len(v0) >= 4:
                            a = {"name": "drag", "x1": v0[0], "y1": v0[1], "x2": v0[2], "y2": v0[3]}
                        elif isinstance(v0, list) and k0_norm in ("click", "double_click", "right_click", "move", "mouse_down", "mouse_up") and len(v0) >= 2:
                            a = {"name": k0_norm, "x": v0[0], "y": v0[1]}
                        elif isinstance(v0, str) and k0_norm in ("type", "key", "done", "fail"):
                            a = {"name": k0_norm, "text": v0, "key": v0}
                        elif isinstance(v0, (int, float)) and k0_norm in ("wait", "scroll"):
                            a = {"name": k0_norm, "seconds": v0, "dy": int(v0)}
                raw_name = str(a.get("name") or a.get("type") or a.get("action") or "").strip().lower()
                name = alias_map.get(raw_name, raw_name)
                if name == "done":
                    done = True
                elif name == "fail":
                    fail = True
                elif name in ("click", "double_click", "right_click", "move", "mouse_down", "mouse_up"):
                    x_val = a.get("x", a.get("coordinate", [500, 500])[0] if isinstance(a.get("coordinate"), (list, tuple)) else 500)
                    y_val = a.get("y", a.get("coordinate", [500, 500])[1] if isinstance(a.get("coordinate"), (list, tuple)) else 500)
                    actions.append({"type": name, "x": _map_x(float(x_val)), "y": _map_y(float(y_val))})
                elif name == "drag":
                    c1 = a.get("coordinate") if isinstance(a.get("coordinate"), (list, tuple)) and len(a.get("coordinate")) >= 2 else None
                    c2 = a.get("coordinate2") if isinstance(a.get("coordinate2"), (list, tuple)) and len(a.get("coordinate2")) >= 2 else None
                    actions.append({
                        "type": "drag",
                        "x1": _map_x(float(a.get("x1", a.get("start_x", c1[0] if c1 else 500)))),
                        "y1": _map_y(float(a.get("y1", a.get("start_y", c1[1] if c1 else 500)))),
                        "x2": _map_x(float(a.get("x2", a.get("end_x", c2[0] if c2 else (c1[0] if c1 else 500))))),
                        "y2": _map_y(float(a.get("y2", a.get("end_y", c2[1] if c2 else (c1[1] if c1 else 500))))),
                    })
                elif name == "stroke":
                    raw_pts = a.get("points") or a.get("path") or a.get("coords") or []
                    pts = [
                        (_map_x(float(pt[0])), _map_y(float(pt[1])))
                        for pt in raw_pts
                        if isinstance(pt, (list, tuple)) and len(pt) >= 2
                    ]
                    if len(pts) >= 2:
                        actions.append({"type": "stroke", "points": pts})
                elif name == "type":
                    actions.append({"type": "type", "text": str(a.get("text", a.get("content", "")))})
                elif name == "key":
                    kval = a.get("key", a.get("keys", ""))
                    if isinstance(kval, list):
                        if len(kval) == 1:
                            actions.append({"type": "key", "key": str(kval[0])})
                        elif len(kval) > 1:
                            actions.append({"type": "hotkey", "keys": [str(k) for k in kval]})
                    else:
                        actions.append({"type": "key", "key": str(kval)})
                elif name == "hotkey":
                    keys = a.get("keys", a.get("key", []))
                    if isinstance(keys, str):
                        keys = [k.strip() for k in re.split(r"[+\s,]+", keys) if k.strip()]
                    actions.append({"type": "hotkey", "keys": [str(k) for k in keys]})
                elif name == "scroll":
                    actions.append({"type": "scroll", "dy": int(a.get("dy", a.get("pixels", a.get("amount", -3))))})
                elif name == "wait":
                    actions.append({"type": "wait", "seconds": float(a.get("seconds", a.get("time", a.get("duration", 1.0))))})
            if actions or done or fail:
                return actions, done, fail
        except Exception:
            pass

    for line in raw.splitlines():
        s = line.strip().strip("`")
        if not s:
            continue
        upper = s.upper()
        if upper == "DONE" or upper.startswith("DONE "):
            done = True
            break
        if upper == "FAIL" or upper.startswith("FAIL "):
            fail = True
            break
        m = re.match(r"^(CLICK|DOUBLE_CLICK|RIGHT_CLICK|MOVE)\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)", s, re.I)
        if m:
            act = m.group(1).lower()
            x = _clamp_x(float(m.group(2)))
            y = _clamp_y(float(m.group(3)))
            actions.append({"type": act, "x": x, "y": y})
            continue
        m = re.match(r"^DRAG\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)", s, re.I)
        if m:
            actions.append({
                "type": "drag",
                "x1": _clamp_x(float(m.group(1))),
                "y1": _clamp_y(float(m.group(2))),
                "x2": _clamp_x(float(m.group(3))),
                "y2": _clamp_y(float(m.group(4))),
            })
            continue
        if upper.startswith("STROKE "):
            nums = [float(v) for v in re.findall(r"\d+(?:\.\d+)?", s[7:])]
            if len(nums) >= 4:
                pts = [
                    (_clamp_x(nums[i]), _clamp_y(nums[i + 1]))
                    for i in range(0, len(nums) - 1, 2)
                ]
                actions.append({"type": "stroke", "points": pts})
            continue
        m = re.match(r"^TYPE\s+(.+)$", s, re.I)
        if m:
            txt = m.group(1).strip()
            if (txt.startswith('"') and txt.endswith('"')) or (txt.startswith("'") and txt.endswith("'")):
                txt = txt[1:-1]
            actions.append({"type": "type", "text": txt})
            continue
        m = re.match(r"^HOTKEY\s+(.+)$", s, re.I)
        if m:
            keys = [k.strip().lower() for k in re.split(r"[+\s,]+", m.group(1).strip()) if k.strip()]
            actions.append({"type": "hotkey", "keys": keys})
            continue
        m = re.match(r"^KEY\s+(\S+)", s, re.I)
        if m:
            actions.append({"type": "key", "key": m.group(1).strip().lower()})
            continue
        m = re.match(r"^SCROLL\s+(-?\d+)", s, re.I)
        if m:
            actions.append({"type": "scroll", "dy": int(m.group(1))})
            continue
        m = re.match(r"^WAIT\s+(\d+(?:\.\d+)?)", s, re.I)
        if m:
            actions.append({"type": "wait", "seconds": float(m.group(1))})
            continue
    # Fallback salvage if a multi-point stroke JSON was truncated before closing brackets
    if not actions and '"stroke"' in raw.lower():
        pair_matches = re.findall(r"\[\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)\s*\]", raw)
        if len(pair_matches) >= 2:
            any_gt_1000 = any(float(px) > 1000.0 or float(py) > 1000.0 for px, py in pair_matches)
            use_px = (coord_space == "pixel") or any_gt_1000
            pts = [
                (
                    max(0, min(screen_w - 1, int(round(float(px))))) if use_px else _clamp_x(float(px)),
                    max(0, min(screen_h - 1, int(round(float(py))))) if use_px else _clamp_y(float(py)),
                )
                for px, py in pair_matches[:24]
            ]
            actions.append({"type": "stroke", "points": pts})
    return actions, done, fail


def actions_to_pyautogui(actions: List[Dict[str, Any]]) -> str:
    """Convert structured actions to OSWorld pyautogui code string."""
    lines = ["import pyautogui, time", "pyautogui.PAUSE = 0.05"]
    for a in actions:
        t = a["type"]
        if t == "click":
            lines.append(f"pyautogui.click({a['x']}, {a['y']})")
        elif t == "double_click":
            lines.append(f"pyautogui.doubleClick({a['x']}, {a['y']})")
        elif t == "right_click":
            lines.append(f"pyautogui.rightClick({a['x']}, {a['y']})")
        elif t == "move":
            lines.append(f"pyautogui.moveTo({a['x']}, {a['y']})")
        elif t == "mouse_down":
            lines.append(f"pyautogui.mouseDown({a['x']}, {a['y']})")
        elif t == "mouse_up":
            lines.append(f"pyautogui.mouseUp({a['x']}, {a['y']})")
        elif t == "drag":
            lines.append(f"pyautogui.moveTo({a['x1']}, {a['y1']})")
            lines.append(f"pyautogui.dragTo({a['x2']}, {a['y2']}, duration=0.3)")
        elif t == "stroke":
            pts = a["points"]
            lines.append(f"pyautogui.moveTo({pts[0][0]}, {pts[0][1]})")
            lines.append("pyautogui.mouseDown()")
            for px, py in pts[1:]:
                lines.append(f"pyautogui.moveTo({px}, {py}, duration=0.05)")
            lines.append("pyautogui.mouseUp()")
        elif t == "type":
            lines.append(f"pyautogui.write({a['text']!r}, interval=0.02)")
        elif t == "key":
            lines.append(f"pyautogui.press({a['key']!r})")
        elif t == "hotkey":
            args = ", ".join(repr(k) for k in a["keys"])
            lines.append(f"pyautogui.hotkey({args})")
        elif t == "scroll":
            lines.append(f"pyautogui.scroll({a['dy']})")
        elif t == "wait":
            lines.append(f"time.sleep({min(float(a['seconds']), 5.0)})")
    return "\n".join(lines)


class DesktopMethodAgent:
    """Executes one step (plus optional post-action reflection) for any of the 8 methods."""

    def __init__(
        self,
        method: str,
        deepseek_base_url: str = DEFAULT_DEEPSEEK_BASE_URL,
        deepseek_api_key: str = DEFAULT_DEEPSEEK_API_KEY,
        deepseek_model: str = DEFAULT_DEEPSEEK_MODEL,
        qwen_omni_url: str = DEFAULT_QWEN_OMNI_URL,
        minicpm_url: str = DEFAULT_MINICPM_URL,
        screen_w: int = 1920,
        screen_h: int = 1080,
        max_turns: int = 4,
        evict_block: int = 2,
        img_max_edge: int = 1920,
        img_quality: int = 92,
    ):
        if method not in ALL_METHODS:
            raise ValueError(f"Unknown method: {method}. Expected one of {ALL_METHODS}")
        self.method = method
        self.screen_w = screen_w
        self.screen_h = screen_h
        self.img_max_edge = img_max_edge
        self.img_quality = img_quality
        # DeepSeek-V4.1-Flash and OpenCUA-72B are natively grounded in exact WxH screenshot pixels;
        # Qwen3-VL / GUI-Owl-1.5 / Qwen3-Omni / MiniCPM-o use [0..1000] normalized coordinates.
        self.use_pixel_coords = (False if (method == "miniskydive_split_ctx" and screen_w == 1920) else (method not in ("gui_owl_15_32b", "qwen_omni_30b", "minicpm_o")))
        # Mini-Skydive family uses Block Hysteresis Memory (pinned initial frame + compact rolling context);
        # standard multi-turn baselines (turn_based_cua, gui_owl_15_32b, opencua_72b, minicpm_o, qwen_omni_30b) use fair FIFO sliding window.
        if method == "miniskydive_split_ctx":
            self.memory = BlockHysteresisMemory(max_turns=1, evict_block=1, pin_initial=False)
        elif method in ("miniskydive_ours", "miniskydive_fast", "miniskydive_slow", "miniskydive_no_stream"):
            self.memory = BlockHysteresisMemory(max_turns=max_turns, evict_block=evict_block, pin_initial=True)
        else:
            baseline_turns = min(max_turns, 3) if method in ("gui_owl_15_32b", "opencua_72b") else min(max_turns, 6)
            self.memory = BlockHysteresisMemory(max_turns=baseline_turns, evict_block=1, pin_initial=False)
        self.initial_img_url: Optional[str] = None
        self.action_history: List[str] = []
        self.archived_events: List[str] = []
        self.backend_history: List[str] = []
        self.last_state_note = ""
        self.last_plan = ""
        self.memory_note = ""
        self.step_idx = 0
        self._prev_screenshot: Any = None
        self._prev_was_nonwait: bool = False
        self._noop_streak: int = 0
        self._reset_epoch: int = 0
        self._state_lock = threading.Lock()

        if method == "qwen_omni_30b":
            self.client = OpenAICompatClient(qwen_omni_url, "EMPTY", "Qwen3-Omni-30B-A3B-Instruct")
            self.reflect_client = self.client
        elif method == "minicpm_o":
            self.client = OpenAICompatClient(minicpm_url, "EMPTY", "MiniCPM-o-4_5")
            self.reflect_client = self.client
        elif method == "gui_owl_15_32b":
            self.client = OpenAICompatClient(DEFAULT_GUI_OWL_URL, "EMPTY", "GUI-Owl-1.5-32B-Instruct")
            self.reflect_client = self.client
        elif method == "opencua_72b":
            self.client = OpenAICompatClient(DEFAULT_OPENCUA_URL, "EMPTY", "OpenCUA-72B")
            self.reflect_client = self.client
        else:
            self.client = OpenAICompatClient(deepseek_base_url, deepseek_api_key, deepseek_model)
            self.reflect_client = OpenAICompatClient(deepseek_base_url, deepseek_api_key, deepseek_model)

    def reset(self) -> None:
        self.memory.reset()
        self.client.reset_dedup_session()
        if self.reflect_client is not self.client:
            self.reflect_client.reset_dedup_session()
        with self._state_lock:
            self._reset_epoch += 1
            self.initial_img_url = None
            self.action_history.clear()
            self.archived_events.clear()
            self.backend_history.clear()
            self.last_state_note = ""
            self.last_plan = ""
            self.memory_note = ""
            self.step_idx = 0
            self._prev_screenshot = None
            self._prev_was_nonwait = False
            self._noop_streak = 0

    def _thinking_mode_act(self) -> Optional[str]:
        if self.method in ("miniskydive_ours", "miniskydive_fast", "miniskydive_no_stream", "miniskydive_no_mem", "miniskydive_split_ctx", "freefall", "open_skydive"):
            return "disabled"
        if self.method in ("miniskydive_slow", "turn_based_cua"):
            return "high"
        return None

    def _use_memory(self) -> bool:
        # open_skydive (v0.6.0), freefall, and the Design-3 ablation miniskydive_no_mem are stateless single-frame;
        # turn_based_cua, gui_owl_15_32b, opencua_72b, minicpm_o, qwen_omni_30b keep fair multi-turn history!
        return self.method not in ("open_skydive", "freefall", "miniskydive_no_mem")

    def _use_streaming(self) -> bool:
        return self.method in ("miniskydive_ours", "miniskydive_fast", "miniskydive_no_mem", "miniskydive_split_ctx", "freefall")

    def _use_post_reflect(self) -> bool:
        return self.method in ("miniskydive_ours", "miniskydive_no_stream", "miniskydive_no_mem", "miniskydive_split_ctx")

    def _select_step_thinking_mode(
        self,
        extra_context: str,
        motion_frames: Optional[List[Tuple[str, Any]]],
        prev_nonwait: bool,
        noop_warning: str,
        plan_snapshot: str,
    ) -> Optional[str]:
        """Design 2: Unify fast System 1 (disabled) and on-demand deliberate System 2 (high)
        in a single model over the shared rolling context."""
        base_mode = self._thinking_mode_act()
        if (("127.0.0.1" in self.client.base_url or "localhost" in self.client.base_url) and "qwen3.5" in (self.client.model or "").lower()):
            return "disabled" 
        if (not self._use_post_reflect()) or self.method == "miniskydive_split_ctx":
            return base_mode
        ec = extra_context or ""
        # Keep fast System 1 during continuous pointer tracking, acoustic melody streams, or rapid motion bursts
        if (
            "[MOUSE STATE: LEFT BUTTON CURRENTLY HELD DOWN" in ec
            or "Causal acoustic melody stream" in ec
            or "LIVE MUSICAL NOTES" in ec
            or bool(motion_frames)
        ):
            return "disabled"
        # Trigger on-demand System 2 deliberation over shared context on round/task entry, spoken instruction updates,
        # post-archive recall, error recovery, or post-action spatial/progress verification
        if (
            self.step_idx == 1
            or "LIVE AUDIO HEARD NOW" in ec
            or "[STATIC SCREEN NOTICE" in ec
            or bool(noop_warning)
            or bool(plan_snapshot)
            or prev_nonwait
        ):
            return "high"
        return "disabled"

    def _use_click_review(self) -> bool:
        return self.method == "open_skydive"

    def act(
        self,
        goal: str,
        screenshot: Any,
        extra_context: str = "",
        on_action_line: Optional[Callable[[str], None]] = None,
        motion_frames: Optional[List[Tuple[str, Any]]] = None,
        onset_screenshot: Any = None,
    ) -> StepResult:
        t0 = time.perf_counter()
        self.step_idx += 1
        img_url = encode_image_b64(screenshot, max_edge=self.img_max_edge, quality=self.img_quality)
        with self._state_lock:
            if self.initial_img_url is None:
                self.initial_img_url = img_url
            plan_snapshot = self.last_plan
            mem_snapshot = self.memory_note
            state_snapshot = self.last_state_note
            arch_snapshot = list(self.archived_events[-14:])
            hist_snapshot = list(self.action_history[-12:])
            prev_shot = self._prev_screenshot
            prev_nonwait = self._prev_was_nonwait

        # General visual-feedback loop breaker for stateful memory agents:
        # prevents greedy temperature=0.0 multi-turn copy-paste lock-in after a missed click!
        noop_warning = ""
        call_temp = 0.0
        if self._use_memory() and prev_shot is not None and prev_nonwait:
            diff_pct = compute_image_diff_pct(prev_shot, screenshot)
            if 0.0 <= diff_pct < 0.25:
                with self._state_lock:
                    self._noop_streak += 1
                    streak = self._noop_streak
                noop_warning = (
                    f"[Visual feedback: previous action caused only {diff_pct:.2f}% screen change (no-op #{streak}). "
                    "Do NOT repeat the exact same coordinates/action; choose a different UI target or control.]"
                )
                call_temp = 0.35 if streak >= 2 else 0.15
            else:
                with self._state_lock:
                    self._noop_streak = 0
        elif not prev_nonwait:
            with self._state_lock:
                self._noop_streak = 0

        if self.method == "open_skydive":
            sys_prompt = (
                SYSTEM_OPEN_SKYDIVE_PIXEL.format(screen_w=self.screen_w, screen_h=self.screen_h)
                if self.use_pixel_coords
                else SYSTEM_OPEN_SKYDIVE
            )
        elif self.method == "gui_owl_15_32b":
            sys_prompt = SYSTEM_GUI_OWL_NATIVE
        else:
            sys_prompt = (
                SYSTEM_GUI_UNIFIED_PIXEL.format(screen_w=self.screen_w, screen_h=self.screen_h)
                if self.use_pixel_coords
                else SYSTEM_GUI_UNIFIED
            )
        coord_tag = f"exact pixel coords 0..{self.screen_w}, 0..{self.screen_h}" if self.use_pixel_coords else "[0..1000] coords"
        ts = time.strftime("%H:%M:%S")
        text_parts = [f"[Step {self.step_idx} | t={ts} | res={self.screen_w}x{self.screen_h}] Goal: {goal}"]
        if self._use_memory() and arch_snapshot and self.method in ("miniskydive_ours", "miniskydive_fast", "miniskydive_slow", "miniskydive_no_stream"):
            text_parts.append("Recalled interaction archive (persistent audio/visual facts):\n" + "\n".join(arch_snapshot))
        if self._use_memory() and hist_snapshot and self.method != "miniskydive_split_ctx":
            text_parts.append("Previous steps:\n" + "\n".join(hist_snapshot))
        if self._use_memory() and state_snapshot:
            text_parts.append(f"Last tracked state: {state_snapshot}")
        if noop_warning:
            text_parts.append(noop_warning)
        if plan_snapshot:
            text_parts.append(f"VERIFIED NEXT PLAN (follow this precisely): {plan_snapshot}")
        if mem_snapshot:
            text_parts.append(
                "Background working memory (declarative facts/corrections only — ALWAYS decide immediate timing and action from the CURRENT live screen & latest audio): "
                + mem_snapshot
            )
        if extra_context:
            text_parts.append(extra_context)
        if motion_frames:
            text_parts.append(
                f"[CONTINUOUS MOTION STREAM: {len(motion_frames)} chronological intermediate preview frame(s) since previous turn, followed by the FULL-RES {self.screen_w}x{self.screen_h} LATEST LIVE SCREEN]"
            )
        else:
            text_parts.append(f"[CURRENT SCREEN ({self.screen_w}x{self.screen_h}) — ground ALL {coord_tag} strictly on this latest image]")
        user_content: List[Dict[str, Any]] = [{"type": "text", "text": "\n".join(text_parts)}]
        if motion_frames:
            for lbl, mimg in motion_frames:
                user_content.append({"type": "text", "text": f"[Intermediate motion preview {lbl} (downscaled)]"})
                user_content.append({"type": "image_url", "image_url": {"url": encode_image_b64(mimg, max_edge=640, quality=68)}})
            user_content.append({"type": "text", "text": f"[LATEST LIVE SCREEN ({self.screen_w}x{self.screen_h}) — ground ALL {coord_tag} strictly on this final frame]"})
        user_content.append({"type": "image_url", "image_url": {"url": img_url}})
        user_msg = {
            "role": "user",
            "content": user_content,
        }

        if self._use_memory():
            messages = self.memory.build_messages(sys_prompt, user_msg)
        else:
            messages = [{"role": "system", "content": sys_prompt}, user_msg]

        use_json_fmt = self.method not in ("qwen_omni_30b", "minicpm_o", "gui_owl_15_32b", "opencua_72b")
        step_think_mode = self._select_step_thinking_mode(
            extra_context=extra_context,
            motion_frames=motion_frames,
            prev_nonwait=prev_nonwait,
            noop_warning=noop_warning,
            plan_snapshot=plan_snapshot,
        )
        tel = self.client.chat(
            messages=messages,
            max_tokens=768 if step_think_mode != "high" else 4096,
            temperature=call_temp,
            thinking_mode=step_think_mode,
            stream=self._use_streaming(),
            on_line=on_action_line if (self._use_streaming() and step_think_mode == "disabled") else None,
            response_format={"type": "json_object"} if use_json_fmt else None,
        )

        # Open-Skydive v0.6.0 review/approval pass before clicking
        if self._use_click_review() and "click" in tel.raw_content.lower():
            rev_msgs = [
                {
                    "role": "system",
                    "content": "Review the proposed UI action against the screenshot. Return the final confirmed or corrected minified JSON action only.",
                },
                user_msg,
                {"role": "assistant", "content": tel.raw_content},
                {"role": "user", "content": "Confirm or correct this click target in minified JSON."},
            ]
            rev_tel = self.client.chat(
                rev_msgs,
                max_tokens=256,
                temperature=0.0,
                thinking_mode="disabled",
                stream=False,
                response_format={"type": "json_object"},
            )
            tel.total_ms += rev_tel.total_ms
            tel.ttfa_ms = tel.total_ms
            tel.prompt_tokens += rev_tel.prompt_tokens
            tel.completion_tokens += rev_tel.completion_tokens
            if "{" in rev_tel.raw_content:
                tel.raw_content = rev_tel.raw_content

        actions, done, fail = parse_line_actions(
            tel.raw_content,
            self.screen_w,
            self.screen_h,
            coord_space="pixel" if self.use_pixel_coords else "norm1000",
        )
        state_note = extract_state_note(tel.raw_content)
        if self._use_memory():
            # Record informative turns (executed actions, live audio/musical cues, or meaningful >=2.0% visual transitions),
            # avoiding bloating the rolling context with redundant static 0.12s wait polling frames (matches skydive-deepseek active_stream_min_change_ratio).
            has_live_cue = ("LIVE AUDIO HEARD" in (extra_context or "")) or (onset_screenshot is not None)
            is_nonwait_batch = any(a.get("type") != "wait" for a in actions) or done or fail
            meaningful_visual_step = True
            if (not is_nonwait_batch) and (not has_live_cue) and prev_shot is not None:
                if self.method in ("miniskydive_ours", "miniskydive_fast", "miniskydive_no_stream", "miniskydive_split_ctx"):
                    meaningful_visual_step = (len(self.memory.turns) == 0)
            if is_nonwait_batch or has_live_cue or meaningful_visual_step:
                safe_asst = tel.raw_content if (tel.raw_content and tel.raw_content.strip()) else '{"actions":[{"name":"wait","seconds":0.12}]}'
                self.memory.record_turn(user_msg, {"role": "assistant", "content": safe_asst})
        with self._state_lock:
            if state_note:
                self.last_state_note = state_note
            # Clear one-shot verified plan once System 1 has consumed it on an active non-wait step
            if any(a.get("type") != "wait" for a in actions):
                self.last_plan = ""
            if self._use_memory() and extra_context and ("LIVE AUDIO HEARD" in extra_context or "LIVE MUSICAL NOTES" in extra_context):
                for ln in extra_context.splitlines():
                    if "LIVE AUDIO HEARD" in ln or "LIVE MUSICAL NOTES" in ln:
                        self.archived_events.append(f"Step {self.step_idx}: {ln[:220]}")
            norm_summary = self._normalize_actions_for_log(actions)
            tag = "DONE" if done else ("FAIL" if fail else json.dumps(norm_summary, ensure_ascii=False))
            st_prefix = f" [state={state_note}]" if state_note else ""
            self.action_history.append(f"Step {self.step_idx}{st_prefix}: {tag}")
            act_types = ", ".join(str(a.get("type", "act")) for a in actions) if actions else ("DONE" if done else ("FAIL" if fail else "wait"))
            self.backend_history.append(f"Step {self.step_idx}: frontend executed [{act_types}]")
            self._prev_screenshot = screenshot
            self._prev_was_nonwait = any(a.get("type") != "wait" for a in actions)

        return StepResult(
            actions=actions,
            done=done,
            fail=fail,
            text_response=tel.raw_content,
            act_telemetry=tel,
            step_wall_ms=(time.perf_counter() - t0) * 1000.0,
        )

    def _normalize_actions_for_log(self, actions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if self.use_pixel_coords:
            return [dict(a) for a in actions]
        norm_actions: List[Dict[str, Any]] = []
        for a in actions:
            na = dict(a)
            if "x" in na:
                na["x"] = int(round(float(na["x"]) * 1000.0 / self.screen_w))
            if "y" in na:
                na["y"] = int(round(float(na["y"]) * 1000.0 / self.screen_h))
            if "x1" in na:
                na["x1"] = int(round(float(na["x1"]) * 1000.0 / self.screen_w))
                na["y1"] = int(round(float(na["y1"]) * 1000.0 / self.screen_h))
                na["x2"] = int(round(float(na["x2"]) * 1000.0 / self.screen_w))
                na["y2"] = int(round(float(na["y2"]) * 1000.0 / self.screen_h))
            if "points" in na and isinstance(na["points"], list):
                na["points"] = [
                    [
                        int(round(float(pt[0]) * 1000.0 / self.screen_w)),
                        int(round(float(pt[1]) * 1000.0 / self.screen_h)),
                    ]
                    for pt in na["points"]
                    if isinstance(pt, (list, tuple)) and len(pt) >= 2
                ]
            norm_actions.append(na)
        return norm_actions

    def post_action_reflect(
        self,
        goal: str,
        executed_actions: List[Dict[str, Any]],
        after_screenshot: Any,
        before_screenshot: Any = None,
        async_declarative: bool = False,
        extra_context: str = "",
    ) -> Tuple[Optional[Dict[str, Any]], Optional[CallTelemetry]]:
        if not self._use_post_reflect():
            return None, None
        after_url = encode_image_b64(after_screenshot, max_edge=self.img_max_edge, quality=self.img_quality)
        before_url = encode_image_b64(before_screenshot, max_edge=self.img_max_edge, quality=self.img_quality) if before_screenshot is not None else None
        diff_pct = compute_image_diff_pct(before_screenshot, after_screenshot) if before_screenshot is not None else -1.0
        if diff_pct < 0:
            diff_note = "unavailable"
        elif diff_pct < 0.25:
            diff_note = f"{diff_pct:.2f}% (SCREEN BARELY CHANGED — previous click/action likely MISSED target! Give a DIFFERENT corrected coordinate or shortcut!)"
        else:
            diff_note = f"{diff_pct:.2f}% (screen updated)"

        norm_actions = self._normalize_actions_for_log(executed_actions)
        is_split = (self.method == "miniskydive_split_ctx")
        if is_split:
            before_url = None
            diff_note = "isolated backend check (no frontend frame diff)"
            norm_actions = [{"type": a.get("type", "action")} for a in executed_actions]
        with self._state_lock:
            start_epoch = self._reset_epoch
            if not is_split:
                self._noop_streak = 0
            init_url = None if is_split else (self.initial_img_url if self._use_memory() else None)
            if is_split:
                hist_text = "\n".join(self.backend_history[-8:]) or "(none)"
            else:
                hist_text = ("\n".join(self.action_history[-12:]) if self._use_memory() else "(disabled)") or "(none)"
            prev_mem = self.memory_note if self._use_memory() else ""

        coord_rule = (
            f"exact integer PIXEL coordinates in 0..{self.screen_w}, 0..{self.screen_h}"
            if self.use_pixel_coords
            else "integers in [0, 1000] normalized space"
        )
        if async_declarative:
            prompt = (
                f"Goal: {goal}\n"
                f"Screen resolution: {self.screen_w}x{self.screen_h} (use {coord_rule} ONLY).\n"
                f"Previous working memory: {prev_mem or '(empty)'}\n"
                f"Recent actions:\n{hist_text}\n"
                f"Latest audio/HUD context:\n{extra_context or '(none)'}\n"
                f"Screen pixel change after last action: {diff_note}\n"
                "Update the persistent declarative working memory (facts, entity/state mappings, constraints, or systematic accuracy corrections). "
                "Do NOT emit transient wait/stop commands. Output STRICT JSON with keys: completed, need_continue, error_detected, memory_note."
            )
            sys_ref = (
                SYSTEM_ASYNC_MEMORY_REFLECTOR.replace(
                    "1. COORDINATE SPACE: EVERY coordinate you mention in memory_note MUST strictly be an integer in [0, 1000] normalized space (top-left=0,0, bottom-right=1000,1000). NEVER write raw pixel coordinates (never write numbers >1000 like 1160 or 1280).",
                    f"1. COORDINATE SPACE: EVERY coordinate you mention in memory_note MUST strictly be {coord_rule}.",
                ).replace("[0..1000]", f"0..{self.screen_w}x{self.screen_h}")
                if self.use_pixel_coords
                else SYSTEM_ASYNC_MEMORY_REFLECTOR
            )
        else:
            prompt = REFLECT_PROMPT_TEMPLATE.format(
                goal=goal,
                history=hist_text,
                executed=json.dumps(norm_actions, ensure_ascii=False),
                diff_note=diff_note,
            )
            sys_ref = (
                SYSTEM_REFLECTOR.replace("[0..1000]", f"0..{self.screen_w}x{self.screen_h} pixel")
                if self.use_pixel_coords
                else SYSTEM_REFLECTOR
            )

        content: List[Dict[str, Any]] = [{"type": "text", "text": prompt}]
        if init_url is not None and init_url != before_url and init_url != after_url:
            content.append({"type": "text", "text": "[Initial Screen]"})
            content.append({"type": "image_url", "image_url": {"url": init_url}})
        if before_url is not None and before_url != after_url:
            content.append({"type": "text", "text": "[Before Last Action]"})
            content.append({"type": "image_url", "image_url": {"url": before_url}})
        content.append({"type": "text", "text": "[UPDATED Screen After Last Action]"})
        content.append({"type": "image_url", "image_url": {"url": after_url}})

        messages = [
            {"role": "system", "content": sys_ref},
            {"role": "user", "content": content},
        ]
        is_local_qwen35 = (("127.0.0.1" in self.reflect_client.base_url or "localhost" in self.reflect_client.base_url) and "qwen3.5" in (self.reflect_client.model or "").lower())
        tel = self.reflect_client.chat(
            messages=messages,
            max_tokens=384 if is_local_qwen35 else 2048,
            temperature=0.0,
            thinking_mode="disabled" if is_local_qwen35 else "low",
            stream=False,
            response_format=None if is_local_qwen35 else {"type": "json_object"},
        )
        parsed: Optional[Dict[str, Any]] = None
        raw = tel.raw_content.strip()
        if "{" in raw:
            try:
                cand = json.loads(raw[raw.find("{") : raw.rfind("}") + 1])
                if isinstance(cand, dict) and ("completed" in cand or "next_plan" in cand or "memory_note" in cand):
                    parsed = cand
            except Exception:
                parsed = None
        with self._state_lock:
            if parsed and self._reset_epoch == start_epoch:
                def _handoff_text(s: str) -> str:
                    if not is_split:
                        return s
                    # Isolated backend lacks shared coordinate calibration with frontend; pass semantic subgoal text
                    s = re.sub(r"\[\s*\d{1,4}\s*,\s*\d{1,4}\s*\]", "[target UI element]", s)
                    s = re.sub(r"\(\s*\d{1,4}\s*,\s*\d{1,4}\s*\)", "(target UI element)", s)
                    return s
                if async_declarative:
                    if parsed.get("memory_note"):
                        self.memory_note = _handoff_text(str(parsed["memory_note"]))[:360]
                        if is_split:
                            self.backend_history.append(f"  [Backend note] {self.memory_note[:120]}")
                else:
                    if parsed.get("next_plan"):
                        self.last_plan = _handoff_text(str(parsed["next_plan"]))
                        if is_split:
                            self.backend_history.append(f"  [Backend directive] {self.last_plan[:120]}")
                    elif parsed.get("completed"):
                        self.last_plan = "Task visually confirmed complete — output DONE."
                    if parsed.get("error_detected"):
                        self.action_history.append(f"  [Reflector ERROR] diff={diff_pct:.2f}% -> {self.last_plan[:120]}")
        return parsed, tel

    def recall_motion_archive(
        self,
        goal: str,
        archived_frames: List[Tuple[float, Any]],
        current_screenshot: Any,
        extra_context: str = "",
    ) -> Tuple[Optional[Dict[str, Any]], Optional[CallTelemetry]]:
        """On-demand Design-2 + Design-3 slow deliberation over recalled raw motion-history frames
        when a rapid visual animation/shuffle/carousel burst settles into a decision prompt."""
        if not (self._use_post_reflect() and self._use_memory()):
            return None, None
        if len(archived_frames) < 3:
            return None, None

        # Sample up to 12 chronological frames from the archive (fast <0.9s ViT prefill + zero timeout risk!)
        max_hist = 2 if self.method == "miniskydive_split_ctx" else 12
        if len(archived_frames) <= max_hist:
            picked = list(archived_frames)
        else:
            idxs = sorted(set([0, 1] + [int(round(i * (len(archived_frames) - 1) / (max_hist - 1))) for i in range(max_hist)]))
            picked = [archived_frames[i] for i in idxs[:max_hist]]

        coord_rule = (
            f"exact integer PIXEL coordinates in 0..{self.screen_w}, 0..{self.screen_h}"
            if self.use_pixel_coords
            else "integers in [0, 1000] normalized space"
        )
        prompt = (
            f"Goal: {goal}\n"
            f"Screen resolution: {self.screen_w}x{self.screen_h} ({coord_rule}).\n"
            f"Current HUD/Audio context:\n{extra_context or '(none)'}\n"
            f"Below are {len(picked)} chronological recalled frames from the motion archive (t={picked[0][0]:.2f}s -> t={picked[-1][0]:.2f}s) "
            f"followed by the CURRENT SETTLED LIVE SCREEN ({self.screen_w}x{self.screen_h}).\n"
            "Trace the target step-by-step directly inside the JSON fields below (initial position -> each observed swap/move -> final resting position) and give the exact single action to execute immediately:\n"
            "{\"initial\":\"slot/pos\",\"transitions\":[\"1<->2=>2\"],\"final\":\"slot/pos\",\"completed\":false,\"need_continue\":true,\"error_detected\":false,\"next_plan\":\"exact single action (prefer number/shortcut key if numbered, or exact pixel click)\"}"
        )
        content: List[Dict[str, Any]] = [{"type": "text", "text": prompt}]
        for ts_f, img_f in picked:
            content.append({"type": "text", "text": f"[Recalled archive frame t={ts_f:.2f}s]"})
            content.append({"type": "image_url", "image_url": {"url": encode_image_b64(img_f, max_edge=576, quality=65)}})
        content.append({"type": "text", "text": f"[CURRENT SETTLED LIVE SCREEN ({self.screen_w}x{self.screen_h}) — act immediately]"})
        content.append({"type": "image_url", "image_url": {"url": encode_image_b64(current_screenshot, max_edge=self.img_max_edge, quality=self.img_quality)}})

        sys_recall = (
            "You are the sub-second visual memory recall and spatiotemporal tracker. "
            "Fill initial, transitions, final, and next_plan in STRICT minified JSON ONLY so execution happens in < 1 second."
        )
        is_local_qwen35 = (("127.0.0.1" in self.reflect_client.base_url or "localhost" in self.reflect_client.base_url) and "qwen3.5" in (self.reflect_client.model or "").lower())
        tel = self.reflect_client.chat(
            messages=[
                {"role": "system", "content": sys_recall},
                {"role": "user", "content": content},
            ],
            max_tokens=512 if is_local_qwen35 else 1536,
            temperature=0.0,
            thinking_mode="disabled" if is_local_qwen35 else "low",
            stream=False,
            response_format=None if is_local_qwen35 else {"type": "json_object"},
        )
        parsed: Optional[Dict[str, Any]] = None
        raw = tel.raw_content.strip()
        if "{" in raw:
            try:
                cand = json.loads(raw[raw.find("{") : raw.rfind("}") + 1])
                if isinstance(cand, dict):
                    plan_val = (
                        cand.get("next_plan")
                        or cand.get("next_action_plan")
                        or cand.get("plan")
                        or (json.dumps(cand["actions"], ensure_ascii=False) if "actions" in cand else "")
                    )
                    if plan_val:
                        cand["next_plan"] = str(plan_val)
                        parsed = cand
            except Exception:
                parsed = None
        with self._state_lock:
            if parsed and parsed.get("next_plan"):
                init_s = str(parsed.get("initial") or "")[:80]
                trans_s = ", ".join(str(x) for x in (parsed.get("transitions") or [])[:8])[:180]
                fin_s = str(parsed.get("final") or "")[:120]
                if self.method == "miniskydive_split_ctx":
                    clean_p = re.sub(r"\[\s*\d{1,4}\s*,\s*\d{1,4}\s*\]|\(\s*\d{1,4}\s*,\s*\d{1,4}\s*\)", "target", str(parsed["next_plan"]))
                    self.last_plan = f"[Backend async hint] {clean_p}"[:260]
                    trace_prefix = ""
                else:
                    trace_prefix = f"[Motion-Archive Recall Verified: initial={init_s} | sequence={trans_s} | FINAL={fin_s}] " if (fin_s or trans_s) else ""
                    self.last_plan = (trace_prefix + str(parsed["next_plan"]))[:460]
                if self._use_memory() and trace_prefix:
                    self.archived_events.append(f"Step {self.step_idx}: {trace_prefix.strip()}")
        return parsed, tel
