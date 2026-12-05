"""连接器连通性体检：上线切换真实服务时先跑这个，别一上来就跑整条流程。

    python3 scripts/check_connectors.py            # 用 config/base.yaml
    python3 scripts/check_connectors.py --tenant manflow

每项都会给出 ✅/❌ 和一句能直接照做的修复提示。
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

from core.config import Config  # noqa: E402


async def check_llm(cfg, tenant: str) -> tuple[bool, str]:
    c = cfg.connector(tenant, "llm")
    if not c.base_url:
        return False, "未配置 llm.base_url"
    url = f"{c.base_url.rstrip('/')}/chat/completions"
    headers = {"Authorization": f"Bearer {c.api_key}"} if c.api_key else {}
    body = {
        "model": c.model or "local-model",
        "messages": [{"role": "user", "content": "只回复 ok"}],
        "max_tokens": 8,
        "stream": False,
    }
    try:
        async with httpx.AsyncClient(timeout=60) as cli:
            r = await cli.post(url, json=body, headers=headers)
        if r.status_code == 404:
            return False, f"404：地址可能是 {c.base_url}（要带 /v1），当前模型名 {c.model}"
        if r.status_code == 401:
            return False, "401：api_key 不对"
        r.raise_for_status()
        text = (r.json()["choices"][0]["message"].get("content") or "").strip()
        return True, f"{c.model} 回复：{text[:30]!r}"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}｜检查 llama-server/Strata 是否启动、端口是否放通"


async def check_comfy(cfg, tenant: str) -> tuple[bool, str]:
    c = cfg.connector(tenant, "comfy")
    if not c.base_url:
        return False, "未配置 comfy.base_url"
    wf = Path(c.workflow or "")
    if not wf.is_absolute():
        wf = cfg.root / wf
    if not wf.exists():
        return False, f"工作流模板不存在：{wf}（ComfyUI 里「保存(API格式)」导出后覆盖它）"
    try:
        async with httpx.AsyncClient(timeout=20) as cli:
            r = await cli.get(f"{c.base_url.rstrip('/')}/system_stats")
        r.raise_for_status()
        d = r.json()
        dev = (d.get("devices") or [{}])[0]
        vram = dev.get("vram_total")
        extra = f"，显存 {round(vram/1024**3,1)}G" if isinstance(vram, int) else ""
        return True, f"在线{extra}，工作流模板 OK"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}｜ComfyUI 是否启动、8188 是否可访问"


async def check_tts(cfg, tenant: str) -> tuple[bool, str]:
    c = cfg.connector(tenant, "tts")
    if not c.base_url:
        return False, "未配置 tts.base_url"
    body = {"model": c.model or "tts", "voice": c.voice or "default", "input": "测试一下", "response_format": "wav"}
    try:
        async with httpx.AsyncClient(timeout=60) as cli:
            r = await cli.post(f"{c.base_url.rstrip('/')}/v1/audio/speech", json=body)
        if r.status_code == 404:
            return False, "404：该地址不支持 OpenAI 兼容 /v1/audio/speech，换 Piper http 或 AllTalk"
        r.raise_for_status()
        size = len(r.content)
        ok = size > 1000 and r.content[:4] == b"RIFF"
        return ok, f"返回 {size} 字节，{'WAV 正常' if ok else '不是有效 wav，检查 voice 名'}"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}｜Piper http 或 AllTalk 是否在跑"


async def check_sink(cfg, tenant: str) -> tuple[bool, str]:
    c = cfg.connector(tenant, "sink")
    if not c.base_url:
        return True, "未配置（跳过，产物只落本地）"
    return True, f"已配置：{c.base_url}（真实推送在任务里验证）"


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tenant", default="demo")
    ap.add_argument("--config", default=str(ROOT / "config" / "base.yaml"))
    args = ap.parse_args()

    cfg = Config.load(args.config)
    print(f"配置：{args.config}")
    print(f"模式：{'mock（离线，不连外部）' if cfg.app.mock else 'live（真实服务）'}   租户：{args.tenant}\n")
    if cfg.app.mock:
        print("⚠️ 当前是 mock 模式，任务不会真的调用外部服务。")
        print("   要体检真实链路：把 config/base.yaml 里 app.mock 改成 false（或设置环境变量 XINGHE_MOCK=0）\n")

    checks = [
        ("LLM", check_llm),
        ("ComfyUI", check_comfy),
        ("TTS", check_tts),
        ("Sink", check_sink),
    ]
    all_ok = True
    for name, fn in checks:
        ok, msg = await fn(cfg, args.tenant)
        all_ok &= ok
        print(f"{'✅' if ok else '❌'} {name:<8} {msg}")

    print("\n" + ("全部通过，可以切 mock:false 跑真实任务 ✅" if all_ok else "有不通的项，按上面的提示先修 ❌"))
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
