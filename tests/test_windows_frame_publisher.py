import asyncio
import importlib.util
import json
import time
from pathlib import Path

from skydive_agent.types import ScreenFrame


def test_concurrent_frame_producers_send_distinct_paired_ids():
    path = Path(__file__).resolve().parents[1] / "windows" / "miniskydive_win.py"
    spec = importlib.util.spec_from_file_location("miniskydive_win_frames", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    async def check():
        first_binary = asyncio.Event()
        unblock = asyncio.Event()
        sent = []

        class Socket:
            async def send(self, value):
                sent.append(value)
                if len(sent) == 1:
                    first_binary.set()
                    await unblock.wait()

        pub = module._FramePublisher(Socket(), time.monotonic())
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
        assert module.MEDIA_HEADER.unpack_from(b1)[2] == json.loads(meta)["data"]["seq"] == 1
        assert module.MEDIA_HEADER.unpack_from(b2)[2] == json.loads(result)["data"]["seq"] == 2
        assert b1[module.MEDIA_HEADER.size:] == streaming.jpeg_bytes
        assert b2[module.MEDIA_HEADER.size:] == requested.jpeg_bytes
        assert pub.latest.seq == 2

    asyncio.run(check())
