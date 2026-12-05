"""从 video 工位重跑（前面工位靠 step 账本跳过），专门验证 H3 参考生视频。"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.config import Config
from core.engine import Engine

OLD = "manju_auto-20261205-164028-33ad97"
LABEL = {"video": "参考生视频", "publish": "成品打包",
         "video.generate": "ComfyUI 生视频", "video.done": "镜头视频完成",
         "comfy.submit": "ComfyUI 已接单", "comfy.waiting": "等待 Windows 渲染",
         "video.fail": "生视频失败"}


async def pump(eng, stop):
    q = eng.bus.subscribe()
    try:
        while not stop.is_set():
            try:
                ev = await asyncio.wait_for(q.get(), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            typ = ev.get("event", "")
            if typ == "step.start":
                print(f"\n[{ev.get('step')}] {LABEL.get(ev.get('step'),'')} — 开始", flush=True)
            elif typ == "step.done":
                print(f"[{ev.get('step')}] 完成，耗时 {ev.get('cost')}s", flush=True)
            elif typ == "step.skip":
                print(f"[{ev.get('step')}] 幂等跳过（输入未变）", flush=True)
            elif typ in LABEL:
                bits = " ".join(f"{k}={str(ev[k])[:80]}" for k in
                                ("code", "prompt_id", "path", "elapsed", "error") if k in ev)
                print(f"  · {LABEL[typ]}: {bits}", flush=True)
    finally:
        eng.bus.unsubscribe(q)


async def main():
    cfg = Config.load(ROOT / "config/base.yaml")
    cfg.app.mock = False
    cfg.app.max_retries = 0
    eng = Engine(cfg, worker=False)
    await eng.start()
    stop = asyncio.Event()
    pumper = asyncio.create_task(pump(eng, stop))
    try:
        rd = eng.redo(OLD, "video")
        new_id = rd["run_id"]
        meta = eng.storage.get(new_id)
        print(f"=== 从 video 工位重做：{new_id} ===", flush=True)
        print(f"=== 幂等快照：{rd['resumed_from_step']}，产物目录：{meta['out_dir']} ===", flush=True)
        r = await eng.run(new_id)
        await asyncio.sleep(1)
        print(f"\n=== 最终状态：{r.get('status')} ===", flush=True)
        if r.get("error"):
            print(f"=== 错误：{str(r['error'])[:400]} ===", flush=True)
        print(f"=== 视频产物 ===", flush=True)
        for p in sorted(Path(meta['out_dir']).joinpath('videos').glob('*.mp4')):
            print(f"  {p.name}  {p.stat().st_size//1024}KB", flush=True)
        print(f"=== 产物目录：{meta['out_dir']} ===", flush=True)
    finally:
        stop.set()
        pumper.cancel()
        await eng.close()


if __name__ == "__main__":
    asyncio.run(main())
