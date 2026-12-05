"""LLM 连接器：OpenAI 兼容协议。

llama-server / Strata / vLLM / OpenWebUI / 任何云端 API 都走这一套，
换模型只改 config 里的 base_url 与 model。
"""
from __future__ import annotations

import json
import re
from typing import Any

import httpx

from .base import BaseConnector


def chat_url(base_url: str) -> str:
    """与创作台/画布一致：base_url 没写 /v1 就自动补，兼容 /v1、/v1/chat/completions 三种写法。"""
    s = str(base_url or "").strip().rstrip("/")
    if not s:
        return s
    if re.search(r"/v1/chat/completions$", s, re.I):
        return s
    if re.search(r"/chat/completions$", s, re.I):
        return re.sub(r"/chat/completions$", "/v1/chat/completions", s, flags=re.I)
    return s + "/v1/chat/completions"


def _extract_json(text: str) -> dict | None:
    """从模型输出里尽量捞出一个 JSON 对象（本地小模型经常带解释文字或```json 围栏）。"""
    if not text:
        return None
    text = text.strip()
    # 去代码围栏
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fenced:
        text = fenced.group(1).strip()
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except Exception:
        pass
    # 括号配对兜底
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                try:
                    obj = json.loads(text[start : i + 1])
                    return obj if isinstance(obj, dict) else None
                except Exception:
                    return None
    return None


class LLMClient(BaseConnector):
    name = "llm"

    def __init__(self, cfg, *, mock: bool = False, pool=None):
        super().__init__(cfg, mock=mock, pool=pool)
        self._client = httpx.AsyncClient(timeout=float(cfg.timeout or 120))

    async def close(self) -> None:
        await self._client.aclose()

    async def chat(
        self,
        messages: list[dict],
        *,
        temperature: float = 0.7,
        max_tokens: int = 3000,
        mock_text: str = "[mock] 你好，我是离线占位回复。",
    ) -> str:
        if self.mock:
            return mock_text
        url = chat_url(self.cfg.base_url)
        headers = {"Content-Type": "application/json"}
        if self.cfg.api_key:
            headers["Authorization"] = f"Bearer {self.cfg.api_key}"
        payload = {
            "model": self.cfg.model or "local-model",
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        async with self.pool.acquire("gpu") if self.pool else _null():
            r = await self._client.post(url, json=payload, headers=headers)
        if r.status_code in (401, 403):
            raise RuntimeError(
                "LLM 鉴权失败（HTTP %s）：请在大屏「基座后台 → 连接器 → 文本模型 LLM → 密钥」"
                "填入 Strata 的 API Key 并保存；地址与模型名保持默认即可，不要改。"
                % r.status_code)
        r.raise_for_status()
        data = r.json()
        return data["choices"][0]["message"].get("content") or ""

    async def chat_json(
        self,
        messages: list[dict],
        *,
        example: dict,
        temperature: float = 0.4,
        max_tokens: int = 4000,
        repair_attempts: int = 2,
    ) -> dict:
        """要求模型输出严格 JSON。解析失败会自动追加一次修复提示。

        mock 模式下直接返回 example（保证离线也能跑通整条链路）。
        """
        if self.mock:
            return json.loads(json.dumps(example))

        msgs = list(messages) + [
            {
                "role": "system",
                "content": "只输出一个合法 JSON 对象，不要任何解释文字、不要 markdown 代码块。",
            }
        ]
        last = ""
        for _ in range(repair_attempts + 1):
            last = await self.chat(msgs, temperature=temperature, max_tokens=max_tokens)
            obj = _extract_json(last)
            if obj is not None:
                return obj
            msgs = msgs + [
                {"role": "assistant", "content": last[:2000]},
                {
                    "role": "user",
                    "content": "上面的输出不是合法 JSON。请只重新输出 JSON 对象本身，结构参考：" + json.dumps(example, ensure_ascii=False),
                },
            ]
        raise ValueError(f"LLM 未返回合法 JSON，最后输出片段：{last[:300]}")


class _null:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *a):
        return False
