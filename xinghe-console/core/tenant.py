"""匿名租户身份（开放试用版）。

设计要点：
- 无登录：浏览器自动生成 client_id（UUID）存 localStorage，作为 tenant_id。
- 服务端只信任「签名过的 client_id」或「首次见的 client_id」：
  * 若配了 XINGHE_TENANT_SECRET，client_id 必须带 HMAC 签名，防止伪造他人 id。
  * 未配密钥时（纯开放试用）直接接受任意合法格式的 client_id。
- 管理端（Bearer XINGHE_AUTH_TOKEN）用固定 admin id，可看全部租户。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import time
from typing import Any

ADMIN_ID = "__admin__"
DEFAULT_ID = "demo"
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,64}$")


class TenantError(ValueError):
    pass


def new_client_id() -> str:
    return "u_" + hashlib.sha256(
        (str(time.time_ns()) + os.urandom(16).hex()).encode()
    ).hexdigest()[:24]


def sign_client_id(client_id: str, secret: str) -> str:
    mac = hmac.new(secret.encode(), client_id.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{client_id}.{mac}"


def is_admin(request) -> bool:
    """请求是否携带管理员 token（环境变量或 config.security.auth_token）。"""
    tokens = [t for t in (
        os.getenv("XINGHE_AUTH_TOKEN", ""),
        os.getenv("XINGHE_SITE_TOKEN", ""),
    ) if t]
    # config.security.auth_token 由 server 侧同步注入到环境变量
    supplied = request.headers.get("authorization", "")
    for token in tokens:
        if supplied == f"Bearer {token}":
            return True
        if request.query_params.get("admin_token") == token:
            return True
    return False


def resolve_tenant(request, allow_bare: bool = False) -> tuple[str, bool]:
    """从请求解析 (tenant_id, is_admin)。

    优先级：管理员 token > X-Client-Id 头 > query cid > 默认 demo。
    若配置了 XINGHE_TENANT_SECRET，则 X-Client-Id 需为 'id.sig' 形式并通过验签。

    allow_bare：仅 /api/identity 握手接口可传 True —— 允许浏览器用本地裸 id
    换取签名 token。其余接口在启用签名后一律拒绝裸 id，堵住「拿到别人的裸
    client_id 就能直接冒用」的缺口。签名不改 client_id 本身，老用户的配置
    不会因为启用签名而丢失。
    """
    if is_admin(request):
        return ADMIN_ID, True
    secret = str(os.getenv("XINGHE_TENANT_SECRET", "") or "")
    raw = (
        request.headers.get("x-client-id")
        or request.query_params.get("cid")
        or request.cookies.get("xh_cid")
        or DEFAULT_ID
    )
    client_id = str(raw).strip()
    if secret and "." in client_id:
        client_id, _, sig = client_id.rpartition(".")
        expect = sign_client_id(client_id, secret).rpartition(".")[2]
        if not hmac.compare_digest(sig, expect):
            raise TenantError("身份签名无效，请刷新页面重试")
    elif secret and not allow_bare and client_id not in (DEFAULT_ID, ADMIN_ID):
        # 启用签名后，普通接口不接受裸 id；只能先经 /api/identity 换取签名身份
        raise TenantError("身份签名无效，请刷新页面重试")
    # 纯开放模式允许任意合法 id；配了密钥时强制 id 合法
    if client_id not in (DEFAULT_ID, ADMIN_ID) and not _ID_RE.match(client_id):
        raise TenantError("client_id 格式不合法")
    return client_id, False


def scope_guard(tenant_id: str, is_admin: bool, *, resource_tenant: str | None) -> None:
    """校验当前身份能否访问某资源；不能则抛 TenantError。"""
    if is_admin:
        return
    if resource_tenant is None:
        raise TenantError("资源不存在")
    if resource_tenant != tenant_id:
        raise TenantError("无权访问其他用户的产物")


def actor_from_request(request) -> dict[str, Any]:
    tid, adm = resolve_tenant(request)
    return {"tenant_id": tid, "is_admin": adm}
