"""TTS 连接器：OpenAI 兼容 /v1/audio/speech。

Piper http 服务、AllTalk、各类本地 TTS 都支持这个协议，换引擎只改 base_url + voice。
"""
from __future__ import annotations

import struct
from pathlib import Path

import httpx

from .base import BaseConnector


def _silent_wav(path: Path, seconds: float = 0.6, rate: int = 22050) -> None:
    frames = int(rate * seconds)
    data = b"\x00\x00" * frames
    with open(path, "wb") as f:
        f.write(b"RIFF")
        f.write(struct.pack("<I", 36 + len(data)))
        f.write(b"WAVEfmt ")
        f.write(struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16))
        f.write(b"data")
        f.write(struct.pack("<I", len(data)))
        f.write(data)


class TTSClient(BaseConnector):
    name = "tts"

    def __init__(self, cfg, *, mock: bool = False, pool=None):
        super().__init__(cfg, mock=mock, pool=pool)
        self._client = httpx.AsyncClient(timeout=float(cfg.timeout or 120))

    async def close(self) -> None:
        await self._client.aclose()

    async def synth(self, text: str, out_path: Path, *, voice: str | None = None) -> dict:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        text = (text or "").strip()
        if not text:
            return {"path": "", "skipped": True}

        if self.mock:
            _silent_wav(out_path)
            return {"path": str(out_path), "voice": "mock", "chars": len(text)}

        base = self.cfg.base_url.rstrip("/")
        payload = {
            "model": self.cfg.model or "tts",
            "voice": voice or self.cfg.voice or "default",
            "input": text,
            "response_format": "wav",
        }
        async with self.pool.acquire("cpu") if self.pool else _null():
            r = await self._client.post(f"{base}/v1/audio/speech", json=payload)
        r.raise_for_status()
        out_path.write_bytes(r.content)
        return {"path": str(out_path), "voice": payload["voice"], "chars": len(text)}


class _null:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *a):
        return False
