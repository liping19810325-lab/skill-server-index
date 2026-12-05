"""节点装饰器：超时、重试、资源池、日志、step 账本、幂等跳过、质量门禁。"""
from __future__ import annotations

import asyncio
import functools
import json
import time
import traceback

from langgraph.errors import GraphInterrupt

from .runtime import RunContext
from .verifier import QualityGateError


def step(
    ctx: RunContext,
    name: str,
    *,
    pool: str | None = None,
    retries: int | None = None,
    timeout: float | None = None,
    retry_wait: float = 1.5,
    verify: bool = True,
):
    def deco(fn):
        @functools.wraps(fn)
        async def wrapper(state):
            run_id = state.get("run_id", "")
            max_retry = ctx.config.app.max_retries if retries is None else retries
            tmo = timeout if timeout is not None else ctx.config.app.node_timeout
            logs = [ctx.log("step.start", run_id=run_id, step=name)]

            cached = ctx.begin_step(name, state)
            if cached:
                cached_delta = {}
                try:
                    cached_delta = json.loads(cached.get("delta_json") or "{}")
                except Exception:
                    pass
                logs.append(ctx.log("step.skip", run_id=run_id, step=name,
                                    msg="输入未变，复用已成功步骤（幂等）"))
                out = dict(cached_delta)
                out["logs"] = logs + list(out.get("logs") or [])
                out["step"] = name
                out["status"] = "running"
                return out

            attempt = 0
            while True:
                attempt += 1
                t0 = time.time()
                try:
                    coro = fn(state)
                    if pool:
                        async with ctx.pools.acquire(pool):
                            out = await asyncio.wait_for(coro, timeout=tmo)
                    else:
                        out = await asyncio.wait_for(coro, timeout=tmo)
                    out = dict(out or {})
                    cost = round(time.time() - t0, 2)
                    merged = ctx.merge_state(state, out)

                    if verify:
                        try:
                            ctx.verify(name, merged, state.get("options") or {})
                        except QualityGateError as qe:
                            ctx.finish_step(name, state, out, cost, ok=False, error=str(qe))
                            ctx.alert("error", f"[{name}] 质量门禁未通过：{qe}")
                            raise

                    ctx.finish_step(name, state, out, cost, ok=True)
                    out["logs"] = logs + list(out.get("logs") or []) + [
                        ctx.log("step.done", run_id=run_id, step=name,
                                attempt=attempt, cost=cost)
                    ]
                    out["step"] = name
                    out["status"] = "running"
                    if merged.get("quality"):
                        out["quality"] = merged["quality"]
                    return out
                except GraphInterrupt:
                    raise
                except QualityGateError:
                    raise
                except Exception as e:
                    logs.append(ctx.log("step.error", run_id=run_id, step=name, attempt=attempt,
                                        error=f"{type(e).__name__}: {e}",
                                        trace=traceback.format_exc(limit=3)))
                    if attempt > max_retry:
                        ctx.finish_step(name, state, {}, round(time.time() - t0, 2),
                                        ok=False, error=f"{type(e).__name__}: {e}")
                        raise RuntimeError(f"[{name}] 重试 {max_retry} 次仍失败：{type(e).__name__}: {e}") from e
                    await asyncio.sleep(retry_wait * attempt)

        return wrapper

    return deco
