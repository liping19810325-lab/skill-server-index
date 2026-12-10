"""配置加载：全局配置 + 租户覆盖（深合并）。v0.6 增加调度、安全、路由配置。"""
from __future__ import annotations

import copy
import os
import uuid
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from .paths import ensure_dir


def deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


class AppCfg(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str = "漫流星核AI自动化总控台"
    version: str = "0.6.0"
    data_dir: str = "./data"
    mock: bool = True
    max_retries: int = 2
    node_timeout: int = 600
    human_review: bool = False
    compute_source: str = "local"
    compute_preset: str = ""
    # v0.6：持久化队列的全局并发上限
    max_concurrent_runs: int = 4
    # v0.8：匿名租户默认并发 / 每租户排队上限（防单人灌爆 GPU）
    default_tenant_concurrency: int = 1
    max_queue_per_tenant: int = 3


class RoutingCfg(BaseModel):
    model_config = ConfigDict(extra="allow")
    policy: str = "local_first"


class SecurityCfg(BaseModel):
    model_config = ConfigDict(extra="allow")
    # 留空 = 仅本机访问时不校验；一旦设置，写操作必须带 Bearer token
    auth_token: str = ""
    allowed_origins: list[str] = Field(default_factory=lambda: [
        "http://127.0.0.1:8100", "http://localhost:8100",
        "http://127.0.0.1:8200", "http://localhost:8200",
    ])
    # /api/llm-proxy 只允许这些后缀域名或 IP；留空时只放行公网地址
    proxy_allow_hosts: list[str] = Field(default_factory=list)
    alert_webhook: str = ""


class ComputeSourceCfg(BaseModel):
    model_config = ConfigDict(extra="allow")
    label: str = ""
    desc: str = ""
    connectors: dict[str, Any] = Field(default_factory=dict)
    presets: list[dict[str, Any]] = Field(default_factory=list)


class ConnectorCfg(BaseModel):
    model_config = ConfigDict(extra="allow")
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    timeout: float = 120.0
    workflow: str = ""
    video_workflow: str = ""
    video_base_url: str = ""  # 视频预设可自带独立 ComfyUI 地址；空则回退 base_url
    voice: str = ""
    provider: str = ""


class TenantCfg(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str = ""
    connectors: dict[str, Any] = Field(default_factory=dict)
    limits: dict[str, int] = Field(default_factory=dict)


class Config(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    app: AppCfg = Field(default_factory=AppCfg)
    pools: dict[str, int] = Field(default_factory=lambda: {"gpu": 1, "cpu": 2, "net": 4})
    connectors: dict[str, ConnectorCfg] = Field(default_factory=dict)
    compute_sources: dict[str, ComputeSourceCfg] = Field(default_factory=dict)
    tenants: dict[str, TenantCfg] = Field(default_factory=dict)
    routing: RoutingCfg = Field(default_factory=RoutingCfg)
    security: SecurityCfg = Field(default_factory=SecurityCfg)
    root: Path = Path(".")
    overlay_path: Path | None = None

    @classmethod
    def load(cls, path: str | Path) -> "Config":
        p = Path(path).expanduser().resolve()
        raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        overlay = p.parent / "runtime.yaml"
        if overlay.exists():
            raw = deep_merge(raw, yaml.safe_load(overlay.read_text(encoding="utf-8")) or {})
        raw["root"] = p.parent.parent
        cfg = cls(**raw)
        cfg.overlay_path = overlay
        if os.getenv("XINGHE_MOCK") is not None:
            cfg.app.mock = os.getenv("XINGHE_MOCK") not in ("0", "false", "False")
        if os.getenv("XINGHE_DATA_DIR"):
            cfg.app.data_dir = os.getenv("XINGHE_DATA_DIR", cfg.app.data_dir)
        if os.getenv("XINGHE_AUTH_TOKEN"):
            cfg.security.auth_token = os.getenv("XINGHE_AUTH_TOKEN", "")
        if os.getenv("XINGHE_ALERT_WEBHOOK"):
            cfg.security.alert_webhook = os.getenv("XINGHE_ALERT_WEBHOOK", "")
        return cfg

    @property
    def data_path(self) -> Path:
        p = Path(self.app.data_dir)
        p = p if p.is_absolute() else (self.root / p)
        ensure_dir(p)
        return p

    def resolve(self, rel: str) -> Path:
        p = Path(rel)
        return p if p.is_absolute() else (self.root / p)

    def tenant(self, tenant_id: str) -> TenantCfg:
        return self.tenants.get(tenant_id) or TenantCfg(name=tenant_id)

    def tenant_limit(self, tenant_id: str) -> int:
        limits = self.tenant(tenant_id).limits or {}
        default = int(getattr(self.app, "default_tenant_concurrency", 1))
        return max(1, int(limits.get("concurrent_runs", default)))

    def queue_limit(self, tenant_id: str) -> int:
        limits = self.tenant(tenant_id).limits or {}
        default = int(getattr(self.app, "max_queue_per_tenant", 3))
        return max(1, int(limits.get("queue_size", default)))

    def connector(self, tenant_id: str, name: str) -> ConnectorCfg:
        base = self.connectors.get(name)
        base_d = base.model_dump() if base else {}
        ov = self.tenant(tenant_id).connectors.get(name, {})
        return ConnectorCfg(**deep_merge(base_d, ov))

    def apply_source(self, key: str, preset_id: str | None = None) -> None:
        src = self.compute_sources.get(key)
        if src is None:
            raise KeyError(f"没有这套算力来源：{key}")
        payload = src.connectors or {}
        chosen = ""
        if preset_id:
            for pr in src.presets or []:
                if pr.get("id") == preset_id:
                    payload = pr.get("connectors") or {}
                    chosen = preset_id
                    break
            else:
                raise KeyError(f"这一档里没有这套预设：{preset_id}")
        for name, val in payload.items():
            self.connectors[name] = ConnectorCfg(**(val or {}))
        self.app.compute_source = key
        self.app.compute_preset = chosen

    def upsert_preset(self, key: str, preset: dict) -> dict:
        src = self.compute_sources.get(key)
        if src is None:
            raise KeyError(f"没有这套算力来源：{key}")
        name = str(preset.get("name") or "").strip()
        if not name:
            raise ValueError("预设得有名字，比如「家里 3080Ti」")
        conns = preset.get("connectors") or {}
        if not isinstance(conns, dict) or not conns:
            raise ValueError("预设里至少要有一段连接器地址")
        clean = {}
        for cname, val in conns.items():
            if not isinstance(val, dict):
                continue
            cur = dict((src.connectors or {}).get(cname) or {})
            cur.update({k: v for k, v in val.items() if v is not None})
            clean[cname] = cur
        pid = str(preset.get("id") or "").strip() or f"p{uuid.uuid4().hex[:6]}"
        item = {"id": pid, "name": name, "connectors": clean,
                "note": str(preset.get("note") or "")}
        lst = list(src.presets or [])
        for i, old in enumerate(lst):
            if old.get("id") == pid:
                lst[i] = item
                break
        else:
            lst.append(item)
        src.presets = lst
        return item

    def delete_preset(self, key: str, preset_id: str) -> bool:
        src = self.compute_sources.get(key)
        if src is None:
            raise KeyError(f"没有这套算力来源：{key}")
        before = len(src.presets or [])
        src.presets = [p for p in (src.presets or []) if p.get("id") != preset_id]
        if self.app.compute_preset == preset_id:
            self.app.compute_preset = ""
        return len(src.presets) != before

    def save_overlay(self) -> str:
        p = self.overlay_path or (self.root / "config" / "runtime.yaml")
        data = {
            "app": {
                "name": self.app.name,
                "version": self.app.version,
                "mock": self.app.mock,
                "compute_source": self.app.compute_source,
                "max_retries": self.app.max_retries,
                "node_timeout": self.app.node_timeout,
                "human_review": self.app.human_review,
                "compute_preset": self.app.compute_preset,
                "max_concurrent_runs": self.app.max_concurrent_runs,
            },
            "pools": dict(self.pools),
            "connectors": {k: v.model_dump() for k, v in self.connectors.items()},
            "compute_sources": {k: v.model_dump() for k, v in self.compute_sources.items()},
            "routing": self.routing.model_dump(),
            "security": self.security.model_dump(),
        }
        ensure_dir(p.parent)
        p.write_text(
            "# 由总控台「参数设置」面板自动写入，改完重启即生效\n"
            + yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        self.overlay_path = p
        return str(p)
