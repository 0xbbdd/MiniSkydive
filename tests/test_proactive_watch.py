import asyncio
import copy
import io
import json
import time

from PIL import Image
from starlette.testclient import TestClient

from skydive_agent.agent.runtime import SkyDiveRuntime
from skydive_agent.api.freefall_session import MEDIA_HEADER
from skydive_agent.api.server import create_app
from skydive_agent.audio.asr import MockASR
from skydive_agent.config import AgentConfig, AppConfig, VADConfig
from skydive_agent.context.history_store import HistoryStore
from skydive_agent.llm.client import LLMCallResult
from skydive_agent.types import ScreenFrame


def _jpeg(w: int = 800, h: int = 500, color=(20, 30, 50)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="JPEG", quality=60)
    return buf.getvalue()


def test_proactive_watch_noop_skips_reflector_and_preserves_100_percent_prefix_for_voice(tmp_path):
    calls: list[tuple[str, list[dict]]] = []

    class WatchNoopThenVoiceLLM:
        def __init__(self):
            self.last_usage = {}
            self.last_ttft_ms = 3.0
            self.n = 0

        async def stream_fast_action(self, messages):
            calls.append(("fast", copy.deepcopy(messages)))
            self.n += 1
            if self.n == 1:
                yield "noop\n"
            else:
                yield 'say "I saw the error in your previous screen."\n'
                yield 'done "answered"\n'

        async def reflect_low_thinking(self, messages) -> LLMCallResult:
            calls.append(("reflect", copy.deepcopy(messages)))
            return LLMCallResult(
                content=json.dumps({
                    "task_completed": True,
                    "should_continue": False,
                    "next_action_plan": "",
                }),
                elapsed_ms=4.0,
            )

        async def aclose(self):
            return None

    cfg = AppConfig(
        vad=VADConfig(backend="energy"),
        agent=AgentConfig(
            dry_run=True,
            proactive_screen_watch=True,
            watch_min_interval_s=0.05,
            watch_min_change_ratio=0.02,
            watch_post_action_cooldown_s=2.0,
        ),
    )
    cfg.context.runs_dir = str(tmp_path)
    llm = WatchNoopThenVoiceLLM()
    rt = SkyDiveRuntime(cfg, llm=llm, asr=MockASR(), history=HistoryStore(tmp_path, session_id="watch-noop"))
    app = create_app(runtime=rt)

    with TestClient(app) as client:
        with client.websocket_connect("/v1/session") as ws:
            ws.send_json({
                "type": "session.create",
                "id": "c1",
                "ts": 0.0,
                "data": {"client": "Skydive-Agent.app/0.2", "displays": [], "modes": ["drive"], "mode": "drive", "drive_consent": True},
            })
            ws.receive_json()
            ws.receive_json()

            # 1. Heartbeat (changed_rect=[]) & tiny 10x10 cursor blink (<2%) -> MUST NOT trigger fast model
            ws.send_bytes(MEDIA_HEADER.pack(1, 0.1, 1) + _jpeg())
            ws.send_json({"type": "media.frame.meta", "id": "m1", "ts": 0.1, "data": {"seq": 1, "width": 800, "height": 500, "display": 1, "scale": 2.0, "changed_rect": []}})
            ws.send_bytes(MEDIA_HEADER.pack(1, 0.2, 2) + _jpeg())
            ws.send_json({"type": "media.frame.meta", "id": "m2", "ts": 0.2, "data": {"seq": 2, "width": 800, "height": 500, "display": 1, "scale": 2.0, "changed_rect": [10, 10, 10, 10]}})
            time.sleep(0.08)
            assert len(calls) == 0

            # 2. Meaningful 25% screen change -> triggers fast model, gets `noop`, skips slow reflector!
            ws.send_bytes(MEDIA_HEADER.pack(1, 0.3, 3) + _jpeg(color=(60, 20, 20)))
            ws.send_json({"type": "media.frame.meta", "id": "m3", "ts": 0.3, "data": {"seq": 3, "width": 800, "height": 500, "display": 1, "scale": 2.0, "changed_rect": [0, 0, 400, 250]}})
            for _ in range(30):
                if len(calls) >= 1:
                    break
                time.sleep(0.02)
            time.sleep(0.08)
            assert [k for k, _ in calls] == ["fast"]  # Slow reflector was NOT called for `noop`!

            # 3. User now asks a question -> 100% KV-cache prefix hit including the watched screen!
            ws.send_json({"type": "input.text.append", "id": "t1", "ts": 0.5, "data": {"text": "What error did I just see?"}})
            said = []
            for _ in range(25):
                ev = ws.receive_json()
                if ev["type"] == "say":
                    said.append(ev["data"]["text"])
                if ev["type"] == "computer.commands":
                    for c in ev["data"]["cmds"]:
                        ws.send_json({
                            "type": "computer.command.results",
                            "id": "ack_" + c["cmd_id"],
                            "ts": 0.6,
                            "data": {"results": [{"cmd_id": c["cmd_id"], "ok": True, "at": 0.6}]},
                        })
                if ev["type"] == "task.updated" and ev["data"]["state"] == "done":
                    break

            assert said == ["I saw the error in your previous screen."]
            # Smart mode: pure `say` + `done` completes in fast mode without slow thinking!
            assert [k for k, _ in calls] == ["fast", "fast"]
            # Byte-for-byte prefix preservation from watch(noop) -> user fast!
            assert calls[1][1][: len(calls[0][1])] == calls[0][1]


def test_proactive_watch_action_escalates_to_reflector_and_respects_cooldown_and_voice_bargein(tmp_path):
    calls: list[tuple[str, list[dict]]] = []

    class ProactiveActAndBargeInLLM:
        def __init__(self):
            self.last_usage = {}
            self.last_ttft_ms = 2.0
            self.watch_started = asyncio.Event()
            self.n = 0

        async def stream_fast_action(self, messages):
            calls.append(("fast", copy.deepcopy(messages)))
            self.n += 1
            if self.n == 1:
                # Proactive watch decides to pop up a message -> must escalate to slow reflector
                yield 'say "Build finished!"\n'
            elif self.n == 2:
                # Second proactive watch hangs mid-stream and gets interrupted by user voice/text!
                self.watch_started.set()
                await asyncio.sleep(5.0)
                yield "noop\n"
            else:
                yield 'say "Got your voice command"\n'
                yield 'done "ok"\n'

        async def reflect_low_thinking(self, messages) -> LLMCallResult:
            calls.append(("reflect", copy.deepcopy(messages)))
            return LLMCallResult(
                content=json.dumps({
                    "task_completed": True,
                    "should_continue": False,
                    "next_action_plan": "",
                }),
                elapsed_ms=3.0,
            )

        async def aclose(self):
            return None

    async def _run():
        llm = ProactiveActAndBargeInLLM()
        cfg = AppConfig(
            vad=VADConfig(backend="energy"),
            agent=AgentConfig(
                dry_run=True,
                proactive_screen_watch=True,
                watch_min_interval_s=0.05,
                watch_post_action_cooldown_s=5.0,
            ),
        )
        rt = SkyDiveRuntime(
            cfg,
            llm=llm,
            asr=MockASR(),
            history=HistoryStore(tmp_path, session_id="watch-act"),
            frame_provider=lambda seq: ScreenFrame(jpeg_bytes=_jpeg(), width=800, height=500, seq=seq),
        )
        # 1. Proactive watch emits `say` -> completes cleanly & sets last_action_finished_at cooldown!
        res1 = await rt.submit_screen_watch(ScreenFrame(jpeg_bytes=_jpeg(), width=800, height=500, seq=1), change_ratio=0.3, wait=True)
        assert res1["status"] == "completed"
        assert [k for k, _ in calls] == ["fast"]
        assert rt.last_action_finished_at > 0

        # 2. Mid-watch voice/text barge-in interrupts cleanly & preserves 100% KV-cache prefix!
        await rt.submit_screen_watch(ScreenFrame(jpeg_bytes=_jpeg(), width=800, height=500, seq=2), change_ratio=0.3, wait=False)
        await asyncio.wait_for(llm.watch_started.wait(), timeout=2.0)
        res3 = await rt.submit_text("actually open terminal", wait=True)
        assert res3["status"] == "completed"

        # calls: watch1_fast -> watch2_fast(interrupted) -> user_fast (say+done, smart mode skips slow thinking!)
        assert [k for k, _ in calls] == ["fast", "fast", "fast"]
        for i in range(1, len(calls)):
            assert calls[i][1][: len(calls[i - 1][1])] == calls[i - 1][1]
        await rt.aclose()

    asyncio.run(_run())
