"""底座引擎 v0.6：提交 / 持久化队列 / 执行 / 幂等续跑 / 单格重做 / 规划 / 查询。"""
from __future__ import annotations

import asyncio
import json
import time
import traceback
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import aiosqlite
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from .artifacts import ArtifactStore
from .config import Config, deep_merge
from .connectors import build_connectors, close_connectors
from .events import EventBus
from .memory import Memory
from .planner import build_plan
from .paths import ensure_dir
from .pool import ResourcePools
from .registry import PackSpec, Registry
from .runtime import RunContext
from .state import BaseState
from .storage import Storage


def _allowed_keys(state_cls) -> set[str]:
    return set(BaseState.__annotations__) | set(getattr(state_cls, "__annotations__", {}) or {})


class Engine:
    def __init__(self, config: Config, *, worker: bool = True):
        self.config = config
        self._worker_enabled = worker
        self.storage = Storage(config.data_path / "xinghe.db")
        self.pools = ResourcePools(config.pools)
        self.registry = Registry(config.root / "packs", config.root)
        self.bus = EventBus()
        self.artifacts = ArtifactStore(config.data_path / "artifacts")
        self.memory = Memory(self.storage)
        self._saver: AsyncSqliteSaver | None = None
        self._conn: aiosqlite.Connection | None = None
        self._tasks: dict[str, asyncio.Task] = {}
        self._worker: asyncio.Task | None = None
        self._stop = False

    # ---------------- 生命周期 ----------------
    async def start(self) -> None:
        if self._saver is not None:
            return
        cp = self.config.data_path / "checkpoints.db"
        self._conn = await aiosqlite.connect(str(cp), timeout=30)
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._conn.execute("PRAGMA busy_timeout=30000")
        await self._conn.commit()
        self._saver = AsyncSqliteSaver(self._conn)
        await self._saver.setup()
        self.registry.load_all()
        self._recover_orphans()
        if self._worker_enabled and self._worker is None:
            self._worker = asyncio.create_task(self._worker_loop())

    def _recover_orphans(self) -> None:
        """进程重启：排队/在跑的单子不判死刑，重新入队并从 checkpoint 续。"""
        stale = [r for r in self.storage.list(limit=1000) if r.get("status") in ("running", "queued")]
        for r in stale:
            opts = dict(r.get("options") or {})
            resume = r.get("status") == "running"
            if resume:
                opts["_resume_after_crash"] = True
                self.storage.update(r["run_id"], status="queued", options=opts,
                                    error="进程重启，已从断点重新排队")
            self.storage.enqueue(r["run_id"], r["tenant_id"], resume=resume)
            self.storage.alert(r["run_id"], "warn", "进程重启后重新入队" + ("（从断点续跑）" if resume else ""))
        if stale:
            print(f"[engine] 恢复 {len(stale)} 条未完成的任务到队列")

    async def close(self) -> None:
        self._stop = True
        if self._worker is not None:
            self._worker.cancel()
            self._worker = None
        for t in list(self._tasks.values()):
            t.cancel()
        self._tasks.clear()
        if self._conn is not None:
            await self._conn.close()
            self._conn = None
            self._saver = None

    async def _worker_loop(self) -> None:
        while not self._stop:
            try:
                item = self.storage.claim_next(
                    global_limit=self.config.app.max_concurrent_runs,
                    tenant_limit_fn=self.config.tenant_limit,
                )
                if item:
                    task = asyncio.create_task(self.run(
                        item["run_id"], restore=bool(item.get("resume"))
                    ))
                    self._tasks[item["run_id"]] = task
                    task.add_done_callback(lambda t, rid=item["run_id"]: self._tasks.pop(rid, None))
                else:
                    await asyncio.sleep(0.4)
            except asyncio.CancelledError:
                break
            except Exception as e:
                print(f"[engine] worker error: {e}")
                await asyncio.sleep(1.0)

    # ---------------- 选项优先级 ----------------
    def _effective_options(self, pack: PackSpec, options: dict | None) -> dict:
        request = dict(options or {})
        # 内部字段不允许调用方伪造
        for k in ("_seed", "_resume_after_crash", "_resume_patch"):
            request.pop(k, None)
        global_opts = {
            "human_review": bool(self.config.app.human_review),
            "max_retries": int(self.config.app.max_retries),
            "node_timeout": int(self.config.app.node_timeout),
        }
        merged = deep_merge(deep_merge(global_opts, dict(pack.options or {})), request)
        review_steps = list(merged.get("review_steps") or [])
        if merged.get("human_review") and not review_steps:
            stations = [s.get("id") for s in (pack.stations or [])]
            review_steps = stations[:1]
        if request.get("review_steps"):
            merged["human_review"] = True
        merged["review_steps"] = review_steps
        return merged

    # ---------------- 提交 ----------------
    def submit(self, *, pack_id: str, user_prompt: str, tenant_id: str = "demo",
               options: dict | None = None, run_in_background: bool = True,
               priority: int = 0, plan: dict | None = None, seed: dict | None = None) -> str:
        pack = self.registry.get(pack_id)
        # v0.8 限流：单租户在途任务（排队+运行）不得超过上限，防一人灌爆 GPU
        if run_in_background:
            in_flight = self.storage.tenant_active(tenant_id)
            limit = self.config.tenant_limit(tenant_id) + self.config.queue_limit(tenant_id)
            if in_flight >= limit:
                raise RuntimeError(
                    f"你已有 {in_flight} 个任务在处理中，达到上限（{limit}）。"
                    f"请等当前任务完成后再提交。"
                )
        effective = self._effective_options(pack, options)
        if plan:
            effective.update(plan.get("options") or {})
            effective["review_steps"] = list(plan.get("review_steps") or effective.get("review_steps") or [])
            effective["plan"] = plan
        if seed:
            effective["_seed"] = seed
        run_id = f"{pack_id}-{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
        out_dir = self.config.data_path / "runs" / run_id
        ensure_dir(out_dir)
        self.storage.create(run_id=run_id, tenant_id=tenant_id, pack_id=pack.id,
                            prompt=user_prompt, out_dir=str(out_dir), options=effective)
        if run_in_background:
            self.storage.enqueue(run_id, tenant_id, priority=priority)
        else:
            # 同步调用（CLI / 测试）直接占用执行位，别被启动恢复逻辑重复入队
            self.storage.update(run_id, status="running")
        self.bus.publish({
            "type": "event", "event": "run.queued", "run_id": run_id,
            "pack_id": pack.id, "pack_name": pack.name, "tenant_id": tenant_id,
            "prompt": user_prompt[:120], "review_steps": effective.get("review_steps", []),
        })
        return run_id

    # ---------------- 执行 ----------------
    async def run(self, run_id: str, *, resume_payload: Any = None, restore: bool = True,
                  resume_patch: dict | None = None) -> dict:
        await self.start()
        meta = self.storage.get(run_id)
        if not meta:
            raise KeyError(f"任务不存在：{run_id}")

        pack = self.registry.get(meta["pack_id"])
        tenant_id = meta["tenant_id"]
        options = dict(meta.get("options") or {})
        seed = options.pop("_seed", None)
        options.pop("_resume_after_crash", None)
        if seed is not None:
            self.storage.update(run_id, options=options)

        tenant_overrides = self.storage.tenant_config_get(tenant_id, "connectors") or {}
        connectors = build_connectors(self.config, tenant_id, self.pools, tenant_overrides)
        ctx = RunContext(
            run_id=run_id, tenant_id=tenant_id, pack_id=pack.id, config=self.config,
            connectors=connectors, pools=self.pools, run_dir=Path(meta["out_dir"]),
            mock=self.config.app.mock, bus=self.bus, store=self.storage,
            artifact_store=self.artifacts, memory=self.memory,
            router=None,  # 生图路由在节点里通过 ctx.generate_image 调 connectors
        )
        from .capabilities import CapabilityRouter
        ctx.router = CapabilityRouter(connectors, self.config)

        start_at = str(options.get("redo_from") or "") or None
        try:
            graph = pack.build(ctx, options=options, start=start_at).compile(checkpointer=self._saver)
        except TypeError:
            graph = pack.build(ctx).compile(checkpointer=self._saver)
        lg_cfg = {"configurable": {"thread_id": run_id}, "recursion_limit": 500}

        try:
            self.storage.update(run_id, status="running", error="")
            ctx.log("run.started", run_id=run_id, resumed=resume_payload is not None or restore,
                    start_at=start_at or "")
            if resume_payload is not None:
                out = await graph.ainvoke(Command(resume=resume_payload), lg_cfg)
            elif resume_patch:
                out = await graph.ainvoke(Command(update=resume_patch), lg_cfg)
            elif restore and await self._has_checkpoint(graph, lg_cfg):
                out = await graph.ainvoke(None, lg_cfg)
            elif seed:
                out = await graph.ainvoke(self._init_state(pack, run_id, tenant_id, meta, options, seed), lg_cfg)
            else:
                out = await graph.ainvoke(self._init_state(pack, run_id, tenant_id, meta, options), lg_cfg)

            snap = await graph.aget_state(lg_cfg)
            if snap.next:
                payload = self._interrupt_payload(snap)
                self.storage.update(run_id, status="waiting_human", step=snap.next[0],
                                    summary={"review": payload})
                ctx.log("run.waiting_human", run_id=run_id, next=list(snap.next))
                ctx.alert("info", f"工位待审核：{snap.next[0]}")
                if isinstance(payload, dict) and payload.get("note"):
                    ctx.remember("user", "review_note", str(payload["note"]))
                return {"run_id": run_id, "status": "waiting_human", "review": payload, "values": snap.values}

            values = dict(out or snap.values or {})
            quality = values.get("quality") or {}
            if quality.get("degraded") and not options.get("allow_degraded_publish"):
                ctx.alert("warn", "任务完成但存在质量降级：" + "；".join(quality["degraded"][:2]))
            self._dump(Path(meta["out_dir"]) / "state.json", values)
            summary = self._summary(values, Path(meta["out_dir"]))
            summary["quality"] = quality
            self._dump(Path(meta["out_dir"]) / "result.json", summary)
            self.storage.update(run_id, status="done", step="end", error="", summary=summary)
            ctx.log("run.done", run_id=run_id, artifacts=len(values.get("artifacts") or []))
            return {"run_id": run_id, "status": "done", "summary": summary, "values": values}

        except asyncio.CancelledError:
            ctx.log("run.cancelled", run_id=run_id, msg="人工打断")
            self.storage.update(run_id, status="cancelled", error="人工打断", step="cancelled")
            self.storage.cancel_queue(run_id)
            self._dump(Path(meta["out_dir"]) / "cancel.json", {"run_id": run_id, "by": "human", "ts": time.time()})
            raise
        except Exception as e:
            tb = traceback.format_exc()
            err = f"{type(e).__name__}: {e}"
            ctx.log("run.failed", run_id=run_id, error=err, trace=tb)
            self._dump(Path(meta["out_dir"]) / "error.json", {"error": err, "trace": tb, "ts": time.time()})
            self.storage.update(run_id, status="failed", error=err)
            ctx.alert("error", f"任务失败：{err[:200]}")
            return {"run_id": run_id, "status": "failed", "error": err}
        finally:
            try:
                snap = await graph.aget_state(lg_cfg)
                self._dump(Path(meta["out_dir"]) / "state.json", snap.values)
            except Exception:
                pass
            await close_connectors(connectors)

    async def cancel(self, run_id: str) -> dict:
        meta = self.storage.get(run_id)
        if not meta:
            raise KeyError(f"任务不存在：{run_id}")
        if meta["status"] in ("done", "failed", "cancelled"):
            return {"run_id": run_id, "status": meta["status"], "note": "已经是终态"}
        self.storage.cancel_queue(run_id)
        self.storage.update(run_id, status="cancelled", error="人工打断", step="cancelled")
        task = self._tasks.get(run_id)
        if task and not task.done():
            task.cancel()
        self.bus.publish({"type": "event", "event": "run.cancelled", "level": "warn",
                          "run_id": run_id, "pack_id": meta["pack_id"], "msg": "人工打断"})
        return {"run_id": run_id, "status": "cancelled"}

    def redo(self, run_id: str, station: str = "") -> dict:
        """单格重做：从指定工位成功后的状态快照开新单，旧单保留。"""
        meta = self.storage.get(run_id)
        if not meta:
            raise KeyError(f"任务不存在：{run_id}")
        seed = self.storage.step_state(run_id, station) if station else None
        if seed is None:
            data = self._dumped_state(Path(meta["out_dir"]) / "state.json")
            seed = data or None
        options = dict(meta.get("options") or {})
        options["redo_from"] = station
        options["redo_of"] = run_id
        new_id = self.submit(pack_id=meta["pack_id"], user_prompt=meta["prompt"] or "",
                             tenant_id=meta["tenant_id"], options=options, seed=seed)
        self.bus.publish({"type": "event", "event": "run.redo", "level": "warn",
                          "run_id": new_id, "pack_id": meta["pack_id"],
                          "msg": f"从工位 {station or '起点'} 重做 {run_id[-8:]}"})
        return {"run_id": new_id, "from_run": run_id, "station": station,
                "resumed_from_step": bool(seed), "status": "queued"}

    async def resume(self, run_id: str, payload: Any = None, *, background: bool = True):
        meta = self.storage.get(run_id)
        if not meta:
            raise KeyError(f"任务不存在：{run_id}")
        status = meta["status"]
        if status not in ("waiting_human", "failed", "cancelled"):
            raise ValueError(f"任务不在可恢复状态（当前：{status}）")
        self.storage.update(run_id, status="running", error="")
        kwargs = {"resume_payload": payload if payload is not None else {}} if status == "waiting_human" else {
            "resume_patch": payload if isinstance(payload, dict) else {}}
        if background:
            task = asyncio.create_task(self.run(run_id, restore=True, **kwargs))
            self._tasks[run_id] = task
            task.add_done_callback(lambda t, rid=run_id: self._tasks.pop(rid, None))
            return {"run_id": run_id, "status": "running", "resume_mode": status}
        return await self.run(run_id, restore=True, **kwargs)

    async def plan(self, prompt: str, tenant_id: str = "demo", options: dict | None = None) -> dict:
        packs = self.registry.list()
        llm = None
        if not self.config.app.mock:
            tenant_overrides = self.storage.tenant_config_get(tenant_id, "connectors") or {}
            connectors = build_connectors(self.config, tenant_id, self.pools, tenant_overrides)
            llm = connectors.get("llm")
            try:
                return await build_plan(prompt, packs, cfg=self.config, llm=llm,
                                        tenant_id=tenant_id, options=options)
            finally:
                await close_connectors(connectors)
        return await build_plan(prompt, packs, cfg=self.config, llm=None,
                                tenant_id=tenant_id, options=options)

    # ---------------- 查询 ----------------
    async def read_state(self, run_id: str) -> dict:
        meta = self.storage.get(run_id)
        if not meta:
            raise KeyError(f"任务不存在：{run_id}")
        run_dir = Path(meta["out_dir"])
        state = self._dumped_state(run_dir / "state.json")
        result_file = run_dir / "result.json"
        return {
            "run": meta,
            "state": state,
            "result": json.loads(result_file.read_text(encoding="utf-8")) if result_file.exists() else None,
            "steps": self.storage.steps(run_id),
            "run_dir": str(run_dir),
        }

    def snapshot(self, *, recent: int = 30) -> dict:
        runs = self.storage.list(limit=500)
        counts: dict[str, int] = {"queued": 0, "running": 0, "waiting_human": 0,
                                  "done": 0, "failed": 0, "cancelled": 0}
        for r in runs:
            counts[r["status"]] = counts.get(r["status"], 0) + 1
        active = [{
            "run_id": r["run_id"], "pack_id": r["pack_id"], "tenant_id": r["tenant_id"],
            "status": r["status"], "step": r["step"], "prompt": (r["prompt"] or "")[:60],
            "created_at": r["created_at"],
        } for r in runs if r["status"] in ("queued", "running", "waiting_human")]
        return {
            "counts": counts, "pools": self.pools.snapshot(), "packs": self.registry.list(),
            "active": active, "recent": runs[:recent], "subscribers": self.bus.subscriber_count,
            "mock": self.config.app.mock, "queue_size": self.storage.queue_size(),
            "artifacts": self.artifacts.stats(), "version": self.config.app.version,
        }

    def daily_report(self, date: str = "") -> dict:
        from .reports import build_report
        return build_report(self.storage, date)

    # ---------------- 内部 ----------------
    @staticmethod
    async def _has_checkpoint(graph, lg_cfg) -> bool:
        try:
            snap = await graph.aget_state(lg_cfg)
            return bool(snap and (snap.values or snap.next))
        except Exception:
            return False

    def _init_state(self, pack: PackSpec, run_id: str, tenant_id: str, meta: dict,
                    options: dict, seed: dict | None = None) -> dict:
        init = {
            "run_id": run_id, "tenant_id": tenant_id, "pack_id": pack.id,
            "user_prompt": meta.get("prompt") or "", "options": options,
            "plan": options.get("plan") or {}, "status": "running", "step": "", "error": "",
            "retries": {}, "artifacts": [], "logs": [], "notes": [], "quality": {},
            "needs_review": False, "review_note": "",
        }
        if seed:
            init.update({k: v for k, v in seed.items() if k in _allowed_keys(pack.state_cls)})
            init["options"] = options
            init["run_id"] = run_id
        allowed = _allowed_keys(pack.state_cls)
        return {k: v for k, v in init.items() if k in allowed}

    @staticmethod
    def _interrupt_payload(snap) -> Any:
        for task in getattr(snap, "tasks", ()) or ():
            for itr in getattr(task, "interrupts", ()) or ():
                return getattr(itr, "value", None)
        return None

    @staticmethod
    def _dump(path: Path, data: Any) -> None:
        ensure_dir(path.parent)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    @staticmethod
    def _dumped_state(path: Path) -> dict:
        if not path.exists():
            return {}
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    @staticmethod
    def _summary(values: dict, run_dir: Path) -> dict:
        arts = values.get("artifacts") or []
        kinds: dict[str, int] = {}
        for a in arts:
            kinds[a.get("kind", "?")] = kinds.get(a.get("kind", "?"), 0) + 1
        return {
            "pack_id": values.get("pack_id"), "prompt": values.get("user_prompt"),
            "artifact_count": len(arts), "by_kind": kinds, "artifacts": arts,
            "run_dir": str(run_dir), "finished_at": datetime.now().isoformat(timespec="seconds"),
            "quality": values.get("quality") or {},
        }
