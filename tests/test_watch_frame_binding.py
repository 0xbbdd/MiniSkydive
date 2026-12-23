import asyncio
from io import BytesIO
import json
from unittest.mock import AsyncMock

from PIL import Image

from skydive_agent.agent.runtime import SkyDiveRuntime
from skydive_agent.api.skydive_session import MEDIA_HEADER, SkydiveAppSession
from skydive_agent.audio.asr import MockASR
from skydive_agent.config import AgentConfig, AppConfig, VADConfig


def test_watch_metadata_resolves_its_frame_not_the_latest_frame(tmp_path):
    def packet(seq, color):
        buffer = BytesIO()
        Image.new("RGB", (8, 8), color=color).save(buffer, format="JPEG")
        jpeg = buffer.getvalue()
        return MEDIA_HEADER.pack(1, 0.1, seq) + jpeg, jpeg

    async def check():
        cfg = AppConfig(vad=VADConfig(backend="energy"), agent=AgentConfig(dry_run=True, device_target="windows"))
        cfg.context.runs_dir = str(tmp_path)
        session = SkydiveAppSession(None, SkyDiveRuntime(cfg, llm=object(), asr=MockASR()))
        session._maybe_trigger_screen_watch = AsyncMock()
        packet_1, jpeg_1 = packet(1, "black")
        packet_2, jpeg_2 = packet(2, "red")
        await session.handle_binary(packet_1)
        await session.handle_binary(packet_2)
        assert session.latest_app_frame.jpeg_bytes == jpeg_2
        d = {"seq": 1, "change_ratio": 0.25}
        await session.handle_json(json.dumps({"type": "media.frame.meta", "data": d}))
        args, kwargs = session._maybe_trigger_screen_watch.call_args
        assert args == (d,)
        assert kwargs["frame_override"].jpeg_bytes == jpeg_1
        await session.handle_json(json.dumps({"type": "media.frame.meta", "data": {"seq": 999}}))
        assert session._maybe_trigger_screen_watch.await_count == 1

    asyncio.run(check())
