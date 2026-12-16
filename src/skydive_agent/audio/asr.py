"""Fast ASR clients: WebSocket streaming (Qwen3-ASR-1.7B), local HTTP OpenAI-compatible, and Mock."""
from __future__ import annotations

import asyncio
import io
import json
import time
import wave
from dataclasses import dataclass
from typing import Any, AsyncIterator, Callable, Protocol, runtime_checkable
from urllib.parse import urlencode

import httpx

from ..config import ASRConfig


def pcm_to_wav(pcm: bytes, rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


@dataclass(frozen=True)
class ASREvent:
    text: str
    is_final: bool = True
    elapsed_ms: float = 0.0


@runtime_checkable
class FastASR(Protocol):
    name: str

    async def transcribe(self, pcm: bytes, rate: int) -> ASREvent: ...


class HttpFastASR:
    def __init__(self, cfg: ASRConfig, *, http_client: httpx.AsyncClient | None = None):
        self.cfg = cfg
        self.name = f"http:{cfg.model}"
        self._owns = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(cfg.timeout_s, connect=5.0))

    async def transcribe(self, pcm: bytes, rate: int) -> ASREvent:
        t0 = time.perf_counter()
        headers = {}
        if key := self.cfg.api_key():
            headers["Authorization"] = f"Bearer {key}"
        data: dict[str, str] = {"model": self.cfg.model}
        if self.cfg.language:
            data["language"] = self.cfg.language
        resp = await self._client.post(
            self.cfg.endpoint,
            headers=headers,
            data=data,
            files={"file": ("utterance.wav", pcm_to_wav(pcm, rate), "audio/wav")},
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if resp.status_code >= 400:
            raise RuntimeError(f"ASR HTTP {resp.status_code}: {resp.text[:200]}")
        try:
            payload = resp.json()
            text = str(payload.get("text") or "").strip() if isinstance(payload, dict) else str(payload).strip()
        except Exception:
            text = resp.text.strip()
        return ASREvent(text=text, is_final=True, elapsed_ms=elapsed_ms)

    async def aclose(self) -> None:
        if self._owns:
            await self._client.aclose()


async def _ws_connect(url: str, headers: dict[str, str]):
    import websockets

    return await websockets.connect(url, additional_headers=headers or None, open_timeout=10.0)


class WebSocketStreamingASR:
    def __init__(self, cfg: ASRConfig, *, connect: Callable[[str, dict[str, str]], Any] = _ws_connect):
        self.cfg = cfg
        self.name = f"ws:{cfg.model}"
        self._connect = connect

    def _ws_url(self, rate: int) -> str:
        url = self.cfg.endpoint
        if url.startswith("http://"):
            url = "ws://" + url[len("http://") :]
        elif url.startswith("https://"):
            url = "wss://" + url[len("https://") :]
        qs = urlencode({"model": self.cfg.model, "sample_rate": rate, "language": self.cfg.language})
        return f"{url}{'&' if '?' in url else '?'}{qs}"

    async def stream_utterance(self, pcm_chunks: AsyncIterator[bytes], rate: int) -> AsyncIterator[ASREvent]:
        t0 = time.perf_counter()
        headers = {"Authorization": f"Bearer {k}"} if (k := self.cfg.api_key()) else {}
        ws = await self._connect(self._ws_url(rate), headers)

        async def sender() -> None:
            async for chunk in pcm_chunks:
                if chunk:
                    await ws.send(chunk)
            await ws.send(json.dumps({"type": "eof"}))

        send_task = asyncio.create_task(sender())
        try:
            async for raw in ws:
                if isinstance(raw, bytes):
                    continue
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                text = (msg.get("final") or msg.get("text") or msg.get("transcript") or msg.get("partial") or "").strip()
                if not text:
                    continue
                is_final = bool(msg.get("is_final") or msg.get("final") or msg.get("type") == "final")
                yield ASREvent(text=text, is_final=is_final, elapsed_ms=(time.perf_counter() - t0) * 1000.0)
            await send_task
        finally:
            if not send_task.done():
                send_task.cancel()
                await asyncio.gather(send_task, return_exceptions=True)
            await ws.close()

    async def transcribe(self, pcm: bytes, rate: int) -> ASREvent:
        t0 = time.perf_counter()

        async def one_shot() -> AsyncIterator[bytes]:
            step = max(2, int(rate * 0.1) * 2)
            for i in range(0, len(pcm), step):
                yield pcm[i : i + step]

        finals: list[str] = []
        last_partial = ""
        async for ev in self.stream_utterance(one_shot(), rate):
            if ev.is_final:
                finals.append(ev.text)
                last_partial = ""
            else:
                last_partial = ev.text
        text = " ".join([*finals, *([last_partial] if last_partial else [])]).strip()
        return ASREvent(text=text, is_final=True, elapsed_ms=(time.perf_counter() - t0) * 1000.0)


class MockASR:
    def __init__(self, text: str = "Open the browser and search"):
        self.text = text
        self.name = "mock"
        self.calls = 0

    async def transcribe(self, pcm: bytes, rate: int) -> ASREvent:
        self.calls += 1
        return ASREvent(text=self.text, is_final=True, elapsed_ms=1.0)


def make_asr(cfg: ASRConfig) -> FastASR:
    mode = cfg.mode.strip().lower()
    if mode == "ws":
        return WebSocketStreamingASR(cfg)
    if mode == "http":
        return HttpFastASR(cfg)
    if mode == "mock":
        return MockASR()
    raise ValueError(f"unknown ASR mode: {cfg.mode!r}")
