"""引导助手密钥的加密存储。

管理员在总控台后台填的平台 API Key，加密后落 NAS 的 SQLite（tenant_config）。
加密密钥派生自 NAS 环境变量 XINGHE_GUIDE_SECRET：
- 没设这个环境变量 → 拒绝保存、拒绝读取，密钥绝不落库；
- 设了 → 用 PBKDF2-HMAC 派生的流密钥加密，nonce 随机，带 HMAC 完整性校验。

只依赖 Python 标准库（hashlib / hmac / os / secrets / base64）。
前端永远拿不到明文，接口只回「已设置 / 未设置」。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets

from .storage import Storage

KEY = "guide_secret"
ENV_SECRET = "XINGHE_GUIDE_SECRET"
_ROUNDS = 120_000


def configured() -> bool:
    return bool(os.getenv(ENV_SECRET, "").strip())


def _derive(salt: bytes, length: int) -> bytes:
    master = os.getenv(ENV_SECRET, "").encode()
    out = bytearray()
    counter = 0
    while len(out) < length:
        out.extend(hashlib.pbkdf2_hmac(
            "sha256", master, salt + counter.to_bytes(4, "big"), _ROUNDS,
        ))
        counter += 1
    return bytes(out[:length])


def _seal(plain: str) -> str:
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(16)
    data = plain.encode("utf-8")
    stream = _derive(salt + nonce, len(data))
    cipher = bytes(a ^ b for a, b in zip(data, stream))
    mac = hmac.new(_derive(salt + nonce, 32), cipher, hashlib.sha256).digest()
    blob = salt + nonce + mac + cipher
    return base64.urlsafe_b64encode(blob).decode("ascii")


def _open(token: str) -> str:
    blob = base64.urlsafe_b64decode(token.encode("ascii"))
    salt, nonce = blob[:16], blob[16:32]
    mac, cipher = blob[32:64], blob[64:]
    expect = hmac.new(_derive(salt + nonce, 32), cipher, hashlib.sha256).digest()
    if not hmac.compare_digest(mac, expect):
        raise ValueError("密钥校验失败（XINGHE_GUIDE_SECRET 可能已变更）")
    stream = _derive(salt + nonce, len(cipher))
    return bytes(a ^ b for a, b in zip(cipher, stream)).decode("utf-8")


class GuideSecrets:
    def __init__(self, storage: Storage, admin_id: str = "__admin__"):
        self.storage = storage
        self.admin_id = admin_id

    def save(self, *, base_url: str, api_key: str, model: str = "") -> dict:
        """保存平台引导算力配置。没有 XINGHE_GUIDE_SECRET 时拒绝保存。"""
        if not configured():
            raise RuntimeError("未配置 XINGHE_GUIDE_SECRET，出于安全考虑拒绝保存密钥")
        payload = {"base_url": base_url.strip(), "model": model.strip(),
                   "api_key_enc": _seal(api_key.strip()) if api_key.strip() else ""}
        self.storage.tenant_config_set(self.admin_id, KEY, payload)
        return self.status()

    def load(self) -> dict:
        """读取明文配置，只在服务端引导助手内部使用，绝不返回前端。"""
        if not configured():
            return {}
        rec = self.storage.tenant_config_get(self.admin_id, KEY) or {}
        if not rec.get("base_url"):
            return {}
        out = {"base_url": rec["base_url"], "model": rec.get("model", ""), "api_key": ""}
        if rec.get("api_key_enc"):
            try:
                out["api_key"] = _open(rec["api_key_enc"])
            except ValueError:
                out["api_key"] = ""
        return out

    def status(self) -> dict:
        """给后台面板的脱敏状态：只有是否设置，不含地址和密钥。"""
        rec = self.storage.tenant_config_get(self.admin_id, KEY) or {}
        return {"configured": bool(rec.get("base_url")),
                "key_set": bool(rec.get("api_key_enc")),
                "writable": configured()}
