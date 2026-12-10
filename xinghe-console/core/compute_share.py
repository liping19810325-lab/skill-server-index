"""三网页共用的「算力配置」共享存储。

用户在总控台一处填写本机 / 私有 / ComfyUI / 第三方 API / 搜索的 URL 与 Key，
三个网页（创作台 / 导演画布 / AI 剪辑台）通过租户身份读取同一份配置。

安全边界：
- 整包配置加密后落 NAS 的 SQLite（复用 tenant_config 表）；
- 主密钥来自环境变量 XINGHE_COMPUTE_SECRET，回退 XINGHE_TENANT_SECRET /
  XINGHE_GUIDE_SECRET；都没配时用安装级固定串（仅作落库混淆，仍强于明文）；
- 只有持有本人 client_id 的请求能读 / 写自己的配置；
- 明文只在服务端内存与返回给本人浏览器的 HTTPS 响应里出现，不写日志。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import time

from .storage import Storage

KEY = "compute_share"
_ROUNDS = 120_000


def _master() -> bytes:
    for name in ("XINGHE_COMPUTE_SECRET", "XINGHE_TENANT_SECRET", "XINGHE_GUIDE_SECRET"):
        s = os.getenv(name, "").strip()
        if s:
            return s.encode("utf-8")
    # 单机部署兜底：不做明文落库即可，安全性由环境变量主密钥提供
    return b"xinghe-compute-share-local-fallback"


def _derive(salt: bytes, nonce: bytes, length: int) -> bytes:
    seed = salt + nonce
    out = bytearray()
    counter = 0
    while len(out) < length:
        out.extend(hashlib.pbkdf2_hmac(
            "sha256", _master(), seed + counter.to_bytes(4, "big"), _ROUNDS,
        ))
        counter += 1
    return bytes(out[:length])


def _seal(data: bytes) -> str:
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(16)
    cipher = bytes(a ^ b for a, b in zip(data, _derive(salt, nonce, len(data))))
    mac = hmac.new(_derive(salt, nonce, 32), cipher, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(salt + nonce + mac + cipher).decode("ascii")


def _open(token: str) -> bytes:
    blob = base64.urlsafe_b64decode(token.encode("ascii"))
    salt, nonce, mac, cipher = blob[:16], blob[16:32], blob[32:64], blob[64:]
    if not hmac.compare_digest(mac, hmac.new(_derive(salt, nonce, 32), cipher, hashlib.sha256).digest()):
        raise ValueError("算力配置校验失败（主密钥可能已变更）")
    return bytes(a ^ b for a, b in zip(cipher, _derive(salt, nonce, len(cipher))))


def empty_config() -> dict:
    return {
        "version": 1,
        "updated_at": 0,
        "local": {"base": "", "model": "", "api_key": "",
                  "private_base": "", "private_key": "", "comfy_base": "",
                  "max_tokens": "", "thinking": "", "vision": {}},
        "api_profiles": [],
        "current_profile_id": "",
        "compute_hint": "",  # 算力中心选中的默认档位（local/private/api），随三网页配置一起同步
        "search": {"provider": "doubao", "doubao_key": "", "bocha_key": "",
                   "service": "", "enabled": True},
    }


PASS_KEY = "compute_pass"


def _pass_hash(passphrase: str, salt: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"), salt, _ROUNDS).hex()


class ComputeShare:
    def __init__(self, storage: Storage):
        self.storage = storage

    # ---------- 算力配置访问口令（按租户隔离，明文只留浏览器） ----------
    def pass_status(self, tenant_id: str) -> dict:
        rec = self.storage.tenant_config_get(tenant_id, PASS_KEY) or {}
        return {"enabled": bool(rec.get("salt") and rec.get("hash"))}

    def set_pass(self, tenant_id: str, passphrase: str) -> dict:
        salt = secrets.token_bytes(16)
        self.storage.tenant_config_set(tenant_id, PASS_KEY, {
            "salt": base64.b64encode(salt).decode("ascii"),
            "hash": _pass_hash(passphrase, salt),
        })
        return {"enabled": True}

    def verify_pass(self, tenant_id: str, passphrase: str) -> bool:
        rec = self.storage.tenant_config_get(tenant_id, PASS_KEY) or {}
        if not rec.get("salt") or not rec.get("hash"):
            return True  # 未设口令的租户沿用开放行为，不影响其他用户
        try:
            salt = base64.b64decode(rec["salt"])
        except Exception:
            return False
        return hmac.compare_digest(_pass_hash(passphrase or "", salt), rec["hash"])

    def clear_pass(self, tenant_id: str) -> None:
        self.storage.tenant_config_delete(tenant_id, PASS_KEY)

    def get(self, tenant_id: str) -> dict:
        rec = self.storage.tenant_config_get(tenant_id, KEY) or {}
        if not rec.get("enc"):
            return empty_config()
        try:
            import json
            data = json.loads(_open(rec["enc"]).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return empty_config()
        base = empty_config()
        base.update(data if isinstance(data, dict) else {})
        for k in ("local", "search"):
            merged = dict(base.get(k) or {})
            merged.update({kk: vv for kk, vv in (empty_config()[k]).items() if kk not in merged})
            base[k] = merged
        if not isinstance(base.get("api_profiles"), list):
            base["api_profiles"] = []
        return base

    def save(self, tenant_id: str, payload: dict) -> dict:
        import json
        cfg = self.get(tenant_id)
        incoming = payload if isinstance(payload, dict) else {}
        for section in ("local", "search"):
            if isinstance(incoming.get(section), dict):
                cfg.setdefault(section, {}).update(incoming[section])
        if "api_profiles" in incoming and isinstance(incoming["api_profiles"], list):
            cfg["api_profiles"] = incoming["api_profiles"]
        for k in ("version", "current_profile_id", "compute_hint"):
            if k in incoming:
                cfg[k] = incoming[k]
        cfg["updated_at"] = time.time()
        self.storage.tenant_config_set(
            tenant_id, KEY,
            {"enc": _seal(json.dumps(cfg, ensure_ascii=False).encode("utf-8"))},
        )
        return cfg

    def clear(self, tenant_id: str) -> None:
        self.storage.tenant_config_delete(tenant_id, KEY)
