"""RunContext：一次任务运行期的全部依赖。

v0.6 新增：持久化 step 账本、资产库、记忆、能力路由、质量门禁、告警。
行业节点仍然只写业务，所有横切能力都从 ctx 拿。
"""
from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import Config
from .paths import ensure_dir
from .verifier import QualityGateError, verify_step

_VOLATILE = {"logs", "artifacts", "quality", "step", "status", "error"}


class RunContext:
    def __init__(
        self,
        *,
        run_id: str,
        tenant_id: str,
        pack_id: str,
        config: Config,
        connectors: dict,
        pools,
        run_dir: Path,
        mock: bool,
        bus=None,
        store=None,
        artifact_store=None,
        memory=None,
        router=None,
    ):
        self.run_id = run_id
        self.tenant_id = tenant_id
        self.pack_id = pack_id
        self.config = config
        self.connectors = connectors
        self.pools = pools
        self.bus = bus
        self.store = store
        self.artifacts = artifact_store
        self.memory = memory
        self.router = router
        self.run_dir = Path(run_dir)
        self.mock = mock
        ensure_dir(self.run_dir)
        ensure_dir(self.run_dir / "logs")
        self._log_path = self.run_dir / "logs" / "run.jsonl"
        self._current_step = ""

    @property
    def llm(self):
        return self.connectors["llm"]

    @property
    def comfy(self):
        return self.connectors["comfy"]

    @property
    def tts(self):
        return self.connectors["tts"]

    @property
    def sink(self):
        return self.connectors["sink"]

    def out_path(self, *parts: str) -> Path:
        p = self.run_dir.joinpath(*parts)
        ensure_dir(p.parent)
        return p

    def rel(self, p: Path | str) -> str:
        try:
            return str(Path(p).relative_to(self.run_dir))
        except Exception:
            return str(p)

    def log(self, event: str, **fields: Any) -> dict:
        entry = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "event": event,
            "run_id": fields.pop("run_id", self.run_id),
            "pack_id": self.pack_id,
            "tenant_id": self.tenant_id,
            **fields,
        }
        with open(self._log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
        if self.bus is not None:
            self.bus.publish({"type": "event", **entry})
        return entry

    def artifact(self, kind: str, path: Path | str, *, name: str = "", meta: dict | None = None,
                 parents: list[str] | None = None) -> dict:
        extra = {}
        if self.artifacts is not None:
            try:
                extra = self.artifacts.register(
                    path, run_id=self.run_id, step=self._current_step or kind,
                    kind=kind, name=name, meta=meta, parents=parents,
                )
            except Exception as e:
                self.log("artifact.index_failed", kind=kind, error=str(e))
        return {
            "kind": kind,
            "name": name or Path(path).name,
            "path": str(path),
            "rel": self.rel(path),
            "meta": meta or {},
            "ts": int(time.time()),
            **extra,
        }

    async def generate_image(self, **kwargs) -> dict:
        if self.router is not None:
            return await self.router.generate_image(**kwargs)
        return await self.comfy.txt2img(**kwargs)

    # ---------- 持久化 step 账本 ----------
    @staticmethod
    def input_hash(state: dict) -> str:
        clean = {k: v for k, v in (state or {}).items() if k not in _VOLATILE}
        raw = json.dumps(clean, sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def merge_state(state: dict, delta: dict) -> dict:
        merged = dict(state or {})
        list_keys = {"artifacts", "logs", "notes", "images", "videos", "audios"}
        for k, v in (delta or {}).items():
            if k in list_keys and isinstance(v, list) and isinstance(merged.get(k), list):
                merged[k] = merged[k] + v
            else:
                merged[k] = v
        return merged

    def begin_step(self, name: str, state: dict) -> dict | None:
        self._current_step = name
        if self.store is None:
            return None
        return self.store.step_begin(self.run_id, name, self.input_hash(state))

    def finish_step(self, name: str, state: dict, delta: dict, cost: float, *, ok: bool = True,
                    error: str = "") -> dict:
        merged = self.merge_state(state, delta)
        if self.store is not None:
            self.store.step_upsert(
                self.run_id, name, input_hash=self.input_hash(state),
                status="success" if ok else "failed", delta=delta, state=merged,
                cost=cost, error=error,
            )
        return merged

    def verify(self, step: str, state: dict, options: dict) -> dict:
        """质量门禁。critical 抛 QualityGateError；warn 写进 state.quality.degraded。"""
        result = verify_step(self.pack_id, step, state, self.run_dir, options or {})
        quality = dict(state.get("quality") or {})
        degraded = list(quality.get("degraded") or [])
        degraded.extend(result.get("degraded") or [])
        warnings = list(quality.get("warnings") or [])
        warnings.extend(result.get("warnings") or [])
        quality.update({"degraded": degraded, "warnings": warnings, "last": step, "last_ok": result["ok"]})
        state["quality"] = quality
        if degraded:
            self.alert("warn", f"[{step}] 质量降级：" + "；".join(degraded[:2]))
        return quality

    def alert(self, level: str, message: str) -> None:
        self.log("alert", level=level, msg=message)
        if self.store is not None:
            self.store.alert(self.run_id, level, message)
        webhook = str(getattr(self.config.security, "alert_webhook", "") or "")
        if webhook:
            import asyncio
            import httpx
            asyncio.create_task(self._post_webhook(webhook, {"run_id": self.run_id, "level": level, "message": message}))

    async def _post_webhook(self, url: str, payload: dict) -> None:
        try:
            async with httpx.AsyncClient(timeout=8) as c:
                await c.post(url, json=payload)
        except Exception:
            pass

    def remember(self, scope: str, key: str, value: Any) -> None:
        if self.memory is not None:
            self.memory.remember(scope, key, value)


__all__ = ["RunContext", "QualityGateError"]
