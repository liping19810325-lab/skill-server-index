"""WebSocket 实时通道自测：连上去 → 下单 → 收事件 → 校验。

    # 先起服务
    .venv/bin/python -m uvicorn api.server:app --host 127.0.0.1 --port 8100

    # 另开一个窗口
    .venv/bin/python scripts/ws_test.py --port 8100
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx
import websockets


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8100)
    ap.add_argument("--pack", default="manju")
    ap.add_argument("--prompt", default="霓虹夜市，刺客与少女对峙，悬疑冷调")
    args = ap.parse_args()

    base = f"http://127.0.0.1:{args.port}"
    ws_url = f"ws://127.0.0.1:{args.port}/ws/tasks"

    async with httpx.AsyncClient(timeout=30) as cli:
        st = (await cli.get(f"{base}/status")).json()
        print(f"▶ /status 就绪：packs={[p['id'] for p in st['packs']]} counts={st['counts']}")

    got_hello = False
    events: list[str] = []
    async with websockets.connect(ws_url, open_timeout=10) as ws:
        first = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
        got_hello = first.get("type") == "hello"
        print(f"▶ 收到 {first.get('type')}，订阅端 {first.get('snapshot', {}).get('subscribers')}")

        async with httpx.AsyncClient(timeout=30) as cli:
            r = await cli.post(
                f"{base}/runs",
                json={"pack_id": args.pack, "prompt": args.prompt, "tenant_id": "demo", "options": {"max_shots": 2}},
            )
            run_id = r.json()["run_id"]
        print(f"▶ 已下单 {run_id}")

        deadline = asyncio.get_event_loop().time() + 60
        finished = False
        while asyncio.get_event_loop().time() < deadline and not finished:
            try:
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=8))
            except asyncio.TimeoutError:
                break
            t = msg.get("type")
            if t == "event":
                ev = msg.get("event")
                events.append(ev)
                if ev in ("step.done", "run.done", "run.failed", "run.waiting_human"):
                    print(f"   {ev:<22} {msg.get('step','')} {msg.get('error','')}")
                if ev in ("run.done", "run.failed"):
                    finished = True
            elif t == "tick":
                pass

    expect = ["run.queued", "run.started", "step.start", "step.done", "run.done"]
    missing = [e for e in expect if e not in events]
    print()
    print(f"{'✅' if got_hello else '❌'} 连接即收到 hello 快照")
    print(f"{'✅' if not missing else '❌'} 事件齐全（{len(events)} 条），缺：{missing or '无'}")
    return 0 if got_hello and not missing else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
