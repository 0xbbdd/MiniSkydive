"""A slow UI must not stall dispatch of replaceable runtime progress."""

import asyncio
import json

import pytest

from skydive_agent.agent.runtime import SkyDiveRuntime
from skydive_agent.api.skydive_session import SkydiveAppSession
from skydive_agent.audio.asr import MockASR
from skydive_agent.config import AgentConfig, AppConfig, VADConfig


class SlowSocket:
    def __init__(self):
        self.sending = asyncio.Event()
        self.release = asyncio.Event()
        self.sent = []

    async def send_text(self, payload):
        if not self.sending.is_set():
            self.sending.set()
            await self.release.wait()
        self.sent.append(json.loads(payload))


def make_session(tmp_path, ws):
    cfg = AppConfig(vad=VADConfig(backend="energy"), agent=AgentConfig(dry_run=True))
    cfg.context.runs_dir = str(tmp_path)
    return SkydiveAppSession(ws, SkyDiveRuntime(cfg, llm=object(), asr=MockASR()))


def test_progress_coalesces_without_blocking_other_runtime_observers(tmp_path):
    async def check():
        ws = SlowSocket()
        session = make_session(tmp_path, ws)
        observed = []
        session.runtime.on_event(lambda ev: observed.append(ev.type))
        async with asyncio.timeout(3):
            await session.runtime._emit("action.emit", verb="click")
            await ws.sending.wait()
            for _ in range(50):
                await session.runtime._emit("reflection.started")
                await session.runtime._emit("history.recalling")
            assert len(observed) == 101
            assert not ws.sent
            ws.release.set()
            await session._progress_task
        assert [msg["data"]["detail"] for msg in ws.sent] == ["Action", "Search"]

    asyncio.run(check())


def test_verification_reply_survives_progress_coalescing(tmp_path):
    async def check():
        ws = SlowSocket()
        session = make_session(tmp_path, ws)
        async with asyncio.timeout(3):
            await session.runtime._emit("action.emit", verb="click")
            await ws.sending.wait()
            await session.runtime._emit("reflection.started")
            await session.runtime._emit("history.recalling")
            await session.runtime._emit("assistant.reply", source="fast", text="Already spoken")
            ws.release.set()
            await session.runtime._emit("assistant.reply", source="verification", text="Please confirm")
            await session._progress_task

        assert [(msg["type"], msg["data"]) for msg in ws.sent] == [
            ("computer.label.updated", {"label": "Working", "detail": "Action"}),
            ("say", {"text": "Please confirm"}),
            ("computer.label.updated", {"label": "Working", "detail": "Search"}),
        ]

    asyncio.run(check())


@pytest.mark.parametrize("kind", ["task.completed", "task.stopped", "error"])
def test_terminal_events_keep_order_and_supersede_pending_progress(tmp_path, kind):
    async def check():
        ws = SlowSocket()
        session = make_session(tmp_path, ws)
        session._active_task_id = "1"
        session._tasks["1"] = {"task_id": "1", "state": "active", "notes": []}
        async with asyncio.timeout(3):
            await session.runtime._emit("reflection.started")
            await ws.sending.wait()
            await session.runtime._emit("history.recalling")
            terminal = asyncio.create_task(session.runtime._emit(kind, goal="test"))
            await asyncio.sleep(0)
            ws.release.set()
            await terminal
        types = [msg["type"] for msg in ws.sent]
        assert types == [
            "computer.label.updated",
            *(["error"] if kind == "error" else []),
            "task.updated",
            "task.outcome",
            "computer.label.updated",
        ]
        assert ws.sent[-1]["data"] == {"label": "Listening"}

    asyncio.run(check())


def test_pause_supersedes_unsent_progress(tmp_path):
    async def check():
        ws = SlowSocket()
        session = make_session(tmp_path, ws)
        ws.release.set()
        await session.runtime._emit("reflection.started")
        await session.set_label("Paused")
        await session._progress_task
        assert [msg["data"] for msg in ws.sent] == [{"label": "Paused"}]

    asyncio.run(check())


def test_disconnect_cancels_blocked_progress_sender(tmp_path):
    class DisconnectingSocket(SlowSocket):
        async def accept(self):
            pass

        async def receive(self):
            await self.sending.wait()
            return {"type": "websocket.disconnect"}

    async def check():
        ws = DisconnectingSocket()
        session = make_session(tmp_path, ws)
        async with asyncio.timeout(3):
            await session.runtime._emit("reflection.started")
            await session.run()
        await session.runtime._emit("assistant.reply", source="verification", text="Too late")
        await session.runtime._emit("reflection.started")
        assert not ws.sent
        assert not session._send_lock.locked()
        assert session._progress_task is None or session._progress_task.done()

    asyncio.run(check())
