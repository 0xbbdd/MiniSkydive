from __future__ import annotations


# === test_linux_realtime_virtual_cursor.py ===
"""Comprehensive tests for:
1) Linux executor, Linux Floating Companion UI, and device target routing
2) OpenAI Realtime WebSocket API (`/v1/realtime`) full-duplex voice, vision & multi-step GUI loop
3) Google Gemini Live WebSocket API (`BidiGenerateContent`) full-duplex audio, video & multi-step GUI loop
4) Virtual Agent Cursor (`cursor.move`) capability negotiation, toggle, and desktop glide/expiry
"""
import asyncio
import base64
import io
import json
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image
from starlette.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from linux.miniskydive_linux import MiniSkydiveLinuxClient, _HeadlessLinuxTkStub
from skydive_agent.actions.executor import make_platform_executor, normalize_device_target
from skydive_agent.actions.linux_executor import LinuxExecutor, coords_to_linux_screen, normalize_linux_keys
from skydive_agent.actions.parser import parse_action_line
from skydive_agent.agent.runtime import SkyDiveRuntime
from skydive_agent.api.server import create_app
from skydive_agent.api.skydive_session import MEDIA_HEADER
from skydive_agent.audio.asr import MockASR
from skydive_agent.config import AppConfig, LLMConfig
from skydive_agent.context.history_store import HistoryStore
from skydive_agent.llm.client import LLMCallResult, UnifiedDualModeLLM
from skydive_agent.llm.realtime_bridge import build_realtime_endpoint, resolve_realtime_provider, resolve_ws_proxy
from skydive_agent.types import ScreenFrame
from windows.miniskydive_win import MiniSkydiveWindowsClient, _HeadlessTkStub


def _make_jpeg(w: int = 800, h: int = 500, color: tuple[int, int, int] = (24, 36, 52)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="JPEG", quality=60)
    return buf.getvalue()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


# ---------------------------------------------------------------------------
# 1. Linux Executor + Linux Companion UI tests
# ---------------------------------------------------------------------------
def test_linux_target_executor_verbs_and_companion_ui(monkeypatch):
    assert normalize_device_target("linux") == "linux"
    assert normalize_device_target("auto", platform_override="linux") == "linux"
    ex = make_platform_executor(target="linux", dry_run=False, coord_space="pixel")
    assert isinstance(ex, LinuxExecutor)

    # Key normalization (`cmd+c` -> `ctrl+c`, `enter` -> `Return`)
    assert normalize_linux_keys(["cmd", "c"]) == ["ctrl", "c"]
    assert normalize_linux_keys(["shift", "enter"]) == ["shift", "Return"]

    # Pixel & normalized coordinate mapping
    frame = ScreenFrame(jpeg_bytes=b"x", width=1000, height=500, seq=1)
    assert coords_to_linux_screen(500, 250, frame=frame, bounds=(0, 0, 2000, 1000), coord_space="pixel") == (1000, 500)

    recorded_cmds: list[tuple[list[str], bytes | None]] = []

    def _fake_runner(argv: list[str], stdin_bytes: bytes | None) -> subprocess.CompletedProcess[bytes]:
        recorded_cmds.append((argv, stdin_bytes))
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    lex = LinuxExecutor(
        coord_space="pixel",
        bounds_provider=lambda: (0, 0, 1920, 1080),
        runner=_fake_runner,
    )

    async def _run_all() -> None:
        for line in (
            "click 500 250 left",
            "double_click 200 100",
            "right_click 300 150",
            "drag 100 100 400 300",
            "scroll 500 250 0 -3",
            'type "Hello Linux 中文"',
            "press cmd+l",
            'open_app "浏览器"',
            'open_url "https://example.com"',
            "stroke 100 100 200 150 300 120",
        ):
            cmd = parse_action_line(line)
            assert cmd is not None
            res = await lex.execute(cmd, frame)
            assert res.ok is True, f"LinuxExecutor failed on {line}: {res.error}"

    asyncio.run(_run_all())

    flat_argvs = [" ".join(a) for a, _ in recorded_cmds]
    assert any("xdotool mousemove 960 540 click 1" in s for s in flat_argvs)
    assert any("click --repeat 2" in s for s in flat_argvs)
    assert any("click 3" in s for s in flat_argvs)
    assert any("click --repeat 3 --delay 55 4" in s for s in flat_argvs)  # X11 wheel up (3 ticks)
    assert any("xclip -selection clipboard" in s for s in flat_argvs)
    assert any("xdotool key --clearmodifiers ctrl+l" in s for s in flat_argvs)
    assert any("google-chrome" in s for s in flat_argvs)
    assert any("xdg-open https://example.com" in s for s in flat_argvs)

    # Linux Companion UI state sync + Virtual Agent Cursor glide & auto-hide
    lc = MiniSkydiveLinuxClient(
        "ws://127.0.0.1:8790/v1/session",
        tk_module=_HeadlessLinuxTkStub,
        owns_backend=False,
        virtual_cursor=True,
    )
    lc.ui_queue.put(("cursor", (640, 360, "click")))
    lc._ui_tick()
    assert lc._cursor_visible is True
    assert lc.cursor_lbl.get() == "↖ AI ●"

    # Expire cursor -> withdraws cleanly
    lc._cursor_expiry = time.monotonic() - 0.1
    lc._ui_tick()
    assert lc._cursor_visible is False
    assert lc.cursor_win.config_kwargs.get("visible") is False

    # Server `live.state(on=False)` syncs Linux bar to Mic OFF / PAUSED
    lc.ui_queue.put(("live_state", {"on": False, "status_hint": "Paused"}))
    lc._ui_tick()
    assert lc.live_on is False
    assert lc.mic_btn.get() == "○ Mic OFF"
    assert lc.state_lbl.get() == "PAUSED"
    lc._quit_app()


# ---------------------------------------------------------------------------
# 2. HTTP OpenAI & Gemini Official Endpoint Compatibility + Dialect Detection
# ---------------------------------------------------------------------------
def test_realtime_provider_detection_and_official_http_payload_cleanliness(monkeypatch):
    import urllib.request

    assert resolve_realtime_provider(LLMConfig(dialect="deepseek", model="deepseek-v4")) is None
    assert resolve_realtime_provider(LLMConfig(dialect="openai_realtime", model="gpt-4o-realtime-preview")) == "openai_realtime"
    assert resolve_realtime_provider(LLMConfig(dialect="deepseek", model="gpt-4o-realtime-preview")) == "openai_realtime"
    assert resolve_realtime_provider(LLMConfig(dialect="gemini_live", model="gemini-2.0-flash-exp")) == "gemini_live"
    assert resolve_realtime_provider(LLMConfig(dialect="deepseek", model="gemini-4-live")) == "gemini_live"

    # Leftover local default URL `http://127.0.0.1:8000/v1` + `your-vision-model` must auto-upgrade on Windows!
    oai_def_url, _ = build_realtime_endpoint(
        LLMConfig(dialect="openai_realtime", base_url="http://127.0.0.1:8000/v1", model="your-vision-model", api_key_value="sk-w"),
        "openai_realtime",
    )
    assert oai_def_url == "wss://api.openai.com/v1/realtime?model=gpt-4o-realtime-preview"

    # Clash / v2rayN Windows System Proxy returns BOTH `socks` and `https`/`http` -> MUST pick HTTP CONNECT (`http://...`)
    # instead of `socks5h://` so Windows never crashes without `python-socks`!
    monkeypatch.setattr(
        urllib.request,
        "getproxies",
        lambda: {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890", "socks": "http://127.0.0.1:7890"},
    )
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda _h: False)
    assert resolve_ws_proxy("wss://api.openai.com/v1/realtime") == "http://127.0.0.1:7890"
    assert resolve_ws_proxy("ws://127.0.0.1:8790/v1/session") is None

    oai_url, oai_hdr = build_realtime_endpoint(
        LLMConfig(dialect="openai_realtime", base_url="https://api.openai.com/v1", model="gpt-4o-realtime-preview", api_key_value="sk-test123"),
        "openai_realtime",
    )
    assert oai_url == "wss://api.openai.com/v1/realtime?model=gpt-4o-realtime-preview"
    assert oai_hdr["OpenAI-Beta"] == "realtime=v1"
    assert oai_hdr["Authorization"] == "Bearer sk-test123"

    gem_url, gem_hdr = build_realtime_endpoint(
        LLMConfig(dialect="gemini_live", base_url="", model="gemini-4-live", api_key_value="AIzaSyTest"),
        "gemini_live",
    )
    assert "BidiGenerateContent" in gem_url and "key=AIzaSyTest" in gem_url
    assert gem_hdr["x-goog-api-key"] == "AIzaSyTest"

    # Official HTTP OpenAI / Gemini endpoints must NOT receive vLLM-only `chat_template_kwargs`
    c_oai = UnifiedDualModeLLM(LLMConfig(dialect="openai", base_url="https://api.openai.com/v1", model="gpt-4.1"))
    assert "chat_template_kwargs" not in c_oai.build_fast_action_payload([{"role": "user", "content": "hi"}])
    asyncio.run(c_oai.aclose())

    c_ds = UnifiedDualModeLLM(LLMConfig(dialect="deepseek", base_url="http://127.0.0.1:8000/v1", model="ds"))
    assert "chat_template_kwargs" in c_ds.build_fast_action_payload([{"role": "user", "content": "hi"}])
    assert "x-opencode-session" not in c_ds._headers()
    asyncio.run(c_ds.aclose())

    # OpenCode Go (`opencode.ai` or `oc_sk_...` key) auto-injects `x-opencode-session` and omits `chat_template_kwargs`
    c_oc = UnifiedDualModeLLM(
        LLMConfig(base_url="https://opencode.ai/inference/go/v1", model="kimi-k2.5", api_key_value="oc_sk_demo123"),
        session_id="sess42",
    )
    oc_h = c_oc._headers()
    assert oc_h["x-opencode-session"] == "ses_sess42"
    assert oc_h["Authorization"] == "Bearer oc_sk_demo123"
    assert "chat_template_kwargs" not in c_oc.build_fast_action_payload([{"role": "user", "content": "hi"}])
    asyncio.run(c_oc.aclose())


# ---------------------------------------------------------------------------
# 3. OpenAI Realtime WebSocket API End-to-End (Voice + Vision + 2-Step GUI)
# ---------------------------------------------------------------------------
def test_openai_realtime_websocket_bridge_voice_and_multistep_gui(tmp_path):
    import websockets

    rt_port = _free_port()
    received_events: list[dict[str, Any]] = []
    response_turn = {"n": 0}
    server_loop_holder: dict[str, Any] = {}
    stop_srv_evt = threading.Event()

    async def _mock_openai_realtime_handler(ws: Any) -> None:
        async for raw in ws:
            ev = json.loads(raw)
            received_events.append(ev)
            etype = ev.get("type")
            if etype == "session.update":
                await ws.send(json.dumps({"type": "session.updated", "session": ev.get("session")}))
            elif etype == "input_audio_buffer.append":
                # Simulate Server VAD speech detection + voice transcription + reply on first audio packet!
                if not any(x.get("type") == "_voice_handled" for x in received_events):
                    received_events.append({"type": "_voice_handled"})
                    await ws.send(json.dumps({"type": "input_audio_buffer.speech_started"}))
                    await ws.send(json.dumps({"type": "input_audio_buffer.speech_stopped"}))
                    await ws.send(
                        json.dumps(
                            {
                                "type": "conversation.item.input_audio_transcription.completed",
                                "transcript": "语音测试你好",
                            }
                        )
                    )
                    await ws.send(json.dumps({"type": "response.text.delta", "delta": 'say "你好，OpenAI Realtime 已连接"\n'}))
                    await ws.send(json.dumps({"type": "response.text.delta", "delta": 'done "greeted"\n'}))
                    await ws.send(json.dumps({"type": "response.done"}))
            elif etype == "response.create":
                response_turn["n"] += 1
                if response_turn["n"] == 1:
                    # Step 1: emit normalized 0..1000 click (500, 500 -> 400, 250 on 800x500 frame!) without `done`
                    await ws.send(json.dumps({"type": "response.text.delta", "delta": "click 500 500 left\n"}))
                    await ws.send(json.dumps({"type": "response.done"}))
                else:
                    # Step 2 (after receiving post-action fresh_frame!): verify & finish
                    await ws.send(json.dumps({"type": "response.text.delta", "delta": 'say "已完成点击确认"\ndone "clicked"\n'}))
                    await ws.send(json.dumps({"type": "response.done"}))

    def _run_mock_rt_server() -> None:
        async def _serve() -> None:
            server_loop_holder["ready"] = True
            async with websockets.serve(_mock_openai_realtime_handler, "127.0.0.1", rt_port):
                while not stop_srv_evt.is_set():
                    await asyncio.sleep(0.05)

        asyncio.run(_serve())

    t_srv = threading.Thread(target=_run_mock_rt_server, daemon=True)
    t_srv.start()
    while "ready" not in server_loop_holder:
        time.sleep(0.02)

    try:
        cfg = AppConfig()
        cfg.context.runs_dir = str(tmp_path)
        cfg.llm.dialect = "openai_realtime"
        cfg.llm.base_url = f"ws://127.0.0.1:{rt_port}/v1/realtime"
        cfg.llm.model = "gpt-4o-realtime-preview"
        cfg.llm.api_key_value = "sk-local-realtime-test"

        rt = SkyDiveRuntime(cfg, asr=MockASR("unused"), history=HistoryStore(tmp_path, session_id="rt-oai"))
        app = create_app(runtime=rt)

        with TestClient(app) as client:
            with client.websocket_connect("/v1/session") as ws:
                ws.send_json(
                    {
                        "type": "session.create",
                        "data": {
                            "mode": "drive",
                            "capabilities": ["fresh_frame", "virtual_cursor"],
                            "displays": [{"id": 1, "width_pt": 800, "height_pt": 500, "scale": 1.0, "origin": [0, 0]}],
                        },
                    }
                )
                _ = ws.receive_json()
                _ = ws.receive_json()
                ws.send_bytes(MEDIA_HEADER.pack(1, 0.05, 1) + _make_jpeg(800, 500))

                # (A) Send live 24kHz PCM audio -> routed directly to OpenAI Realtime WS!
                pcm24k = np.zeros(2400, dtype=np.int16).tobytes()
                ws.send_bytes(MEDIA_HEADER.pack(2, 0.10, 1) + pcm24k)

                saw_voice_transcript = False
                saw_voice_reply = False
                for _ in range(30):
                    ev = ws.receive_json()
                    if ev["type"] == "live.transcript" and ev["data"]["text"] == "语音测试你好":
                        saw_voice_transcript = True
                    elif ev["type"] == "say" and "OpenAI Realtime 已连接" in ev["data"]["text"]:
                        saw_voice_reply = True
                    elif ev["type"] == "task.outcome" and ev["data"]["outcome"] == "completed" and saw_voice_reply:
                        break
                assert saw_voice_transcript and saw_voice_reply

                # (B) Multi-step closed-loop GUI task over OpenAI Realtime + Virtual Agent Cursor!
                ws.send_json({"type": "input.text.append", "data": {"text": "Click center button"}})
                executed_lines: list[str] = []
                cursor_moves: list[dict[str, Any]] = []
                saw_fresh_pull = False
                saw_final_say = False
                for _ in range(45):
                    ev = ws.receive_json()
                    if ev["type"] == "cursor.move":
                        cursor_moves.append(ev["data"])
                    elif ev["type"] == "computer.commands":
                        for c in ev["data"]["cmds"]:
                            executed_lines.append(c["line"])
                            ws.send_json(
                                {
                                    "type": "computer.command.results",
                                    "data": {"results": [{"cmd_id": c["cmd_id"], "ok": True, "exec_ms": 9.5}]},
                                }
                            )
                    elif ev["type"] == "media.frame.request":
                        saw_fresh_pull = True
                        ws.send_bytes(MEDIA_HEADER.pack(1, 0.4, 2) + _make_jpeg(800, 500, (80, 120, 160)))
                        ws.send_json({"type": "media.frame.result", "data": {"request_id": ev["data"]["request_id"], "ok": True, "seq": 2}})
                    elif ev["type"] == "say" and "已完成点击确认" in ev["data"]["text"]:
                        saw_final_say = True
                    elif ev["type"] == "task.outcome" and ev["data"]["outcome"] == "completed" and saw_final_say:
                        break

                assert executed_lines == ["click 400 250", 'done "clicked"']
                assert saw_fresh_pull is True
                assert saw_final_say is True
                assert len(cursor_moves) >= 1
                assert abs(cursor_moves[0]["nx"] - 0.5) < 0.01 and abs(cursor_moves[0]["ny"] - 0.5) < 0.01
    finally:
        stop_srv_evt.set()
        t_srv.join(timeout=2.0)


# ---------------------------------------------------------------------------
# 4. Google Gemini Live (`BidiGenerateContent`) End-to-End (Audio/Video/GUI)
# ---------------------------------------------------------------------------
def test_gemini_live_websocket_bridge_bidi_audio_video_and_gui(tmp_path):
    import websockets

    gem_port = _free_port()
    gem_received: list[dict[str, Any]] = []
    client_turns = {"n": 0}
    ready_holder: dict[str, bool] = {}
    stop_evt = threading.Event()

    async def _mock_gemini_live_handler(ws: Any) -> None:
        async for raw in ws:
            ev = json.loads(raw)
            gem_received.append(ev)
            if "setup" in ev:
                await ws.send(json.dumps({"setupComplete": {}}))
                await ws.send(
                    json.dumps(
                        {
                            "sessionResumptionUpdate": {
                                "newHandle": "gem_resume_token_001",
                                "resumable": True,
                            }
                        }
                    )
                )
            elif "clientContent" in ev:
                client_turns["n"] += 1
                if client_turns["n"] == 1:
                    await ws.send(
                        json.dumps(
                            {
                                "serverContent": {
                                    "modelTurn": {"parts": [{"text": "click 250 500 left\n"}]},
                                    "turnComplete": True,
                                }
                            }
                        )
                    )
                else:
                    await ws.send(
                        json.dumps(
                            {
                                "serverContent": {
                                    "modelTurn": {"parts": [{"text": 'say "Gemini Live 多步执行成功"\ndone "ok"\n'}]},
                                    "turnComplete": True,
                                }
                            }
                        )
                    )

    def _run_gem_server() -> None:
        async def _serve() -> None:
            ready_holder["ok"] = True
            async with websockets.serve(_mock_gemini_live_handler, "127.0.0.1", gem_port):
                while not stop_evt.is_set():
                    await asyncio.sleep(0.05)

        asyncio.run(_serve())

    t_srv = threading.Thread(target=_run_gem_server, daemon=True)
    t_srv.start()
    while "ok" not in ready_holder:
        time.sleep(0.02)

    try:
        cfg = AppConfig()
        cfg.context.runs_dir = str(tmp_path)
        cfg.llm.dialect = "gemini_live"
        cfg.llm.base_url = f"ws://127.0.0.1:{gem_port}/ws/BidiGenerateContent"
        cfg.llm.model = "gemini-4-live"
        cfg.llm.api_key_value = "AIzaLocalMockKey"

        rt = SkyDiveRuntime(cfg, asr=MockASR("unused"), history=HistoryStore(tmp_path, session_id="rt-gem"))
        app = create_app(runtime=rt)

        with TestClient(app) as client:
            with client.websocket_connect("/v1/session") as ws:
                ws.send_json(
                    {
                        "type": "session.create",
                        "data": {
                            "mode": "drive",
                            "capabilities": ["fresh_frame", "virtual_cursor"],
                            "displays": [{"id": 1, "width_pt": 800, "height_pt": 500, "scale": 1.0, "origin": [0, 0]}],
                        },
                    }
                )
                _ = ws.receive_json()
                _ = ws.receive_json()

                # Push screen frame + meta AND 24kHz audio chunk -> verify 16kHz audio + JPEG video forwarded to Gemini Live!
                ws.send_bytes(MEDIA_HEADER.pack(1, 0.05, 1) + _make_jpeg(800, 500))
                ws.send_json({"type": "media.frame.meta", "data": {"seq": 1, "display": 1, "width": 800, "height": 500, "change_ratio": 0.4}})
                ws.send_bytes(MEDIA_HEADER.pack(2, 0.10, 1) + np.zeros(2400, dtype=np.int16).tobytes())

                # Trigger 2-step GUI task
                ws.send_json({"type": "input.text.append", "data": {"text": "Click left pane"}})

                cmds_seen: list[str] = []
                gem_said = False
                for _ in range(45):
                    ev = ws.receive_json()
                    if ev["type"] == "computer.commands":
                        for c in ev["data"]["cmds"]:
                            cmds_seen.append(c["line"])
                            ws.send_json({"type": "computer.command.results", "data": {"results": [{"cmd_id": c["cmd_id"], "ok": True}]}})
                    elif ev["type"] == "media.frame.request":
                        ws.send_bytes(MEDIA_HEADER.pack(1, 0.3, 2) + _make_jpeg(800, 500, (90, 60, 40)))
                        ws.send_json({"type": "media.frame.result", "data": {"request_id": ev["data"]["request_id"], "ok": True, "seq": 2}})
                    elif ev["type"] == "say" and "Gemini Live 多步执行成功" in ev["data"]["text"]:
                        gem_said = True
                    elif ev["type"] == "task.outcome" and ev["data"]["outcome"] == "completed" and gem_said:
                        break

                # 250/1000 of 800 -> 200, 500/1000 of 500 -> 250 (`X` horizontal first, `Y` vertical second!)
                assert cmds_seen == ["click 200 250", 'done "ok"']
                assert gem_said is True

                # Verify setup, 16kHz resampled PCM audio, and JPEG video chunks reached Gemini Live server
                assert any("setup" in m and m["setup"]["model"] == "models/gemini-4-live" for m in gem_received)
                audio_msgs = [m for m in gem_received if "realtimeInput" in m and "audio" in m["realtimeInput"]]
                assert audio_msgs and audio_msgs[0]["realtimeInput"]["audio"]["mimeType"] == "audio/pcm;rate=16000"
                raw_16k = base64.b64decode(audio_msgs[0]["realtimeInput"]["audio"]["data"])
                # 2400 samples @ 24kHz (4800 bytes) -> 1600 samples @ 16kHz (3200 bytes)
                assert abs(len(raw_16k) - 3200) <= 4
                video_msgs = [m for m in gem_received if "realtimeInput" in m and "video" in m["realtimeInput"]]
                assert video_msgs and video_msgs[0]["realtimeInput"]["video"]["mimeType"] == "image/jpeg"
    finally:
        stop_evt.set()
        t_srv.join(timeout=2.0)


# ---------------------------------------------------------------------------
# 5. Virtual Agent Cursor Runtime Toggle & Windows Canvas Glide/Cleanup
# ---------------------------------------------------------------------------
class _OneClickLLM:
    def __init__(self) -> None:
        self.last_usage: dict[str, int] = {}
        self.last_ttft_ms = 8.0

    async def stream_fast_action(self, _messages):
        yield "click 500 500 left\n"
        yield 'done "ok"\n'

    async def reflect_low_thinking(self, _messages) -> LLMCallResult:
        return LLMCallResult(
            content=json.dumps({"task_completed": True, "should_continue": False, "next_action_plan": "", "reason": "ok", "confidence": 0.99}),
            elapsed_ms=5.0,
        )

    async def aclose(self) -> None:
        return None


def test_virtual_cursor_toggle_and_windows_overlay_cleanup(tmp_path):
    cfg = AppConfig()
    cfg.context.runs_dir = str(tmp_path)
    rt = SkyDiveRuntime(cfg, llm=_OneClickLLM(), asr=MockASR("hi"), history=HistoryStore(tmp_path, session_id="vcur"))
    app = create_app(runtime=rt)

    with TestClient(app) as client:
        assert client.get("/v1/config").json()["virtual_cursor"] is True

        with client.websocket_connect("/v1/session") as ws:
            ws.send_json(
                {
                    "type": "session.create",
                    "data": {
                        "mode": "drive",
                        "capabilities": ["virtual_cursor"],
                        "displays": [{"id": 1, "width_pt": 800, "height_pt": 500, "scale": 1.0, "origin": [0, 0]}],
                    },
                }
            )
            _ = ws.receive_json()
            _ = ws.receive_json()
            ws.send_bytes(MEDIA_HEADER.pack(1, 0.05, 1) + _make_jpeg(800, 500))

            # Enabled -> emits `cursor.move`
            ws.send_json({"type": "input.text.append", "data": {"text": "Click 1"}})
            saw_cursor_on = False
            for _ in range(30):
                ev = ws.receive_json()
                if ev["type"] == "cursor.move":
                    saw_cursor_on = True
                elif ev["type"] == "computer.commands":
                    for c in ev["data"]["cmds"]:
                        ws.send_json({"type": "computer.command.results", "data": {"results": [{"cmd_id": c["cmd_id"], "ok": True}]}})
                elif ev["type"] == "task.updated" and ev["data"]["state"] == "done":
                    break
            assert saw_cursor_on is True

            # Toggle OFF via `/v1/config` -> zero `cursor.move` events emitted
            r_off = client.post("/v1/config", json={"virtual_cursor": False})
            assert r_off.status_code == 200 and r_off.json()["virtual_cursor"] is False

            ws.send_json({"type": "input.text.append", "data": {"text": "Click 2"}})
            saw_cursor_off = False
            for _ in range(30):
                ev = ws.receive_json()
                if ev["type"] == "cursor.move":
                    saw_cursor_off = True
                elif ev["type"] == "computer.commands":
                    for c in ev["data"]["cmds"]:
                        ws.send_json({"type": "computer.command.results", "data": {"results": [{"cmd_id": c["cmd_id"], "ok": True}]}})
                elif ev["type"] == "task.updated" and ev["data"]["state"] == "done":
                    break
            assert saw_cursor_off is False

    # Windows client Virtual Agent Cursor smooth multi-frame glide + automatic TTL cleanup
    wc = MiniSkydiveWindowsClient("ws://127.0.0.1:8790/v1/session", tk_module=_HeadlessTkStub, virtual_cursor=True)
    start_pos = wc._cursor_pos
    wc.ui_queue.put(("cursor", (320, 200, "click")))
    wc._ui_tick()
    assert len(wc._cursor_item_ids) == 5
    mid_pos = wc._cursor_pos
    # First tick interpolates smoothly between initial position and (320, 200) rather than teleporting
    assert mid_pos != start_pos and mid_pos != (320.0, 200.0)
    for _ in range(15):
        wc._ui_tick()
    assert wc._cursor_pos == (320.0, 200.0)
    wc._cursor_expiry = time.monotonic() - 0.1
    wc._ui_tick()
    assert wc._cursor_item_ids == []
    wc._quit_app()


# === test_linux_capture_config.py ===
"""Issue #20 Req 1 follow-up: Linux client follows backend `/v1/config` capture settings."""
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from linux.miniskydive_linux import MiniSkydiveLinuxClient


class _FakeResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *_exc: Any) -> bool:
        return False


class _FakeOpener:
    def __init__(self, payload: dict[str, Any] | None = None, exc: Exception | None = None) -> None:
        self._payload = payload or {}
        self._exc = exc
        self.urls: list[str] = []

    def open(self, url: Any, timeout: float = 0.0) -> Any:
        self.urls.append(str(getattr(url, "full_url", url)))
        if self._exc is not None:
            raise self._exc
        return _FakeResponse(self._payload)


def _bare_client() -> MiniSkydiveLinuxClient:
    client = MiniSkydiveLinuxClient.__new__(MiniSkydiveLinuxClient)
    client.ws_url = "ws://127.0.0.1:8790/v1/session"
    client.max_edge = 1280
    client.jpeg_quality = 58
    return client


def test_linux_sync_capture_config_from_backend(monkeypatch: Any) -> None:
    opener = _FakeOpener({"capture": {"max_edge": 1920, "jpeg_quality": 82}})
    monkeypatch.setattr("linux.miniskydive_linux._NO_PROXY_OPENER", opener)
    client = _bare_client()

    client._sync_runtime_config_from_backend()

    assert client.max_edge == 1920
    assert client.jpeg_quality == 82
    assert opener.urls == ["http://127.0.0.1:8790/v1/config"]


def test_linux_sync_capture_config_clamps_and_tolerates_offline(monkeypatch: Any) -> None:
    client = _bare_client()

    monkeypatch.setattr(
        "linux.miniskydive_linux._NO_PROXY_OPENER",
        _FakeOpener({"capture": {"max_edge": 99999, "jpeg_quality": 10}}),
    )
    client._sync_runtime_config_from_backend()
    assert client.max_edge == 3840
    assert client.jpeg_quality == 30

    monkeypatch.setattr("linux.miniskydive_linux._NO_PROXY_OPENER", _FakeOpener(exc=OSError("offline")))
    client._sync_runtime_config_from_backend()
    assert client.max_edge == 3840
    assert client.jpeg_quality == 30


def test_linux_sync_capture_config_ignores_missing_section(monkeypatch: Any) -> None:
    monkeypatch.setattr("linux.miniskydive_linux._NO_PROXY_OPENER", _FakeOpener({"llm": {}}))
    client = _bare_client()

    client._sync_runtime_config_from_backend()

    assert client.max_edge == 1280
    assert client.jpeg_quality == 58


def test_linux_sync_runtime_config_applies_virtual_cursor(monkeypatch: Any) -> None:
    client = _bare_client()
    client.virtual_cursor_enabled = True
    monkeypatch.setattr("linux.miniskydive_linux._NO_PROXY_OPENER", _FakeOpener({"virtual_cursor": False}))

    client._sync_runtime_config_from_backend()

    assert client.virtual_cursor_enabled is False


# ---------------------------------------------------------------------------
# 6. Linux Client Parity (PR #8 Stop Semantics, PR #9 Frame Publisher, PR #10 Reconnect)
#    & Linux GlobalEscMonitor
# ---------------------------------------------------------------------------
def test_linux_offline_enter_keeps_input_without_queuing_it() -> None:
    client = MiniSkydiveLinuxClient(
        "ws://127.0.0.1:8790/v1/session",
        tk_module=_HeadlessLinuxTkStub,
        owns_backend=False,
    )
    try:
        client.entry.insert(0, "open browser")
        client._on_submit_text()
        assert client.entry.get() == "open browser"
        assert "disconnected" in client.caption_lbl.get().lower()
    finally:
        client._quit_app()


def test_linux_cross_thread_send_is_bound_to_its_original_connection_queue() -> None:
    client = MiniSkydiveLinuxClient(
        "ws://127.0.0.1:8790/v1/session",
        tk_module=_HeadlessLinuxTkStub,
        owns_backend=False,
    )
    try:
        async def _check() -> None:
            loop = asyncio.get_running_loop()
            client.net_loop = loop
            first_q: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
            second_q: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
            client.out_queue = first_q

            assert client._post_net("json", {"type": "input.text.append", "data": {"text": "old"}}) is True
            # Simulate reconnect swapping out_queue before the scheduled callback runs
            client.out_queue = second_q
            await asyncio.sleep(0)

            assert first_q.qsize() == 1
            assert second_q.qsize() == 0

            client.out_queue = None
            assert client._post_net("json", {"type": "input.text.append", "data": {"text": "drop"}}) is False

        asyncio.run(_check())
    finally:
        client._quit_app()


def test_linux_concurrent_frame_producers_send_distinct_paired_ids() -> None:
    from linux import miniskydive_linux as mod

    async def _check() -> None:
        first_binary = asyncio.Event()
        unblock = asyncio.Event()
        sent: list[Any] = []

        class _Socket:
            async def send(self, value: Any) -> None:
                sent.append(value)
                if len(sent) == 1:
                    first_binary.set()
                    await unblock.wait()

        pub = mod._FramePublisher(_Socket(), time.monotonic())
        streaming = ScreenFrame(jpeg_bytes=b"ordinary-image", width=4, height=4)
        requested = ScreenFrame(jpeg_bytes=b"requested-image", width=5, height=5)
        video_task = asyncio.create_task(pub.publish(streaming, "media.frame.meta", change_ratio=0.1))
        await first_binary.wait()
        fresh_task = asyncio.create_task(pub.publish(requested, "media.frame.result", request_id="r1", ok=True))
        await asyncio.sleep(0)
        assert len(sent) == 1
        unblock.set()
        await asyncio.gather(video_task, fresh_task)

        b1, meta, b2, result = sent
        assert mod.MEDIA_HEADER.unpack_from(b1)[2] == json.loads(meta)["data"]["seq"] == 1
        assert mod.MEDIA_HEADER.unpack_from(b2)[2] == json.loads(result)["data"]["seq"] == 2
        assert b1[mod.MEDIA_HEADER.size :] == streaming.jpeg_bytes
        assert b2[mod.MEDIA_HEADER.size :] == requested.jpeg_bytes
        assert pub.latest is not None and pub.latest.seq == 2

    asyncio.run(_check())


def test_linux_active_backend_phase_keeps_stop_visible() -> None:
    import queue as _q
    from threading import Event
    from unittest.mock import Mock

    for phase in ("Action", "Planning", "Tool", "Search", "Opening"):
        client = MiniSkydiveLinuxClient.__new__(MiniSkydiveLinuxClient)
        client.ui_queue = _q.Queue()
        client.state_lbl, client.dot_lbl, client.stop_btn = Mock(), Mock(), Mock()
        client.dpi_scale = 1.0
        client.entry = Mock()
        client.task_active = False
        client.stop_flag = Event()
        client.stop_flag.set()
        client._caption_expiry = 0.0
        client._cursor_visible = False

        client.ui_queue.put(("status", ("Working", phase)))
        client._ui_tick()
        client.state_lbl.configure.assert_called_with(text=phase.upper())
        client.stop_btn.pack.assert_called_once()
        assert client.task_active is True

        client.ui_queue.put(("status", ("Listening", None)))
        client._ui_tick()
        client.stop_btn.pack_forget.assert_called_once()
        assert client.task_active is False


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux evdev/X11 Esc monitor")
def test_linux_evdev_esc_monitor_detects_single_double_and_suppresses_synthetic(monkeypatch: Any) -> None:
    import os
    import struct
    from skydive_agent.actions import esc_monitor, linux_executor

    rfd, wfd = os.pipe()
    os.set_blocking(rfd, False)
    monkeypatch.setattr(esc_monitor, "_open_linux_evdev_keyboards", lambda: [rfd])
    monkeypatch.setattr(linux_executor, "_LAST_SYNTHETIC_ESC_AT", 0.0)

    def _ev(ev_type: int, code: int, value: int) -> bytes:
        return struct.pack(esc_monitor._LINUX_INPUT_EVENT_FMT, 0, 0, ev_type, code, value)

    async def _check() -> None:
        loop = asyncio.get_running_loop()
        events: list[bool] = []
        ev_flag = asyncio.Event()

        def _on_esc(is_double: bool) -> None:
            events.append(is_double)
            ev_flag.set()

        mon = esc_monitor.GlobalEscMonitor(loop, _on_esc, double_window_s=0.65)
        assert mon.start() is True
        assert mon.backend_name == "linux_evdev"
        try:
            # 1. Non-Esc key + Esc release + Esc repeat are ignored; physical Esc press fires single
            os.write(wfd, _ev(1, 30, 1) + _ev(1, 1, 0) + _ev(1, 1, 2) + _ev(1, 1, 1))
            await asyncio.wait_for(ev_flag.wait(), timeout=1.5)
            assert events == [False]

            # 2. Second physical Esc press within double_window_s fires double=True
            ev_flag.clear()
            os.write(wfd, _ev(1, 1, 1))
            await asyncio.wait_for(ev_flag.wait(), timeout=1.5)
            assert events == [False, True]

            # 3. Synthetic Esc from LinuxExecutor is suppressed
            linux_executor.note_synthetic_linux_esc()
            os.write(wfd, _ev(1, 1, 1))
            await asyncio.sleep(0.12)
            assert events == [False, True]
        finally:
            mon.stop()
            try:
                os.close(wfd)
            except OSError:
                pass

    asyncio.run(_check())


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux-only Esc monitor")
def test_linux_esc_monitor_handles_headless_without_display(monkeypatch: Any) -> None:
    from skydive_agent.actions import esc_monitor

    monkeypatch.setattr(esc_monitor, "_open_linux_evdev_keyboards", lambda: [])
    monkeypatch.delenv("DISPLAY", raising=False)

    async def _check() -> None:
        mon = esc_monitor.GlobalEscMonitor(asyncio.get_running_loop(), lambda _d: None)
        assert mon.start() is False
        mon.stop()

    asyncio.run(_check())


def test_macos_esc_monitor_uses_kcf_runloop_common_modes(monkeypatch: Any) -> None:
    import types
    from skydive_agent.actions import esc_monitor

    added_modes: list[object] = []
    stop_runloop = threading.Event()
    fake_quartz = types.SimpleNamespace(
        kCGEventTapDisabledByTimeout=1,
        kCGEventTapDisabledByUserInput=2,
        kCGEventKeyDown=10,
        kCGKeyboardEventKeycode=9,
        kCGEventSourceUserData=42,
        kCGSessionEventTap=0,
        kCGHeadInsertEventTap=0,
        kCGEventTapOptionListenOnly=1,
        kCFRunLoopCommonModes="kCFRunLoopCommonModes_sentinel",
        CGEventMaskBit=lambda x: 1 << x,
        CGEventTapCreate=lambda *_a: "tap_obj",
        CFMachPortCreateRunLoopSource=lambda *_a: "src_obj",
        CFRunLoopGetCurrent=lambda: "rl_obj",
        CFRunLoopAddSource=lambda _rl, _src, mode: added_modes.append(mode),
        CGEventTapEnable=lambda *_a: None,
        CFRunLoopRun=lambda: stop_runloop.wait(timeout=2.0),
        CFRunLoopStop=lambda _rl: stop_runloop.set(),
    )
    monkeypatch.setitem(sys.modules, "Quartz", fake_quartz)
    monkeypatch.setattr(esc_monitor.sys, "platform", "darwin")

    async def _check() -> None:
        mon = esc_monitor.GlobalEscMonitor(asyncio.get_running_loop(), lambda _d: None)
        try:
            assert mon.start() is True
            assert mon.backend_name == "macos_quartz"
            assert added_modes == ["kCFRunLoopCommonModes_sentinel"]
        finally:
            mon.stop()

    asyncio.run(_check())


def test_linux_session_request_cmd_suppresses_synthetic_esc_across_processes(monkeypatch: Any) -> None:
    from skydive_agent.actions import linux_executor
    from skydive_agent.api import skydive_session
    from skydive_agent.api.skydive_session import SkydiveAppSession

    assert SkydiveAppSession._command_line_presses_esc("press esc") is True
    assert SkydiveAppSession._command_line_presses_esc("press ctrl+escape") is True
    assert SkydiveAppSession._command_line_presses_esc("press cmd+l") is False
    assert SkydiveAppSession._command_line_presses_esc('type "escape"') is False

    monkeypatch.setattr(skydive_session.sys, "platform", "linux")
    monkeypatch.setattr(linux_executor, "_LAST_SYNTHETIC_ESC_AT", 0.0)
    monkeypatch.setattr(linux_executor, "_SYNTHETIC_ESC_INFLIGHT", 0)
    monkeypatch.setattr(linux_executor, "_SYNTHETIC_ESC_DEADLINE", 0.0)

    sess = object.__new__(SkydiveAppSession)
    sess._pending = {}
    observed_while_inflight: list[bool] = []

    async def _fake_emit(etype: str, **data: Any) -> None:
        assert etype == "computer.commands"
        observed_while_inflight.append(linux_executor.recent_synthetic_linux_esc(window_s=0.0))
        cid = data["cmds"][0]["cmd_id"]
        sess._resolve(cid, {"ok": True})

    sess.emit = _fake_emit  # type: ignore[method-assign]

    async def _check() -> None:
        assert linux_executor.recent_synthetic_linux_esc() is False
        # Non-Esc command does NOT suppress physical Esc
        await sess.request_cmd("c1", {"cmd_id": "c1", "line": "press cmd+l"})
        assert observed_while_inflight == [False]
        assert linux_executor.recent_synthetic_linux_esc() is False

        # Esc command suppresses Brain-side monitor while in-flight and during short tail window
        await sess.request_cmd("c2", {"cmd_id": "c2", "line": "press esc"})
        assert observed_while_inflight == [False, True]
        assert linux_executor._SYNTHETIC_ESC_INFLIGHT == 0
        assert linux_executor.recent_synthetic_linux_esc(window_s=0.25) is True

    asyncio.run(_check())


# ---------------------------------------------------------------------------
# 7. Linux HUD Ink Overlay (pen / marker / path / positioned label / ripple / clear)
# ---------------------------------------------------------------------------
def test_linux_ink_command_parsing_pen_marker_label_caption_and_clear() -> None:
    from linux.miniskydive_linux import _parse_ink_command

    pen = _parse_ink_command(
        {
            "shape": "pen",
            "color": "coral",
            "ttl_ms": 12000,
            "params": {"norm_points": [[0.1, 0.2], [0.5, 0.5]], "width": 6},
        },
        1920,
        1080,
    )
    assert pen == {
        "op": "stroke",
        "shape": "pen",
        "points": [[192.0, 216.0], [960.0, 540.0]],
        "color": "#FF685C",
        "width": 6.0,
        "alpha": 0.92,
        "ttl_s": 12.0,
    }

    marker = _parse_ink_command(
        {
            "shape": "marker",
            "color": "amber",
            "params": {"points": [[100, 100], [500, 100]], "frame_w": 1000, "frame_h": 500},
        },
        2000,
        1000,
    )
    assert marker is not None
    assert marker["op"] == "stroke"
    assert marker["shape"] == "marker"
    assert marker["color"] == "#FFB547"
    assert marker["alpha"] == 0.38
    assert marker["width"] == 22.0
    assert marker["points"] == [[200.0, 200.0], [1000.0, 200.0]]

    lbl = _parse_ink_command(
        {
            "shape": "label",
            "color": "#22D3EE",
            "params": {"nx": 0.25, "ny": 0.5, "text": "点这里", "bg": False},
        },
        1600,
        900,
    )
    assert lbl is not None
    assert lbl["op"] == "label"
    assert (lbl["x"], lbl["y"]) == (400, 450)
    assert lbl["text"] == "点这里"
    assert lbl["color"] == "#22D3EE"
    assert lbl["bg"] is False

    assert _parse_ink_command({"shape": "caption", "params": {"text": "底部字幕"}}, 1600, 900) == {
        "op": "caption",
        "text": "底部字幕",
        "ttl_ms": 10000,
    }
    assert _parse_ink_command({"shape": "clear", "params": {}}, 1600, 900) == {"op": "clear"}


def test_linux_client_dispatches_ink_strokes_positioned_labels_and_clear() -> None:
    client = MiniSkydiveLinuxClient(
        "ws://127.0.0.1:8790/v1/session",
        tk_module=_HeadlessLinuxTkStub,
        owns_backend=False,
    )
    try:
        # 1. With active overlay backend: strokes, labels, ripples, and clear are forwarded
        sent: list[dict[str, Any]] = []
        client._ink_overlay.send = lambda cmd: (sent.append(cmd) or True)  # type: ignore[method-assign]
        client.ui_queue.put(
            (
                "ink",
                {
                    "shape": "pen",
                    "color": "sky",
                    "params": {"norm_points": [[0.2, 0.2], [0.4, 0.4]]},
                },
            )
        )
        client.ui_queue.put(
            (
                "ink",
                {
                    "shape": "label",
                    "color": "emerald",
                    "params": {"nx": 0.5, "ny": 0.25, "text": "Save button"},
                },
            )
        )
        client.ui_queue.put(("ripple", (320, 240)))
        client._ui_tick()
        assert [c["op"] for c in sent] == ["stroke", "label", "ripple"]
        assert len(client._active_ink) == 2
        assert client.caption_lbl.get() == ""  # positioned label did not clobber bottom caption

        # Clear empties ink and notifies overlay
        client.ui_queue.put(("ink", {"shape": "clear", "params": {}}))
        client._ui_tick()
        assert sent[-1] == {"op": "clear"}
        assert client._active_ink == []

        # 2. Without GTK overlay backend: positioned label falls back to positioned Tk window
        client._ink_overlay.send = lambda _cmd: False  # type: ignore[method-assign]
        client.ui_queue.put(
            (
                "ink",
                {
                    "shape": "label",
                    "color": "rose",
                    "params": {"nx": 0.5, "ny": 0.5, "text": "Here"},
                },
            )
        )
        client._ui_tick()
        assert len(client._fallback_label_wins) == 1
        lw, _ = client._fallback_label_wins[0]
        assert str(lw.config_kwargs.get("geometry", "")).startswith("+")
        client._on_stop_clicked()
        assert client._fallback_label_wins == []
    finally:
        client._quit_app()


def test_linux_ink_overlay_lazy_process_roundtrip(tmp_path: Path, monkeypatch: Any) -> None:
    from linux.miniskydive_linux import _LinuxInkOverlay

    log_file = tmp_path / "ink_cmds.jsonl"
    helper = tmp_path / "fake_ink_helper.py"
    helper.write_text(
        "import sys\n"
        "sys.stdout.buffer.write(b'INK_OK\\n')\n"
        "sys.stdout.buffer.flush()\n"
        f"out = open({str(log_file)!r}, 'w', encoding='utf-8')\n"
        "for line in sys.stdin:\n"
        "    out.write(line)\n"
        "    out.flush()\n"
        "out.close()\n"
    )
    monkeypatch.setenv("DISPLAY", ":0")
    ov = _LinuxInkOverlay(origin_x=0, origin_y=0, width=1280, height=720, enabled=True, helper=helper)
    ov._find_gtk_python = lambda: sys.executable  # type: ignore[method-assign]
    try:
        # `clear` before any drawing must be a no-op and never spawn the helper process.
        assert ov.send({"op": "clear"}) is True
        assert ov._proc is None
        assert ov.send({"op": "stroke", "points": [[10, 10], [50, 50]], "color": "#FF685C"}) is True
        assert ov._proc is not None
        assert ov.send({"op": "clear"}) is True
    finally:
        ov.close()
    lines = [json.loads(x) for x in log_file.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert [x["op"] for x in lines] == ["stroke", "clear"]
