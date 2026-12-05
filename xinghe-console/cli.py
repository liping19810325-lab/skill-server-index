"""命令行入口：不启服务也能跑任务，方便排障和交付演示。

    python3 cli.py packs
    python3 cli.py run --pack manju --prompt "青瓷复仇短剧，冷青色国风" --shots 4
    python3 cli.py run --pack manju --prompt "..." --review      # 剧本后停下等审核
    python3 cli.py status <run_id>
    python3 cli.py resume <run_id> --note "分镜OK"
    python3 cli.py serve --port 8100
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path

from core.config import Config
from core.engine import Engine

CONFIG_PATH = os.getenv("XINGHE_CONFIG", str(Path(__file__).parent / "config" / "base.yaml"))


def _print(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


async def cmd_run(args) -> None:
    cfg = Config.load(CONFIG_PATH)
    if args.mock is not None:
        cfg.app.mock = args.mock
    engine = Engine(cfg, worker=False)
    await engine.start()
    try:
        opts = {}
        if args.shots:
            opts["max_shots"] = args.shots
        if args.review:
            opts["human_review"] = True
        run_id = engine.submit(
            pack_id=args.pack,
            user_prompt=args.prompt,
            tenant_id=args.tenant,
            options=opts,
            run_in_background=False,
        )
        print(f"▶ 已提交 {run_id}（pack={args.pack}, tenant={args.tenant}, mock={cfg.app.mock}）")
        res = await engine.run(run_id)
        print(f"\n■ 状态：{res['status']}")
        if res["status"] == "failed":
            print(f"  错误：{res.get('error')}")
        if res["status"] == "waiting_human":
            print("  等待审核，分镜如下：")
            _print(res.get("review"))
        if res.get("summary"):
            print(f"  产物：{res['summary']['artifact_count']} 个 {res['summary']['by_kind']}")
            print(f"  目录：{res['summary']['run_dir']}")
            for a in res["summary"]["artifacts"]:
                print(f"    - [{a['kind']}] {a['rel']}")
        print(f"\n查看详情：python3 cli.py status {run_id}")
    finally:
        await engine.close()


async def cmd_status(args) -> None:
    cfg = Config.load(CONFIG_PATH)
    engine = Engine(cfg, worker=False)
    await engine.start()
    try:
        data = await engine.read_state(args.run_id)
        _print(
            {
                "run": data["run"],
                "result": data["result"],
                "step": data["state"].get("step"),
                "artifacts": data["state"].get("artifacts"),
            }
        )
    finally:
        await engine.close()


async def cmd_resume(args) -> None:
    cfg = Config.load(CONFIG_PATH)
    engine = Engine(cfg, worker=False)
    await engine.start()
    try:
        payload = {}
        if args.shots_file:
            payload["shots"] = json.loads(Path(args.shots_file).read_text(encoding="utf-8"))
        if args.note:
            payload["note"] = args.note
        res = await engine.run(args.run_id, resume_payload=payload)
        print(f"■ 状态：{res['status']}")
        if res.get("summary"):
            print(f"  产物：{res['summary']['artifact_count']} 个 {res['summary']['by_kind']}")
            print(f"  目录：{res['summary']['run_dir']}")
    finally:
        await engine.close()


async def cmd_packs(args) -> None:
    cfg = Config.load(CONFIG_PATH)
    engine = Engine(cfg, worker=False)
    await engine.start()
    try:
        _print({"packs": engine.registry.list(), "mock": cfg.app.mock})
    finally:
        await engine.close()


def main() -> None:
    p = argparse.ArgumentParser(prog="xinghe", description="星核底座 CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="跑一个任务")
    r.add_argument("--pack", required=True)
    r.add_argument("--prompt", required=True)
    r.add_argument("--tenant", default="demo")
    r.add_argument("--shots", type=int, default=0)
    r.add_argument("--review", action="store_true", help="剧本后暂停等人工审核")
    r.add_argument("--mock", dest="mock", action="store_true", default=None)
    r.add_argument("--live", dest="mock", action="store_false")
    r.set_defaults(func=cmd_run)

    s = sub.add_parser("status", help="查任务")
    s.add_argument("run_id")
    s.set_defaults(func=cmd_status)

    rs = sub.add_parser("resume", help="审核后继续")
    rs.add_argument("run_id")
    rs.add_argument("--shots-file", default="")
    rs.add_argument("--note", default="")
    rs.set_defaults(func=cmd_resume)

    pk = sub.add_parser("packs", help="列出行业包")
    pk.set_defaults(func=cmd_packs)

    sv = sub.add_parser("serve", help="启动 API 服务")
    sv.add_argument("--port", type=int, default=8100)

    args = p.parse_args()
    if args.cmd == "serve":
        import uvicorn

        host = os.getenv("XINGHE_HOST", "127.0.0.1")
        uvicorn.run("api.server:app", host=host, port=args.port, reload=False)
        return
    asyncio.run(args.func(args))


if __name__ == "__main__":
    main()
