"""底座 HTTP + WebSocket 服务（v0.6）。

新增：计划预览、晨报、step 账本、记忆、告警、可选 Bearer 鉴权、代理域名白名单。
"""
from __future__ import annotations

import asyncio
import hmac
import ipaddress
import json
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from core.config import Config, ConnectorCfg
from core.compute_share import ComputeShare
from core.engine import Engine
from core.guide import GuideAssistant, probe as guide_probe
from core.guide_secrets import GuideSecrets, configured as guide_writable
from core.platform_access import GuideAccess
from core.tenant import (
    ADMIN_ID, DEFAULT_ID, TenantError, is_admin, new_client_id, resolve_tenant, scope_guard,
)

CONFIG_PATH = os.getenv("XINGHE_CONFIG", str(Path(__file__).parent.parent / "config" / "base.yaml"))
config = Config.load(CONFIG_PATH)
engine = Engine(config)
# 三网页共用的算力配置（URL / Key 只在这一处填写）
compute_share = ComputeShare(engine.storage)
# 引导助手：平台算力只在这里服务「对接引导」，不参与正文生产。
guide_access = GuideAccess(engine.storage)
guide_secrets = GuideSecrets(engine.storage, ADMIN_ID)
guide = GuideAssistant(config, guide_secrets, guide_access)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await engine.start()
    yield
    await engine.close()


app = FastAPI(title=f"{config.app.name} API", version=config.app.version, lifespan=lifespan)
_cors_kwargs: dict = {"allow_methods": ["*"], "allow_headers": ["*"],
                      "expose_headers": ["*"]}
if config.security.allowed_origins:
    _cors_kwargs["allow_origins"] = list(config.security.allowed_origins)
# v0.8：漫流主站及其子域（编导台/画布/剪辑台独立部署）跨域访问总控台 API
_origin_regex = str(os.getenv("XINGHE_CORS_REGEX", "") or "").strip()
if not _origin_regex:
    _origin_regex = r"^https?://([a-z0-9-]+\.)*manflows\.(com|cn)(:\d+)?$"
_cors_kwargs["allow_origin_regex"] = _origin_regex
app.add_middleware(CORSMiddleware, **_cors_kwargs)


# 全局管理接口：只有管理员 token 能调用（配置、行业包、记忆、管理视图）
ADMIN_PATHS = (
    "/config", "/packs", "/memory", "/admin", "/api/llm-proxy",
)


def _is_admin_path(path: str) -> bool:
    if path.startswith("/studio/"):
        return False
    return any(path == p or path.startswith(p + "/") for p in ADMIN_PATHS)


@app.middleware("http")
async def auth_guard(request: Request, call_next):
    """v0.8 开放试用：普通接口人人可用，但身份被解析并注入 request.state；
    全局管理接口必须带管理员 token。"""
    path = request.url.path
    public = {"/health", "/dashboard", "/docs", "/openapi.json", "/redoc"}
    is_public = path in public or path.startswith("/docs/")
    # 身份解析（含签名校验）：公开路径也要解析，/api/identity 才能回显真实 client_id
    try:
        tid, adm = resolve_tenant(request)
    except TenantError as e:
        return JSONResponse(status_code=403, content={"detail": str(e)})
    # config 里的 auth_token 也视为管理员凭据（兼容 v0.6 配置方式）
    site_token = str(config.security.auth_token or "")
    if site_token:
        supplied = request.headers.get("authorization", "")
        if supplied == f"Bearer {site_token}" or request.query_params.get("token") == site_token:
            adm = True
            tid = ADMIN_ID
    request.state.tenant_id = tid
    request.state.is_admin = adm
    if is_public:
        return await call_next(request)
    # 兼容 v0.6：设了 auth_token 时，所有非公开接口都要 Bearer token（全站保护模式）
    # 开放试用：不设 auth_token，只设 XINGHE_TENANT_SECRET，则靠匿名身份隔离
    if site_token and not adm:
        supplied = request.headers.get("authorization", "")
        if supplied != f"Bearer {site_token}" and request.query_params.get("token") != site_token:
            # 带 X-Client-Id 的匿名试用请求在开放模式放行；全站保护模式下拒绝
            if not request.headers.get("x-client-id"):
                return JSONResponse(status_code=401, content={"detail": "需要 Bearer token"})
    # /files/{run_id}/... 静态产物必须校验归属，防止猜 id 下载他人图片/视频
    if path.startswith("/files/"):
        parts = path.split("/")
        run_id = parts[2] if len(parts) > 2 else ""
        if run_id:
            meta = engine.storage.get(run_id)
            if not meta:
                return JSONResponse(status_code=404, content={"detail": "文件不存在"})
            if not adm and meta.get("tenant_id") != tid:
                return JSONResponse(status_code=403, content={"detail": "无权访问其他用户的产物"})
    # 管理员 token 优先级：配置了 token 时，全局管理接口必须校验
    admin_token = str(config.security.auth_token or os.getenv("XINGHE_AUTH_TOKEN", "") or "")
    if _is_admin_path(path) and admin_token:
        supplied = request.headers.get("authorization", "")
        if supplied != f"Bearer {admin_token}" and request.query_params.get("admin_token") != admin_token:
            return JSONResponse(status_code=401, content={"detail": "该接口需要管理员 token"})
    return await call_next(request)


# v0.8：公网子路径挂载支持。设置 XINGHE_PATH_PREFIX=/control 后，
# 形如 /control/runs、/control/files/xxx 的请求会被改写成 /runs、/files/xxx，
# 后端 43 个路由无需任何改动；本地直连（不带前缀）也照常工作。
# 该中间件后注册 → 位于 auth_guard 外层 → 最先执行，后续逻辑看到干净路径。
_PATH_PREFIX = (os.getenv("XINGHE_PATH_PREFIX", "") or "").strip().rstrip("/")
if _PATH_PREFIX and not _PATH_PREFIX.startswith("/"):
    _PATH_PREFIX = "/" + _PATH_PREFIX


class PathPrefixStripASGI:
    """ASGI 级：HTTP 与 WebSocket 握手都剥前缀（@app.middleware('http') 不覆盖 WS）。"""

    def __init__(self, asgi_app):
        self.asgi_app = asgi_app

    async def __call__(self, scope, receive, send):
        if _PATH_PREFIX and scope.get("type") in ("http", "websocket"):
            p = scope.get("path", "")
            if p.startswith(_PATH_PREFIX + "/") or p == _PATH_PREFIX:
                scope["path"] = p[len(_PATH_PREFIX):] or "/"
                raw = scope.get("raw_path", b"")
                if raw:
                    scope["raw_path"] = raw[len(_PATH_PREFIX.encode()):] or b"/"
        await self.asgi_app(scope, receive, send)


app.add_middleware(PathPrefixStripASGI)


def tenant_of(request: Request) -> tuple[str, bool]:
    return getattr(request.state, "tenant_id", DEFAULT_ID), bool(getattr(request.state, "is_admin", False))


def guard_run(request: Request, run_id: str) -> dict:
    """校验当前身份能否访问该 run，返回 run 记录。"""
    tid, adm = tenant_of(request)
    run = engine.storage.get(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="任务不存在")
    try:
        scope_guard(tid, adm, resource_tenant=run.get("tenant_id"))
    except TenantError as e:
        raise HTTPException(status_code=403, detail=str(e))
    return run


_runs_dir = config.data_path / "runs"
_runs_dir.mkdir(parents=True, exist_ok=True)
app.mount("/files", StaticFiles(directory=str(_runs_dir)), name="files")
_web_dir = Path(__file__).parent.parent / "web"
for _name in ("creative", "canvas"):
    _d = _web_dir / _name
    _d.mkdir(parents=True, exist_ok=True)
    app.mount(f"/studio/{_name}", StaticFiles(directory=str(_d), html=True), name=f"studio_{_name}")


def _blocked_proxy_hosts() -> set[str]:
    """代理黑名单：平台引导算力所在的域名，绝不能被当成跳板探测。

    域名从管理员加密配置里解析，前端/普通用户无法得知或更改。
    """
    blocked: set[str] = set()
    try:
        base = (guide_secrets.load().get("base_url") or "").strip()
        if base:
            h = urlparse(base).hostname
            if h:
                blocked.add(str(h).lower())
    except Exception:
        pass
    return blocked


def _safe_target(target: str) -> bool:
    try:
        u = urlparse(target)
    except Exception:
        return False
    if u.scheme not in ("http", "https") or not u.hostname:
        return False
    host = str(u.hostname).lower()
    if host in _blocked_proxy_hosts():
        return False
    allowed = [str(x).lower() for x in config.security.proxy_allow_hosts]
    if any(host == a or host.endswith("." + a.lstrip(".")) for a in allowed):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                    or ip.is_reserved or ip.is_unspecified)
    except ValueError:
        return True


# 工作台可回写的字段白名单：只允许改产物内容，不允许动 run 状态 / 计费 / 路径
INBOX_WRITABLE = {
    "title", "premise", "outline", "setting", "episodes", "script",
    "asset_prompts", "video_prompts", "shots", "image_prompts",
}


def _inbox_rev(state: dict, run: dict) -> int:
    return int((state or {}).get("inbox_rev") or (run or {}).get("inbox_rev") or 0)


@app.get("/studio/inbox/{run_id}")
async def studio_inbox(request: Request, run_id: str):
    guard_run(request, run_id)
    data = await engine.read_state(run_id)
    run, state = data["run"] or {}, data["state"] or {}
    root = Path(run.get("out_dir") or "")
    files: dict[str, list[str]] = {"images": [], "audios": [], "videos": []}
    for kind, sub in (("images", "images"), ("audios", "audio"), ("videos", "videos")):
        d = root / sub
        if d.exists():
            files[kind] = [f"/files/{run_id}/{sub}/{p.name}" for p in sorted(d.iterdir()) if p.is_file()]
    # 资产图 / 镜头视频也走 state 里的 artifact 记录，带上编号元信息给画布建节点用
    assets = state.get("assets") or []
    videos = state.get("videos") or []
    try:
        pack = engine.registry.get(str(run.get("pack_id") or ""))
        stations = getattr(pack, "stations", []) or []
    except Exception:
        stations = []
    return {
        "run_id": run_id, "pack_id": run.get("pack_id"), "status": run.get("status"),
        "rev": _inbox_rev(state, run),
        "prompt": run.get("prompt", ""),
        "title": state.get("title", ""), "style": state.get("style", ""),
        # 十工位产物
        "premise": state.get("premise", {}), "outline": state.get("outline", {}),
        "setting": state.get("setting", {}), "episodes": state.get("episodes", []),
        "script": state.get("script", {}), "asset_prompts": state.get("asset_prompts", []),
        "assets": assets, "video_prompts": state.get("video_prompts", []),
        "videos": videos, "package": state.get("package", {}),
        # 旧包兼容字段
        "shots": state.get("shots", []), "image_prompts": state.get("image_prompts", []),
        "images": files["images"], "audios": files["audios"],
        "image_files": files["images"], "video_files": files["videos"], "audio_files": files["audios"],
        "manifest": f"/files/{run_id}/manifest.json", "preview": f"/files/{run_id}/preview.html",
        "quality": state.get("quality", {}),
        "stations": stations,
    }


class InboxWriteIn(BaseModel):
    field: str
    value: object
    source: str = "canvas"
    note: str = ""


@app.post("/studio/inbox/{run_id}")
async def studio_inbox_write(request: Request, run_id: str, body: InboxWriteIn):
    """编辑台/画布把改后的产物写回本单。字段白名单 + 版本戳，写入后广播给另外两端。"""
    guard_run(request, run_id)
    if body.field not in INBOX_WRITABLE:
        raise HTTPException(status_code=400, detail=f"字段不可写：{body.field}")
    data = await engine.read_state(run_id)
    run, state = data["run"] or {}, data["state"] or {}
    if not run:
        raise HTTPException(status_code=404, detail="任务不存在")
    root = Path(run.get("out_dir") or "")
    root.mkdir(parents=True, exist_ok=True)
    state[body.field] = body.value
    state["inbox_rev"] = _inbox_rev(state, run) + 1
    state.setdefault("notes", []).append(
        f"[{body.source}] 修改 {body.field}" + (f"：{body.note}" if body.note else "")
    )
    # 直接改写 state.json 本体，保证断点续跑 / 下游工位读到的是新值
    try:
        (root / "state.json").write_text(
            json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"写入失败：{type(e).__name__}: {e}")
    engine.bus.publish({
        "type": "event", "event": "inbox_update", "run_id": run_id,
        "field": body.field, "rev": state["inbox_rev"], "source": body.source,
        "level": "info", "message": f"工作台回写 {body.field}（来源 {body.source}）",
    })
    return {"ok": True, "run_id": run_id, "field": body.field, "rev": state["inbox_rev"]}


class RunIn(BaseModel):
    pack_id: str = ""
    prompt: str = ""
    tenant_id: str = "demo"
    options: dict = Field(default_factory=dict)
    plan: dict | None = None
    priority: int = 0


class PlanIn(BaseModel):
    prompt: str = Field(..., description="一句话需求")
    tenant_id: str = "demo"
    options: dict = Field(default_factory=dict)


class ResumeIn(BaseModel):
    payload: dict = Field(default_factory=dict)


class ConfigIn(BaseModel):
    app: dict = Field(default_factory=dict)
    pools: dict = Field(default_factory=dict)
    connectors: dict = Field(default_factory=dict)
    routing: dict = Field(default_factory=dict)
    security: dict = Field(default_factory=dict)


class SourceIn(BaseModel):
    source: str
    preset: str = ""


class PresetIn(BaseModel):
    source: str
    id: str = ""
    name: str
    note: str = ""
    connectors: dict = Field(default_factory=dict)


class SetupProbeIn(BaseModel):
    kind: str                      # llm / comfy / tts
    base_url: str
    api_key: str = ""


class SetupParseIn(BaseModel):
    text: str


class SetupFixIn(BaseModel):
    result: dict


class GuideSecretIn(BaseModel):
    base_url: str
    api_key: str = ""
    model: str = ""


class RedoIn(BaseModel):
    station: str = ""


_MARK = "••••••"


def _mask_key(key: str) -> str:
    if not key:
        return ""
    return _MARK if len(key) <= 8 else f"{key[:4]}{_MARK}{key[-4:]}"


def _connector_view(c) -> dict:
    d = c.model_dump()
    if d.get("api_key"):
        d["api_key"] = _mask_key(d["api_key"])
        d["api_key_set"] = True
    else:
        d["api_key_set"] = False
    return d


def _config_view() -> dict:
    return {
        "app": {k: getattr(config.app, k) for k in (
            "name", "version", "mock", "compute_source", "max_retries", "node_timeout",
            "human_review", "data_dir", "max_concurrent_runs")},
        "pools": engine.pools.snapshot(),
        "connectors": {k: _connector_view(v) for k, v in config.connectors.items()},
        "compute_preset": config.app.compute_preset,
        "routing": config.routing.model_dump(),
        "security": {
            "auth_token_set": bool(config.security.auth_token),
            "allowed_origins": config.security.allowed_origins,
            "proxy_allow_hosts": config.security.proxy_allow_hosts,
            "alert_webhook_set": bool(config.security.alert_webhook),
        },
        "sources": {
            k: {"label": v.label or k, "desc": v.desc,
                "connectors": list((v.connectors or {}).keys()),
                "presets": [{"id": p.get("id", ""), "name": p.get("name", ""),
                             "note": p.get("note", ""),
                             "connectors": {cn: _connector_view(ConnectorCfg(**((p.get("connectors") or {}).get(cn) or {})))
                                            for cn in (p.get("connectors") or {})}}
                            for p in (v.presets or [])]}
            for k, v in config.compute_sources.items()
        },
        "sources_detail": {
            k: {name: _connector_view(ConnectorCfg(**(val or {})))
                for name, val in (v.connectors or {}).items()}
            for k, v in config.compute_sources.items()
        },
        "config_file": CONFIG_PATH, "overlay_file": str(config.overlay_path or ""),
        "packs": [{"id": p["id"], "name": p["name"]} for p in engine.registry.list()],
    }


@app.api_route("/api/llm-proxy", methods=["GET", "POST"])
async def llm_proxy(target: str, request: Request):
    import httpx
    if not _safe_target(target):
        raise HTTPException(status_code=400, detail="target 不在允许范围（私网地址或被拦截）")
    body = await request.body()
    headers = {}
    for k in ("content-type", "authorization", "x-api-key", "accept"):
        v = request.headers.get(k)
        if v:
            headers[k] = v
    client = httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=15.0))
    try:
        req = client.build_request(request.method, target, content=body or None, headers=headers)
        r = await client.send(req, stream=True)
    except Exception as e:
        await client.aclose()
        raise HTTPException(status_code=502, detail=f"上游连不上：{type(e).__name__}: {e}")
    if r.status_code >= 400:
        raw = await r.aread()
        await r.aclose()
        await client.aclose()
        return JSONResponse(status_code=r.status_code,
                            content={"error": f"上游 {r.status_code}",
                                     "detail": raw[:400].decode("utf-8", "ignore")})
    ctype = r.headers.get("content-type", "application/json")

    async def gen():
        try:
            async for chunk in r.aiter_raw():
                yield chunk
        finally:
            await r.aclose()
            await client.aclose()

    return StreamingResponse(gen(), media_type=ctype)


# ---------- v0.8 开放试用：身份 / 租户配置 / 错误上报 / 管理员 ----------

class IdentityIn(BaseModel):
    client_id: str = ""


@app.get("/api/identity")
async def api_identity(request: Request):
    """前端首次打开调用：没带身份时发一个新的 client_id，带了的原样回显。"""
    tid, adm = tenant_of(request)
    secret = str(os.getenv("XINGHE_TENANT_SECRET", "") or "")
    from core.tenant import sign_client_id
    token = (sign_client_id(tid, secret) if secret else tid)
    return {"client_id": tid, "client_token": token, "is_admin": adm,
            "signed": bool(secret)}


class TenantConfigIn(BaseModel):
    name: str = "connectors"
    payload: dict = Field(default_factory=dict)


@app.get("/api/my-config")
async def my_config(request: Request):
    tid, adm = tenant_of(request)
    secret = str(os.getenv("XINGHE_TENANT_SECRET", "") or "")
    from core.tenant import sign_client_id
    saved = engine.storage.tenant_config_get(tid, "connectors") or {}
    # 敏感字段只回显是否已设置，绝不回明文
    safe = {}
    for name, cfg in saved.items():
        if not isinstance(cfg, dict):
            continue
        c = dict(cfg)
        if c.get("api_key"):
            c["api_key"] = "__set__"
        safe[name] = c
    return {"client_id": tid,
            "client_token": sign_client_id(tid, secret) if secret else tid,
            "configs": safe, "is_admin": adm}


@app.post("/api/my-config")
async def save_my_config(request: Request, body: TenantConfigIn):
    tid, adm = tenant_of(request)
    if body.name != "connectors":
        raise HTTPException(status_code=400, detail="只允许保存 connectors")
    if not body.payload:
        raise HTTPException(status_code=400, detail="配置为空")
    # 合并到已有配置：留空的 key 保留原值（前端 __set__ 表示不改）
    merged = engine.storage.tenant_config_get(tid, "connectors") or {}
    for name, cfg in body.payload.items():
        if not isinstance(cfg, dict):
            continue
        old = dict(merged.get(name) or {})
        for k, v in cfg.items():
            if k == "api_key" and v == "__set__":
                continue
            if v == "" and k in ("api_key", "base_url"):
                continue
            old[k] = v
        merged[name] = old
    engine.storage.tenant_config_set(tid, "connectors", merged)
    return {"ok": True, "saved": list(merged.keys())}


@app.delete("/api/my-config")
async def clear_my_config(request: Request):
    tid, adm = tenant_of(request)
    engine.storage.tenant_config_delete(tid, "connectors")
    return {"ok": True}


class ComputeShareIn(BaseModel):
    payload: dict = Field(default_factory=dict)


@app.get("/api/compute/share")
async def get_compute_share(request: Request):
    """三网页共用的算力配置：本人可读，明文只在 HTTPS 响应里出现。"""
    tid, adm = tenant_of(request)
    cfg = compute_share.get(tid)
    cfg["client_id"] = tid
    return cfg


@app.post("/api/compute/share")
async def save_compute_share(request: Request, body: ComputeShareIn):
    """总控台「算力配置」页保存：整包加密落 NAS SQLite，重启不丢。"""
    tid, adm = tenant_of(request)
    if not body.payload:
        raise HTTPException(status_code=400, detail="配置为空")
    cfg = compute_share.save(tid, body.payload)
    return {"ok": True, "updated_at": cfg["updated_at"]}


@app.delete("/api/compute/share")
async def clear_compute_share(request: Request):
    tid, adm = tenant_of(request)
    compute_share.clear(tid)
    return {"ok": True}


class ClientErrorIn(BaseModel):
    message: str = ""
    stack: str = ""
    url: str = ""
    level: str = "error"
    ua: str = ""
    run_id: str = ""


@app.post("/api/client-error")
async def client_error(request: Request, body: ClientErrorIn):
    tid, adm = tenant_of(request)
    engine.storage.client_error(
        tenant_id=tid, run_id=body.run_id, level=body.level, message=body.message,
        stack=body.stack, url=body.url, ua=body.ua or request.headers.get("user-agent", ""),
    )
    return {"ok": True}


@app.get("/admin/overview")
async def admin_overview(request: Request):
    tid, adm = tenant_of(request)
    if not adm:
        raise HTTPException(status_code=403, detail="需要管理员 token")
    return {
        "usage": engine.storage.usage(limit=200),
        "queue": engine.storage.queue_size(),
        "pools": engine.pools.snapshot(),
        "runs": [{"run_id": r["run_id"], "tenant_id": r["tenant_id"], "status": r["status"],
                  "step": r.get("step"), "error": (r.get("error") or "")[:300],
                  "created_at": r.get("created_at")}
                 for r in engine.storage.list(limit=200)],
        "alerts": engine.storage.alerts(limit=100),
        "client_errors": engine.storage.client_errors(limit=100),
    }


@app.get("/health")
async def health():
    return {"ok": True, "name": config.app.name, "version": config.app.version,
            "mock": config.app.mock, "pools": engine.pools.snapshot(),
            "packs": [p["id"] for p in engine.registry.list()],
            "queue": engine.storage.queue_size()}


@app.get("/status")
async def status():
    return engine.snapshot()


@app.get("/pools")
async def pools():
    return engine.pools.snapshot()


@app.get("/")
async def root():
    """根路径自动跳转到总控台（兼容 /control 与 /control/ 访问）。"""
    return RedirectResponse(url=f"{_PATH_PREFIX}/dashboard")


@app.get("/dashboard", response_class=HTMLResponse)
async def dashboard():
    html = (Path(__file__).parent / "dashboard.html").read_text(encoding="utf-8")
    token = str(config.security.auth_token or "")
    if token:
        inject = (
            "<script>(function(){var t=" + json.dumps(token) + ";"
            "var of=window.fetch;window.fetch=function(u,o){o=o||{};if(typeof u==='string'&&u.charAt(0)==='/')"
            "{o.headers=Object.assign({},o.headers,{Authorization:'Bearer '+t});}return of(u,o);};"
            "var OW=window.WebSocket;window.WebSocket=function(u,p){if(String(u).indexOf('/ws/tasks')>=0)"
            "{u+=String(u).indexOf('?')>=0?'&token=':'?token=';u+=encodeURIComponent(t);}return new OW(u,p);};"
            "window.XINGHE_TOKEN=t;})();</script>"
        )
        html = html.replace("<head>", "<head>" + inject, 1)
    return HTMLResponse(html)


# ---------------------------------------------------------------- 参数面板
@app.get("/config")
async def get_config(request: Request):
    tid, adm = tenant_of(request)
    view = _config_view()
    if adm:
        return view
    # 普通用户：连接器用「全局默认 + 自己覆盖」合成，key 只显示是否已设置
    overrides = engine.storage.tenant_config_get(tid, "connectors") or {}
    from core.config import deep_merge
    for name, ov in overrides.items():
        base = (view.get("connectors") or {}).get(name) or {}
        merged = deep_merge(base, ov)
        if ov.get("api_key"):
            merged["api_key"] = "__set__"
            merged["api_key_set"] = True
        view.setdefault("connectors", {})[name] = merged
    # 不暴露全局安全配置、三档模板地址、预置地址（防止任何内置地址从接口外泄）
    view["security"] = {"auth_token_set": False, "allowed_origins": [],
                        "proxy_allow_hosts": [], "alert_webhook_set": False}
    view.pop("sources_detail", None)
    # 连接器只保留用户自己覆盖过的地址；未覆盖的通道不回显全局地址
    for name, item in (view.get("connectors") or {}).items():
        if name not in overrides:
            item["base_url"] = ""
            item["workflow"] = ""
            item["video_workflow"] = ""
    for src in (view.get("sources") or {}).values():
        for pr in src.get("presets") or []:
            for c in (pr.get("connectors") or {}).values():
                c["base_url"] = ""
    view["saved_to"] = "私有配置（仅自己可见）"
    return view


@app.patch("/config")
async def patch_config(request: Request, body: ConfigIn):
    tid, adm = tenant_of(request)
    if not adm:
        # 普通用户只允许改自己的连接器；其余全局设置忽略
        overrides = engine.storage.tenant_config_get(tid, "connectors") or {}
        saved = []
        for name, fields in (body.connectors or {}).items():
            if not isinstance(fields, dict):
                continue
            old = dict(overrides.get(name) or {})
            for k, v in fields.items():
                if k == "api_key" and (v == _MARK or v == "__set__" or _MARK in str(v)):
                    continue
                if k == "api_key_set":
                    continue
                if v == "" and k in ("api_key", "base_url"):
                    continue
                old[k] = v
            overrides[name] = old
            saved.append(name)
        if saved:
            engine.storage.tenant_config_set(tid, "connectors", overrides)
            engine.bus.publish({"type": "event", "event": "config.changed", "level": "info",
                                "msg": "你的算力配置已保存（仅自己可见）", "changed": saved})
        view = await get_config(request)
        view["saved_to"] = "私有配置（仅自己可见）"
        return view
    changed: list[str] = []
    if body.app:
        allowed = {"name", "mock", "compute_source", "max_retries", "node_timeout",
                   "human_review", "max_concurrent_runs"}
        for k, v in body.app.items():
            if k not in allowed:
                continue
            if k == "compute_source":
                try:
                    config.apply_source(str(v))
                except KeyError as e:
                    raise HTTPException(status_code=400, detail=str(e))
            elif k == "mock":
                config.app.mock = bool(v)
            elif k in ("max_retries", "node_timeout", "max_concurrent_runs"):
                setattr(config.app, k, max(1, int(v)))
            else:
                setattr(config.app, k, v)
            changed.append(f"app.{k}")
    if body.pools:
        sizes = {k: max(1, int(v)) for k, v in body.pools.items() if k in ("gpu", "cpu", "net")}
        if sizes:
            config.pools.update(sizes)
            engine.pools.resize(config.pools)
            changed.append("pools")
    if body.connectors:
        for name, fields in body.connectors.items():
            if not isinstance(fields, dict):
                continue
            cur = config.connectors.get(name)
            payload = cur.model_dump() if cur else {}
            for k, v in fields.items():
                if k == "api_key" and (v == _MARK or _MARK in str(v)):
                    continue
                if k == "api_key_set":
                    continue
                payload[k] = v
            config.connectors[name] = ConnectorCfg(**payload)
            changed.append(f"connectors.{name}")
    if body.routing:
        for k, v in body.routing.items():
            if hasattr(config.routing, k):
                setattr(config.routing, k, v)
                changed.append(f"routing.{k}")
    if body.security:
        for k in ("allowed_origins", "proxy_allow_hosts"):
            if k in body.security and isinstance(body.security[k], list):
                setattr(config.security, k, [str(x) for x in body.security[k]])
                changed.append(f"security.{k}")
    path = config.save_overlay()
    engine.bus.publish({"type": "event", "event": "config.changed", "level": "warn",
                        "msg": "参数已更新：" + ("、".join(changed) or "无变化"), "changed": changed})
    view = _config_view()
    view["saved_to"] = path
    return view


@app.post("/config/source")
async def set_source(body: SourceIn):
    try:
        config.apply_source(body.source, body.preset or None)
    except KeyError as e:
        raise HTTPException(status_code=400, detail=str(e))
    config.save_overlay()
    engine.bus.publish({"type": "event", "event": "config.changed", "level": "warn",
                        "msg": "算力来源切换为：" + body.source})
    return _config_view()


@app.post("/config/presets")
async def save_preset(body: PresetIn):
    try:
        item = config.upsert_preset(body.source, {"id": body.id, "name": body.name,
                                                  "note": body.note, "connectors": body.connectors})
    except (KeyError, ValueError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    config.save_overlay()
    return {"ok": True, "preset": item, "config": _config_view()}


@app.delete("/config/presets/{source}/{preset_id}")
async def remove_preset(source: str, preset_id: str):
    try:
        ok = config.delete_preset(source, preset_id)
    except KeyError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not ok:
        raise HTTPException(status_code=404, detail="没有这套预设")
    config.save_overlay()
    return {"ok": True, "config": _config_view()}


@app.get("/connectors/check")
async def check_connectors(request: Request):
    import httpx
    from core.config import deep_merge
    tid, adm = tenant_of(request)
    overrides = engine.storage.tenant_config_get(tid, "connectors") or {}
    out: dict[str, dict] = {}
    probes = {"llm": ("/models", "Strata / llama-server"),
              "comfy": ("/system_stats", "ComfyUI"), "tts": ("/health", "配音服务")}
    async with httpx.AsyncClient(timeout=6.0) as client:
        for name, (path, label) in probes.items():
            base_cfg = config.connector(tid, name).model_dump()
            c = ConnectorCfg(**deep_merge(base_cfg, overrides.get(name) or {}))
            base = (c.base_url or "").rstrip("/")
            item = {"name": name, "label": label, "base_url": base, "ok": False, "detail": ""}
            if config.app.mock:
                item.update({"ok": True, "detail": "模拟模式：跳过探测", "skipped": True})
                out[name] = item
                continue
            if not base:
                item["detail"] = "未配置地址"
                out[name] = item
                continue
            t0 = time.time()
            headers = {}
            if c.api_key:
                headers["Authorization"] = f"Bearer {c.api_key}"
            try:
                r = await client.get(base + path, headers=headers)
                item["status"] = r.status_code
                item["ok"] = r.status_code < 400
                if r.status_code in (401, 403):
                    item["detail"] = (f"HTTP {r.status_code}：鉴权失败，请在基座后台 → 连接器 → "
                                      "对应通道的「密钥」里填入 API Key 并保存")
                else:
                    item["detail"] = "在线" if item["ok"] else f"HTTP {r.status_code}"
            except Exception as e:
                item["detail"] = f"{type(e).__name__}: {e}"[:160]
            item["ms"] = int((time.time() - t0) * 1000)
            out[name] = item
    if not adm:
        # 普通用户只需状态，不需要回显探测地址（避免任何地址从接口外泄）
        for item in out.values():
            item.pop("base_url", None)
    return {"ok": all(v.get("ok") for v in out.values()), "mock": config.app.mock, "connectors": out}


# ---------------------------------------------------------------- 初始化引导（平台算力只服务这里）
@app.get("/setup/status")
async def setup_status(request: Request):
    """前端首次进入时查询：是否需要引导。不提平台算力，不提额度。"""
    tid, adm = tenant_of(request)
    st = guide_access.status(tid)
    return {"setup_done": st.get("connected", False),
            "probe_ready": True}


@app.post("/setup/probe")
async def setup_probe(body: SetupProbeIn, request: Request):
    """纯 HTTP 连通探测，不用 LLM。探测失败给出分类，供前端分级处理。"""
    tid, adm = tenant_of(request)
    r = await guide_probe(body.base_url, body.kind, api_key=body.api_key)
    return r


@app.post("/setup/parse")
async def setup_parse(body: SetupParseIn, request: Request):
    """把用户自然语言描述解析成配置草稿。用平台引导算力，有额度与断供约束。"""
    tid, adm = tenant_of(request)
    try:
        draft = await guide.parse_description(body.text, tid)
    except RuntimeError as e:
        return {"ok": False, "draft": {}, "message": str(e)}
    return {"ok": True, "draft": draft}


@app.post("/setup/fix-hint")
async def setup_fix_hint(body: SetupFixIn, request: Request):
    """把探测错误翻译成排查步骤。失败时回落到纯规则文案。"""
    tid, adm = tenant_of(request)
    from core.bootstrap import _rule_hint
    try:
        hint = await guide.fix_hint(body.result, tid)
    except RuntimeError:
        hint = _rule_hint(body.result)
    return {"ok": True, "hint": hint}


@app.post("/setup/connected")
async def setup_connected(request: Request):
    """用户已保存自有算力且探测通过：服务端永久断供引导助手，不可逆。"""
    tid, adm = tenant_of(request)
    guide_access.revoke(tid)
    return {"ok": True}


@app.get("/admin/guide-secret")
async def get_guide_secret(request: Request):
    tid, adm = tenant_of(request)
    if not adm:
        raise HTTPException(status_code=403, detail="需要管理员 token")
    return guide_secrets.status()


@app.post("/admin/guide-secret")
async def set_guide_secret(body: GuideSecretIn, request: Request):
    """管理员在后台填平台引导算力，加密落 NAS SQLite。前端只回是否设置。"""
    tid, adm = tenant_of(request)
    if not adm:
        raise HTTPException(status_code=403, detail="需要管理员 token")
    if not guide_writable():
        raise HTTPException(status_code=400, detail="未配置 XINGHE_GUIDE_SECRET，出于安全考虑拒绝保存密钥")
    try:
        return guide_secrets.save(base_url=body.base_url, api_key=body.api_key, model=body.model)
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.websocket("/ws/tasks")
async def ws_tasks(ws: WebSocket, cid: str | None = None, token: str | None = None):
    # v0.8：只订阅自己租户的事件；管理员 token 可看全部事件流
    secret = str(os.getenv("XINGHE_TENANT_SECRET", "") or "")
    admin_token = str(config.security.auth_token or os.getenv("XINGHE_AUTH_TOKEN", "") or "")
    is_adm = bool(admin_token and token == admin_token)
    tid = ADMIN_ID if is_adm else (cid or DEFAULT_ID)
    if secret and not is_adm and cid:
        from core.tenant import sign_client_id
        if "." in cid:
            raw, _, sig = cid.rpartition(".")
            if not hmac.compare_digest(sig, sign_client_id(raw, secret).rpartition(".")[2]):
                await ws.close(code=1008)
                return
            tid = raw
        else:
            await ws.close(code=1008)
            return
    await ws.accept()
    q = engine.bus.subscribe()
    try:
        await ws.send_json({"type": "hello", "ts": round(time.time(), 3), "snapshot": engine.snapshot()})
        while True:
            try:
                payload = await asyncio.wait_for(q.get(), timeout=2.0)
                if not is_adm and payload.get("tenant_id") not in (None, tid):
                    continue
                await ws.send_json(payload)
            except asyncio.TimeoutError:
                snap = engine.snapshot(recent=1)
                await ws.send_json({"type": "tick", "ts": round(time.time(), 3),
                                    "counts": snap["counts"], "pools": snap["pools"],
                                    "active": len(snap["active"]), "queue": snap["queue_size"]})
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        engine.bus.unsubscribe(q)


@app.get("/packs")
async def list_packs():
    return {"packs": engine.registry.list()}


# ---------- 行业包管理：可插拔是设计初衷，面板必须能增 / 删 / 复制 / 导入导出 ----------
_PACKS_ROOT = Path(__file__).parent.parent / "packs"
_BUILTIN_PACKS = {"manju", "manju_auto", "apparel"}


def _safe_pack_id(pid: str) -> str:
    import re as _re
    pid = str(pid or "").strip()
    if not _re.fullmatch(r"[a-z][a-z0-9_]{1,31}", pid):
        raise HTTPException(status_code=400, detail="包 ID 只能小写字母/数字/下划线，2-32 位，字母开头")
    return pid


def _pack_template(pid: str, name: str, desc: str, stations: list[str]) -> dict[str, str]:
    """生成一个可直接运行的最小行业包骨架：文本工位用 LLM，产物落 artifact。"""
    cls = "".join(x.capitalize() for x in pid.split("_")) + "State"
    sts = "\n".join(
        "  - id: {s}\n    name: {s}\n    en: {S}\n    group: 主流程\n    desc: AI 工位 {s}\n    pool: gpu\n    out: {s} 产物".format(s=s, S=s.upper())
        for s in stations
    )
    return {
        "pack.yaml": (
            f"id: {pid}\nname: {name}\nversion: 1.0.0\n"
            f"entry: graph:build\nstate: state:{cls}\n"
            f"description: {desc}\nrequires: [llm]\noptions:\n  human_review: false\n\nstations:\n{sts}\n"
            "apps: []\nis_default: false\n"
        ),
        "__init__.py": "",
        "state.py": (
            '"""自动生成的行业包状态。"""\nfrom __future__ import annotations\n\n'
            "from core.state import BaseState\n\n\n"
            f"class {cls}(BaseState, total=False):\n    outputs: dict\n"
        ),
        "graph.py": (
            '"""自动生成的行业包图：线性工位链 + 任意工位审核。"""\nfrom __future__ import annotations\n\n'
            "from langgraph.graph import END, START, StateGraph\n\n"
            "from core.review import review_gate\nfrom core.runtime import RunContext\n\n"
            "from . import nodes\nfrom .state import " + cls + "\n\n"
            f"BASE = {stations!r}\n\n\n"
            "def build(ctx: RunContext, options: dict | None = None, start: str | None = None) -> StateGraph:\n"
            "    options = options or {}\n    review_steps = set(options.get('review_steps') or [])\n"
            "    seq: list[str] = []\n    begin = BASE.index(start) if start in BASE else 0\n"
            "    for i, name in enumerate(BASE):\n        if i < begin:\n            continue\n"
            "        seq.append(name)\n        if name in review_steps:\n            seq.append(f'review_{name}')\n"
            f"    sg = StateGraph({cls})\n"
            "    for name in seq:\n"
            "        if name.startswith('review_'):\n            sg.add_node(name, review_gate(ctx, name[len('review_'):]))\n"
            "        else:\n            sg.add_node(name, getattr(nodes, name)(ctx))\n"
            "    sg.add_edge(START, seq[0])\n    for a, b in zip(seq, seq[1:]):\n        sg.add_edge(a, b)\n"
            "    sg.add_edge(seq[-1], END)\n    return sg\n"
        ),
        "nodes.py": (
            '"""自动生成的行业包工位：每步调 LLM 产出结构化文本并落 artifact。"""\n'
            "from __future__ import annotations\n\nimport json\n\nfrom core.decorators import step\n\n\n"
            "def _node(ctx, sid: str):\n"
            "    @step(ctx, sid, pool='gpu', timeout=900)\n"
            "    async def _run(state):\n"
            "        obj = await ctx.llm.chat_json([\n"
            "            {'role': 'system', 'content': '你是专业AI员工，严格输出JSON，不要客套话。'},\n"
            "            {'role': 'user', 'content': (\n"
            "                f'当前工位：{sid}。上游产物：{json.dumps(state.get(\"outputs\") or {}, ensure_ascii=False)}\\n'\n"
            "                f'本单指令：{state.get(\"user_prompt\") or \"\"}\\n'\n"
            "                '输出 JSON：{\"result\":\"本工位完整产物\"}'\n            )},\n"
            "        ], example={'result': ''}, max_tokens=3000)\n"
            "        p = ctx.out_path(f'{sid}.json')\n"
            "        p.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding='utf-8')\n"
            "        prev = dict(state.get('outputs') or {}); prev[sid] = obj\n"
            "        return {'outputs': prev, 'artifacts': [ctx.artifact(sid, p, name=sid)]}\n"
            "    return _run\n\n\n"
            + "\n\n".join(
                f"def {s}(ctx):\n    return _node(ctx, '{s}')\n" for s in stations
            )
        ),
    }


def _reload_registry():
    engine.registry.load_all(reload=True)


@app.post("/packs")
async def create_pack(body: dict):
    pid = _safe_pack_id(body.get("id"))
    d = _PACKS_ROOT / pid
    if d.exists():
        raise HTTPException(status_code=409, detail="包 ID 已存在")
    name = str(body.get("name") or pid)
    desc = str(body.get("description") or "由总控台面板新建的行业包")
    stations = [str(x).strip() for x in (body.get("stations") or []) if str(x).strip()]
    stations = [_safe_pack_id(x) for x in stations] or ["draft", "render", "publish"]
    if len(stations) > 12:
        raise HTTPException(status_code=400, detail="工位最多 12 个")
    try:
        d.mkdir(parents=True, exist_ok=True)
        for fn, content in _pack_template(pid, name, desc, stations).items():
            (d / fn).write_text(content, encoding="utf-8")
        _reload_registry()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"新建失败：{type(e).__name__}: {e}")
    return {"ok": True, "pack_id": pid, "stations": stations}


@app.post("/packs/{pack_id}/duplicate")
async def duplicate_pack(pack_id: str, body: dict | None = None):
    src = engine.registry.get(pack_id).dir
    new_id = _safe_pack_id((body or {}).get("new_id") or (pack_id + "_copy"))
    dst = _PACKS_ROOT / new_id
    if dst.exists():
        raise HTTPException(status_code=409, detail="目标包 ID 已存在")
    try:
        import shutil
        shutil.copytree(src, dst)
        import yaml
        mf = dst / "pack.yaml"
        m = yaml.safe_load(mf.read_text(encoding="utf-8")) or {}
        m["id"] = new_id
        m["name"] = str((body or {}).get("name") or (m.get("name", "") + "（副本）"))
        m["is_default"] = False
        mf.write_text(yaml.safe_dump(m, allow_unicode=True, sort_keys=False), encoding="utf-8")
        _reload_registry()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"复制失败：{type(e).__name__}: {e}")
    return {"ok": True, "pack_id": new_id}


@app.delete("/packs/{pack_id}")
async def delete_pack(pack_id: str):
    """物理删除仅保留给 API/管理员：内置包禁删，且删前备份。
    普通用户在面板里用的是「隐藏」（POST /packs/{id}/hide），不真正删文件。"""
    if pack_id in _BUILTIN_PACKS:
        raise HTTPException(status_code=400, detail="内置包不能删除（可复制后改，或直接隐藏）")
    d = _PACKS_ROOT / pack_id
    if not d.exists():
        raise HTTPException(status_code=404, detail="包不存在")
    try:
        import shutil
        backup = config.data_path / "deleted_packs" / f"{pack_id}_{int(time.time())}"
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(d, backup)
        shutil.rmtree(d)
        hidden = engine.registry._load_hidden()
        hidden.discard(pack_id)
        engine.registry.save_hidden(hidden)
        _reload_registry()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"删除失败：{type(e).__name__}: {e}")
    return {"ok": True, "pack_id": pack_id, "backup": str(backup)}


@app.post("/packs/{pack_id}/hide")
async def hide_pack(pack_id: str):
    """热插拔：把包从前端隐藏（不删文件、可随时恢复）。内置包同样可隐藏。"""
    packs = engine.registry.load_all()
    if pack_id not in packs:
        raise HTTPException(status_code=404, detail="包不存在")
    hidden = engine.registry._load_hidden()
    hidden.add(pack_id)
    engine.registry.save_hidden(hidden)
    # 隐藏的是主力包：自动把主力切到第一个仍可见的包，避免下单默认走隐藏包
    try:
        import yaml
        cur = next((p for p in packs.values() if p.is_default), None)
        if cur and cur.id == pack_id:
            cands = [p for p in packs.values() if p.id != pack_id and p.id not in hidden]
            # 优先切到同家族包（manju_auto ↔ manju），否则取第一个可见包
            base = pack_id.replace("_auto", "")
            nxt = next((p for p in cands if p.id == base or p.id.startswith(base + "_")
                        or base.startswith(p.id + "_")), None)
            if nxt is None:
                nxt = cands[0] if cands else None
            if nxt:
                for p in packs.values():
                    mf = p.dir / "pack.yaml"
                    m = yaml.safe_load(mf.read_text(encoding="utf-8")) or {}
                    want = bool(p.id == nxt.id)
                    if bool(m.get("is_default")) != want:
                        m["is_default"] = want
                        mf.write_text(yaml.safe_dump(m, allow_unicode=True, sort_keys=False), encoding="utf-8")
                push_note = f"主力已自动切到「{nxt.name}」"
            else:
                push_note = "没有其它可用包，主力暂缺"
        else:
            push_note = ""
    except Exception as e:
        push_note = f"切换主力失败：{e}"
    _reload_registry()
    return {"ok": True, "pack_id": pack_id, "hidden": True, "note": push_note}


@app.post("/packs/{pack_id}/unhide")
async def unhide_pack(pack_id: str):
    """恢复隐藏的包，前端重新可见、可下单。"""
    packs = engine.registry.load_all()
    if pack_id not in packs:
        raise HTTPException(status_code=404, detail="包不存在")
    hidden = engine.registry._load_hidden()
    hidden.discard(pack_id)
    engine.registry.save_hidden(hidden)
    _reload_registry()
    return {"ok": True, "pack_id": pack_id, "hidden": False}


@app.post("/packs/{pack_id}/default")
async def set_default_pack(pack_id: str):
    packs = engine.registry.load_all()
    if pack_id not in packs:
        raise HTTPException(status_code=404, detail="包不存在")
    try:
        import yaml
        for p in packs.values():
            mf = p.dir / "pack.yaml"
            m = yaml.safe_load(mf.read_text(encoding="utf-8")) or {}
            want = bool(p.id == pack_id)
            if bool(m.get("is_default")) != want:
                m["is_default"] = want
                mf.write_text(yaml.safe_dump(m, allow_unicode=True, sort_keys=False), encoding="utf-8")
        _reload_registry()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"设置默认失败：{type(e).__name__}: {e}")
    return {"ok": True, "default": pack_id}


@app.get("/packs/{pack_id}/export")
async def export_pack(pack_id: str):
    p = engine.registry.get(pack_id)
    import yaml
    files = {}
    for f in sorted(p.dir.rglob("*")):
        if f.is_file() and "__pycache__" not in f.parts:
            files[str(f.relative_to(p.dir))] = f.read_text(encoding="utf-8", errors="ignore")
    return {"id": pack_id, "manifest": yaml.safe_load((p.dir / "pack.yaml").read_text(encoding="utf-8")) or {},
            "files": files}


@app.post("/packs/import")
async def import_pack(body: dict):
    data = body.get("pack") or body
    pid = _safe_pack_id(data.get("id") or (data.get("manifest") or {}).get("id"))
    d = _PACKS_ROOT / pid
    if d.exists():
        raise HTTPException(status_code=409, detail="包 ID 已存在，先删除或改名")
    files = data.get("files") or {}
    if not isinstance(files, dict) or not files:
        raise HTTPException(status_code=400, detail="没有可导入的文件")
    try:
        d.mkdir(parents=True, exist_ok=True)
        for fn, content in files.items():
            rel = Path(str(fn))
            if ".." in rel.parts or rel.is_absolute():
                raise HTTPException(status_code=400, detail=f"非法文件路径：{fn}")
            target = d / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(content), encoding="utf-8")
        if not (d / "pack.yaml").exists():
            raise HTTPException(status_code=400, detail="导入内容缺 pack.yaml")
        _reload_registry()
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"导入失败：{type(e).__name__}: {e}")
    return {"ok": True, "pack_id": pid}


@app.post("/plan")
async def create_plan(request: Request, body: PlanIn):
    tid, adm = tenant_of(request)
    try:
        return await engine.plan(body.prompt, tid, body.options)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")


def _has_own_compute(tid: str) -> bool:
    """租户是否保存了自己的算力（任一通道有 base_url）。"""
    ov = engine.storage.tenant_config_get(tid, "connectors") or {}
    return any(isinstance(f, dict) and str(f.get("base_url", "")).strip()
               for f in ov.values())


@app.post("/runs")
async def create_run(request: Request, body: RunIn):
    tid, adm = tenant_of(request)
    if not body.prompt or not (body.pack_id or (body.plan or {}).get("pack_id")):
        raise HTTPException(status_code=400, detail="需要 prompt 和 pack_id（或带 pack_id 的 plan）")
    # 未接通自有算力的普通用户不能跑正文：引导阶段平台算力只做对接，不做生产。
    if not adm and not config.app.mock and not _has_own_compute(tid):
        raise HTTPException(status_code=400, detail="请先完成算力配置，再开始使用")
    pack_id = body.pack_id or body.plan["pack_id"]
    try:
        run_id = engine.submit(pack_id=pack_id, user_prompt=body.prompt,
                               tenant_id=tid, options=body.options,
                               priority=body.priority, plan=body.plan)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except RuntimeError as e:
        if "上限" in str(e):
            raise HTTPException(status_code=429, detail=str(e))
        raise HTTPException(status_code=500, detail=str(e))
    return {"run_id": run_id, "status": "queued", "poll": f"/runs/{run_id}"}


@app.get("/runs")
async def list_runs(request: Request, pack_id: str | None = None, limit: int = 50):
    tid, adm = tenant_of(request)
    # 管理员看全部；普通用户只能看自己的，忽略客户端传来的 tenant_id
    runs = engine.storage.list(tenant_id=None if adm else tid, pack_id=pack_id, limit=limit)
    names = {p["id"]: p["name"] for p in engine.registry.list()}
    for r in runs:
        r.setdefault("pack_name", names.get(r.get("pack_id"), r.get("pack_id")))
    return {"runs": runs}


@app.get("/runs/{run_id}")
async def get_run(request: Request, run_id: str):
    guard_run(request, run_id)
    data = await engine.read_state(run_id)
    return {"run": data["run"], "result": data["result"], "values": data["state"],
            "steps": data["steps"], "files": f"/files/{run_id}/"}


@app.get("/runs/{run_id}/steps")
async def get_steps(request: Request, run_id: str):
    guard_run(request, run_id)
    return {"run_id": run_id, "steps": engine.storage.steps(run_id)}


@app.get("/runs/{run_id}/logs")
async def get_logs(request: Request, run_id: str, limit: int = 200):
    run = guard_run(request, run_id)
    p = Path(run["out_dir"]) / "logs" / "run.jsonl"
    if not p.exists():
        return {"lines": []}
    return {"lines": p.read_text(encoding="utf-8").strip().splitlines()[-limit:]}


@app.post("/runs/{run_id}/cancel")
async def cancel_run(request: Request, run_id: str):
    guard_run(request, run_id)
    try:
        return await engine.cancel(run_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.post("/runs/{run_id}/redo")
async def redo_run(request: Request, run_id: str, body: RedoIn | None = None):
    guard_run(request, run_id)
    try:
        return engine.redo(run_id, (body.station if body else "") or "")
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.post("/runs/{run_id}/resume")
async def resume_run(request: Request, run_id: str, body: ResumeIn):
    guard_run(request, run_id)
    try:
        return await engine.resume(run_id, body.payload, background=True)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))


@app.get("/report")
async def report(date: str = ""):
    return engine.daily_report(date)


@app.get("/alerts")
async def alerts(limit: int = 100):
    return {"alerts": engine.storage.alerts(limit)}


@app.get("/artifacts/stats")
async def artifact_stats():
    return engine.artifacts.stats()


@app.get("/memory")
async def memory_list(scope: str = "", prefix: str = "", limit: int = 20):
    return {"items": engine.memory.recall(scope, prefix, limit)}


@app.post("/memory")
async def memory_put(body: dict):
    engine.memory.remember(str(body.get("scope") or "user"), str(body.get("key") or ""),
                           body.get("value"))
    return {"ok": True}


@app.exception_handler(Exception)
async def on_error(request, exc):
    return JSONResponse(status_code=500, content={"ok": False, "error": f"{type(exc).__name__}: {exc}"})
