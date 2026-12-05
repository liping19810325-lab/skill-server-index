"""端到端自测：离线 mock 模式跑通 3 个场景，全部产物落盘校验。

    python3 scripts/smoke_test.py

它验证的是底座能力，不是模型效果：
  1. 漫剧包：整条流水线（剧本→循环出图→循环配音→打包→推送）
  2. 人工审核：跑到剧本处挂起，再 resume 继续
  3. 服装包：换行业包不改底座，照样跑完
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 自检必须用隔离目录：否则正式 data/ 里的历史任务（含 queued）会污染台账检查，
# 而且不能把用户的真实运行数据拿来当测试场。
SMOKE_DATA = Path(tempfile.mkdtemp(prefix="xinghe-smoke-"))
os.environ["XINGHE_DATA_DIR"] = str(SMOKE_DATA)

from core.config import Config  # noqa: E402
from core.engine import Engine  # noqa: E402

PASS, FAIL = "✅", "❌"
# v0.6 队列化后，runs 表的合法状态多了一个 queued（已入队待执行）。
VALID_STATUSES = {"queued", "running", "waiting_human", "done", "failed"}


def check(cond: bool, label: str) -> bool:
    print(f"  {PASS if cond else FAIL} {label}")
    return bool(cond)


async def main() -> int:
    cfg = Config.load(ROOT / "config" / "base.yaml")
    cfg.app.mock = True
    engine = Engine(cfg, worker=False)
    await engine.start()
    ok = True
    try:
        print("== 1. 漫剧包：完整流水线 ==")
        rid = engine.submit(pack_id="manju", user_prompt="青瓷复仇短剧，冷青色国风，女主归来", options={"max_shots": 3})
        res = await engine.run(rid)
        ok &= check(res["status"] == "done", f"任务完成（{res['status']}）")
        run_dir = Path(res["summary"]["run_dir"]) if res.get("summary") else Path("")
        ok &= check((run_dir / "script.json").exists(), "剧本 JSON 落盘")
        ok &= check(len(list((run_dir / "images").glob("*.png"))) == 3, "3 张分镜图落盘")
        ok &= check(len(list((run_dir / "audio").glob("*.wav"))) == 3, "3 条台词音频落盘")
        ok &= check((run_dir / "manifest.json").exists(), "分镜清单落盘")
        ok &= check((run_dir / "preview.html").exists(), "预览页落盘")
        ok &= check((run_dir / "result.json").exists(), "result.json 落盘")
        if res.get("summary"):
            print(f"     产物统计 {res['summary']['by_kind']}")

        print("\n== 2. 人工审核断点 + 续跑 ==")
        rid2 = engine.submit(
            pack_id="manju",
            user_prompt="雨夜复仇短剧",
            options={"max_shots": 2, "human_review": True},
        )
        res2 = await engine.run(rid2)
        ok &= check(res2["status"] == "waiting_human", f"在剧本处挂起（{res2['status']}）")
        ok &= check(bool(res2.get("review", {}).get("shots")), "挂起时能读回分镜内容")
        shots = res2["review"]["shots"]
        shots[0]["line"] = "（人工改过的第一句台词）"
        res2b = await engine.run(rid2, resume_payload={"shots": shots, "note": "改了一句"})
        ok &= check(res2b["status"] == "done", f"续跑完成（{res2b['status']}）")
        manifest2 = json.loads((Path(res2b["summary"]["run_dir"]) / "manifest.json").read_text(encoding="utf-8"))
        ok &= check(
            manifest2["shots"][0]["line"] == "（人工改过的第一句台词）",
            "人工修改的台词进入了成品",
        )

        print("\n== 3. 服装包：同一底座换行业 ==")
        rid3 = engine.submit(pack_id="apparel", user_prompt="新中式立领短款风衣，都市通勤，秋冬")
        res3 = await engine.run(rid3)
        ok &= check(res3["status"] == "done", f"任务完成（{res3['status']}）")
        d3 = Path(res3["summary"]["run_dir"])
        ok &= check((d3 / "design.json").exists(), "设计说明落盘")
        ok &= check((d3 / "process_sheet.csv").exists(), "工艺单 CSV 落盘")
        ok &= check((d3 / "images" / "style.png").exists(), "款式图落盘")

        print("\n== 4. 台账与查询 ==")
        runs = engine.storage.list(limit=10)
        ok &= check(len(runs) >= 3, f"runs 台账记录 {len(runs)} 条")
        bad = [r["status"] for r in runs if r.get("status") not in VALID_STATUSES]
        ok &= check(not bad, f"状态字段完整（{sorted({r['status'] for r in runs})}）"
                    if not bad else f"状态字段异常：{bad}")

        print("\n" + ("全部通过 ✅" if ok else "存在失败项 ❌"))
        return 0 if ok else 1
    finally:
        await engine.close()
        shutil.rmtree(SMOKE_DATA, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
