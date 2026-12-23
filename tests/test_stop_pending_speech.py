import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from skydive_agent.agent.runtime import SkyDiveRuntime
from skydive_agent.api.skydive_session import SkydiveAppSession
from skydive_agent.config import AgentConfig, AppConfig, VADConfig


@pytest.mark.parametrize("asr_has_started", [True, False])
def test_stop_invalidates_queued_and_inflight_utterances(tmp_path, asr_has_started):
    async def check():
        entered = asyncio.Event()

        class SlowASR:
            async def transcribe(self, *_args):
                entered.set()
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    # Simulate an ASR backend returning after cancellation.
                    return SimpleNamespace(text="synthetic request", elapsed_ms=10.0)

        cfg = AppConfig(vad=VADConfig(backend="energy"), agent=AgentConfig(dry_run=True))
        cfg.context.runs_dir = str(tmp_path)
        store = SkyDiveRuntime(cfg, llm=object(), asr=SlowASR())
        session = SkydiveAppSession(None, store)
        session._start_task = AsyncMock()
        session.emit = AsyncMock()
        session._ptt_audio.extend(b"queued")
        session._spawn_asr_job(b"synthetic pcm")
        task, = session._asr_tasks
        if asr_has_started:
            await entered.wait()
        await session.handle_json(json.dumps({"type": "computer.input.nack", "data": {"scope": "user"}}))
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=0.5)
        session._start_task.assert_not_awaited()
        assert not session._ptt_audio
        assert session._asr_in_flight == 0
        assert not session._asr_tasks
        assert session.live_on  # Stop doesn't mute subsequent new requests.

    asyncio.run(check())
