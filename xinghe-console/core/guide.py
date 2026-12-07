"""初始化引导助手：探测 / 解析描述 / 修复指引。

平台算力只在这里被使用，且只服务引导，绝不参与正文生产。
- probe() 纯 HTTP，不需要 LLM：探端口、读版本、分类错误。
- parse_description() / fix_hint() 才调平台 LLM，且必须经过 GuideAccess 准入。
- bootstrap 图把这四步串成独立小图，不塞进主流水线。
"""
from __future__ import annotations

import time
from typing import Any

import httpx

from .config import Config
from .guide_secrets import GuideSecrets
from .platform_access import GuideAccess

# 每种服务：探测路径 + 版本字段路径。端口通但鉴权/版本不匹配归为 D 类。
PROBES: dict[str, dict[str, Any]] = {
    "llm": {
        "label": "大语言模型 / Strata / llama-server",
        "paths": ["/v1/models", "/models"],
        "version_keys": ["data.0.id", "models.0.id"],
    },
    "comfy": {
        "label": "ComfyUI",
        "paths": ["/system_stats"],
        "version_keys": ["system.comfyui_version", "system.version"],
    },
    "tts": {
        "label": "配音服务 / Piper",
        "paths": ["/health"],
        "version_keys": [],
    },
}


def _dig(obj: Any, dotted: str) -> str:
    cur = obj
    for part in dotted.split("."):
        if isinstance(cur, list):
            if not part.isdigit() or int(part) >= len(cur):
                return ""
            cur = cur[int(part)]
        elif isinstance(cur, dict):
            cur = cur.get(part, "")
        else:
            return ""
    return str(cur) if cur is not None else ""


def classify(status: int | None, exc: str) -> str:
    """错误分类：C=连不上，D=连上了但鉴权/版本不对。"""
    if exc:
        low = exc.lower()
        if any(x in low for x in ("timed out", "timeout", "refused", "unreachable", "name resolution")):
            return "C_unreachable"
        return "C_other"
    if status is None:
        return "C_unreachable"
    if status in (401, 403):
        return "D_auth"
    if status == 404:
        return "D_path"
    if status >= 500:
        return "D_server"
    if status < 400:
        return "A_ok"
    return "D_other"


async def probe(base_url: str, kind: str, *, api_key: str = "", timeout: float = 6.0) -> dict:
    """纯 HTTP 探测，不用 LLM。返回分类、状态、版本、延迟。"""
    base = (base_url or "").strip().rstrip("/")
    spec = PROBES.get(kind)
    out: dict[str, Any] = {
        "kind": kind, "label": (spec or {}).get("label", kind),
        "base_url": base, "class": "C_unreachable",
        "status": None, "version": "", "ms": 0, "detail": "",
    }
    if not spec:
        out["class"] = "D_other"
        out["detail"] = "未知的服务类型"
        return out
    if not base:
        out["detail"] = "未填写地址"
        return out

    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    t0 = time.time()
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        last_exc = ""
        for path in spec["paths"]:
            try:
                r = await client.get(base + path, headers=headers)
                out["status"] = r.status_code
                out["class"] = classify(r.status_code, "")
                if r.status_code < 400:
                    try:
                        data = r.json()
                        for key in spec["version_keys"]:
                            v = _dig(data, key)
                            if v:
                                out["version"] = v[:120]
                                break
                    except Exception:
                        pass
                    out["detail"] = "在线"
                else:
                    out["detail"] = f"HTTP {r.status_code}"
                break
            except Exception as e:
                last_exc = f"{type(e).__name__}: {e}"
        else:
            out["class"] = classify(None, last_exc)
            out["detail"] = last_exc[:160]
    out["ms"] = int((time.time() - t0) * 1000)
    return out


class GuideAssistant:
    def __init__(self, cfg: Config, secrets: GuideSecrets, access: GuideAccess):
        self.cfg = cfg
        self.secrets = secrets
        self.access = access

    def available(self) -> bool:
        return bool(self.secrets.load().get("base_url"))

    async def _llm(self, system: str, user: str, tenant_id: str) -> str:
        ok, msg = self.access.may_guide(tenant_id)
        if not ok:
            raise RuntimeError(msg)
        secret = self.secrets.load()
        if not secret.get("base_url"):
            raise RuntimeError("引导助手暂不可用，请先完成算力配置")
        base = secret["base_url"].rstrip("/")
        if not base.endswith("/v1"):
            base += "/v1"
        model = secret.get("model") or "qwen3.8-flash-next-iq3_s"
        headers = {}
        if secret.get("api_key"):
            headers["Authorization"] = f"Bearer {secret['api_key']}"
        async with httpx.AsyncClient(timeout=60.0) as client:
            r = await client.post(
                base + "/chat/completions", headers=headers,
                json={"model": model, "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ], "temperature": 0.2},
            )
            r.raise_for_status()
            data = r.json()
        self.access.consume(tenant_id)
        return (data.get("choices") or [{}])[0].get("message", {}).get("content", "").strip()

    async def parse_description(self, text: str, tenant_id: str) -> dict:
        """把用户自然语言描述解析成结构化算力配置草稿。"""
        raw = await self._llm(
            "你是算力接入助手。把用户的描述解析成 JSON，字段："
            "kind(llm/comfy/tts)、base_url、api_key(没有就留空)、model、note。"
            "只输出 JSON，不要解释。地址不确定时按描述推断常见端口。",
            text, tenant_id,
        )
        import json
        try:
            start, end = raw.find("{"), raw.rfind("}")
            return json.loads(raw[start:end + 1]) if start >= 0 else {}
        except Exception:
            return {}

    async def fix_hint(self, probe_result: dict, tenant_id: str) -> str:
        """把探测错误翻译成人手能懂的排查步骤。"""
        return await self._llm(
            "你是算力接入助手。根据探测结果给出简短、具体的排查步骤，"
            "中文，最多4条，每条一行。不要提任何内部服务或平台。",
            f"服务类型：{probe_result.get('label')}\n地址：{probe_result.get('base_url')}\n"
            f"HTTP状态：{probe_result.get('status')}\n错误：{probe_result.get('detail')}",
            tenant_id,
        )
