"""三网页共用的「算力配置」共享存储。

用户在总控台一处填写本机 / 私有 / ComfyUI / 第三方 API / 搜索的 URL 与 Key，
三个网页（创作台 / 导演画布 / AI 剪辑台）通过租户身份读取同一份配置。

安全边界：
- 整包配置加密后落 NAS 的 SQLite（复用 tenant_config 表）；
- 主密钥来自环境变量 XINGHE_COMPUTE_SECRET，回退 XINGHE_TENANT_SECRET /
  XINGHE_GUIDE_SECRET；★ v29.23.s4：都没配时固定串只用于「解密历史密文」（保证升级不丢数据），
  带 API Key 的新写入一律拒绝并提示配置主密钥，不再静默按弱密钥混淆落库；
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


_MASTER_ENV = ("XINGHE_COMPUTE_SECRET", "XINGHE_TENANT_SECRET", "XINGHE_GUIDE_SECRET")
# ★ v29.23.s4：只用于解密历史密文。硬编码串在开源仓库里等同公开，绝不能再拿来加密新的 Key。
_FALLBACK_MASTER = b"xinghe-compute-share-local-fallback"


class SecretNotConfigured(RuntimeError):
    """主密钥未配置却要保存敏感字段：明确拒绝，避免「看似保存成功、实则只是混淆」。"""


def master_configured() -> bool:
    """是否配置了真正的主密钥环境变量。"""
    return any(os.getenv(n, "").strip() for n in _MASTER_ENV)


def _master() -> bytes:
    for name in _MASTER_ENV:
        s = os.getenv(name, "").strip()
        if s:
            return s.encode("utf-8")
    return _FALLBACK_MASTER


def _has_secret(cfg: dict) -> bool:
    """配置整包里是否存在任何非空凭据（预设库 / 旧字段 / API 预设 / 搜索服务）。"""
    def nonempty(v) -> bool:
        return bool(str(v or "").strip())

    lib = cfg.get("library") or {}
    for it in (lib.get("items") or []) if isinstance(lib, dict) else []:
        if isinstance(it, dict) and nonempty(it.get("api_key")):
            return True
    L = cfg.get("local") or {}
    if isinstance(L, dict) and (nonempty(L.get("api_key")) or nonempty(L.get("private_key"))):
        return True
    S = cfg.get("search") or {}
    if isinstance(S, dict) and (nonempty(S.get("doubao_key")) or nonempty(S.get("bocha_key"))):
        return True
    for p in (cfg.get("api_profiles") or []):
        if isinstance(p, dict) and (nonempty(p.get("apiKey")) or nonempty(p.get("key")) or nonempty(p.get("api_key"))):
            return True
    return False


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
    # ★ v29.25：一次派生同时得到 XOR 密钥流与 MAC 密钥。旧实现调用两次 _derive，
    # 而 PBKDF2 按 32B 分段，两次结果前缀完全相同——密文格式逐字节兼容，耗时约减半。
    stream = _derive(salt, nonce, max(32, len(data)))
    cipher = bytes(a ^ b for a, b in zip(data, stream[:len(data)]))
    mac = hmac.new(stream[:32], cipher, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(salt + nonce + mac + cipher).decode("ascii")


def _open(token: str) -> bytes:
    blob = base64.urlsafe_b64decode(token.encode("ascii"))
    salt, nonce, mac, cipher = blob[:16], blob[16:32], blob[32:64], blob[64:]
    # ★ v29.25：与 _seal 同构，一次派生复用，兼容旧密文
    stream = _derive(salt, nonce, max(32, len(cipher)))
    if not hmac.compare_digest(mac, hmac.new(stream[:32], cipher, hashlib.sha256).digest()):
        raise ValueError("算力配置校验失败（主密钥可能已变更）")
    return bytes(a ^ b for a, b in zip(cipher, stream[:len(cipher)]))


def empty_library() -> dict:
    """统一算力预设库：唯一的算力数据源，产线执行器与三网页都从这里投影。

    items 每项字段：id / use(text|image|video) / name / url / model /
    api_key / note / workflow（生图与视频的工作流路径）。
    active 为每个用途当前选中的预设 id。
    """
    return {"version": 2, "items": [], "active": {"text": "", "image": "", "video": ""}}


def normalize_library(lib) -> dict:
    """规整预设库：修字段、去空 id、每个用途的 active 必须指向本用途存在的预设。"""
    base = empty_library()
    if not isinstance(lib, dict):
        return base
    items = []
    seen = set()
    for it in (lib.get("items") or []):
        if not isinstance(it, dict):
            continue
        use = str(it.get("use") or "text").strip()
        if use not in ("text", "image", "video"):
            use = "text"
        pid = str(it.get("id") or "").strip() or ("p" + secrets.token_hex(3))
        if pid in seen:
            pid = "p" + secrets.token_hex(4)
        seen.add(pid)
        items.append({
            "id": pid,
            "use": use,
            "name": str(it.get("name") or "").strip(),
            "url": str(it.get("url") or "").strip(),
            "model": str(it.get("model") or "").strip(),
            "api_key": str(it.get("api_key") or "").strip(),
            "note": str(it.get("note") or "").strip(),
            "workflow": str(it.get("workflow") or "").strip(),
        })
    base["items"] = items
    act_in = lib.get("active") or {}
    act = {}
    for use in ("text", "image", "video"):
        pid = str(act_in.get(use) or "").strip() if isinstance(act_in, dict) else ""
        ids = [x["id"] for x in items if x["use"] == use]
        act[use] = pid if pid in ids else (ids[0] if ids else "")
    base["active"] = act
    return base


def empty_config() -> dict:
    return {
        "version": 2,
        "updated_at": 0,
        "library": empty_library(),
        "local": {"base": "", "model": "", "api_key": "",
                  "private_base": "", "private_key": "", "comfy_base": "",
                  "max_tokens": "", "thinking": "", "vision": {}},
        "api_profiles": [],
        "current_profile_id": "",
        "compute_hint": "",  # 兼容旧版档位字段；新界面已按用途分组，不再依赖它切档
        "search": {"provider": "doubao", "doubao_key": "", "bocha_key": "",
                   "service": "", "enabled": True},
    }


def library_pick(cfg: dict, use: str):
    """取某用途当前生效的预设；未选中时回退到该用途第一套。"""
    lib = cfg.get("library") or {}
    items = [x for x in (lib.get("items") or []) if isinstance(x, dict) and x.get("use") == use]
    if not items:
        return None
    pid = str((lib.get("active") or {}).get(use) or "")
    for it in items:
        if it.get("id") == pid:
            return it
    return items[0]


def library_to_local(cfg: dict) -> None:
    """把统一预设库投影到三网页仍在读的老字段（local / api_profiles）。

    这样三网页与 bridge 无需改动即可从同一份预设库取到地址；
    老字段是派生值，前端保存时以 library 为准。
    """
    L = cfg.setdefault("local", {})
    text = library_pick(cfg, "text")
    image = library_pick(cfg, "image")
    video = library_pick(cfg, "video")
    # 有该用途的预设时整组覆盖（含空值）：切到空模型/空 key 的预设，不能残留上一套的
    # model/api_key，否则三网页会拿新地址配旧模型名、旧密钥。库里没有该用途预设时保留
    # 老字段不动，护住旧版手填值。
    if text:
        L["base"] = text.get("url") or ""
        L["model"] = text.get("model") or ""
        L["api_key"] = text.get("api_key") or ""
    if image:
        L["comfy_base"] = image.get("url") or ""
    elif video:
        L["comfy_base"] = video.get("url") or ""

    text_items = [x for x in (cfg["library"].get("items") or [])
                  if isinstance(x, dict) and x.get("use") == "text"]
    cfg["api_profiles"] = [{
        "id": x["id"], "name": x["name"], "endpoint": x["url"],
        "apiKey": x["api_key"], "model": x["model"],
    } for x in text_items]
    cfg["current_profile_id"] = (cfg["library"].get("active") or {}).get("text", "")


def library_to_connectors(cfg: dict) -> dict:
    """把统一预设库投影为产线执行器的租户连接器覆盖。

    text → llm；image → comfy(base_url/workflow)；video → comfy 的 video_workflow，
    并支持视频预设自带独立地址（video_base_url）。返回 dict 供写入
    tenant_config["connectors"]，与全局默认 deep_merge 后生效。
    """
    text = library_pick(cfg, "text")
    image = library_pick(cfg, "image")
    video = library_pick(cfg, "video")
    out = {}
    if text:
        llm = {}
        if text.get("url"):
            llm["base_url"] = text["url"]
        if text.get("model"):
            llm["model"] = text["model"]
        if text.get("api_key"):
            llm["api_key"] = text["api_key"]
        if llm:
            out["llm"] = llm
    comfy = {}
    if image:
        if image.get("url"):
            comfy["base_url"] = image["url"]
        if image.get("workflow"):
            comfy["workflow"] = image["workflow"]
        if image.get("api_key"):
            comfy["api_key"] = image["api_key"]
    if video:
        if video.get("workflow"):
            comfy["video_workflow"] = video["workflow"]
        if video.get("url"):
            comfy["video_base_url"] = video["url"]
        if video.get("api_key") and not comfy.get("api_key"):
            comfy["api_key"] = video["api_key"]
    if comfy:
        out["comfy"] = comfy
    return out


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
        lib = base.get("library")
        if isinstance(lib, dict) and (lib.get("items") or lib.get("active")):
            base["library"] = normalize_library(lib)
        else:
            base["library"] = self._migrate_old(base)
        return base

    @staticmethod
    def _migrate_old(cfg: dict) -> dict:
        """老用户数据 → 统一预设库：不丢地址，一次性迁移，之后以 library 为准。"""
        items = []
        L = cfg.get("local") or {}
        if L.get("base") or L.get("model") or L.get("api_key"):
            items.append({"id": "p_local", "use": "text",
                          "name": "本机模型", "url": L.get("base", ""),
                          "model": L.get("model", ""), "api_key": L.get("api_key", ""),
                          "note": "从旧版本机配置迁移", "workflow": ""})
        for i, p in enumerate(cfg.get("api_profiles") or []):
            if not isinstance(p, dict):
                continue
            items.append({"id": p.get("id") or ("p_old" + str(i)), "use": "text",
                          "name": p.get("name") or ("第三方 API " + str(i + 1)),
                          "url": p.get("endpoint", ""), "model": p.get("model", ""),
                          "api_key": p.get("apiKey") or p.get("key", ""),
                          "note": "从旧版 API 预设迁移", "workflow": ""})
        if L.get("comfy_base"):
            items.append({"id": "p_comfy", "use": "image",
                          "name": "ComfyUI 生图", "url": L.get("comfy_base", ""),
                          "model": "", "api_key": "", "note": "从旧版 ComfyUI 配置迁移",
                          "workflow": ""})
        lib = empty_library()
        lib["items"] = items
        if items:
            lib["active"]["text"] = items[0]["id"]
            for it in items:
                if it["use"] == "image":
                    lib["active"]["image"] = it["id"]
                    break
        return lib

    def save(self, tenant_id: str, payload: dict) -> dict:
        import json
        cfg = self.get(tenant_id)
        incoming = payload if isinstance(payload, dict) else {}
        # 统一预设库是唯一数据源：前端传来 library 时以它为准
        if "library" in incoming and isinstance(incoming["library"], dict):
            cfg["library"] = normalize_library(incoming["library"])
            library_to_local(cfg)  # 派生老字段，三网页零改动即可读到
        for section in ("local", "search"):
            if isinstance(incoming.get(section), dict):
                cfg.setdefault(section, {}).update(incoming[section])
        if "api_profiles" in incoming and isinstance(incoming["api_profiles"], list):
            cfg["api_profiles"] = incoming["api_profiles"]
        for k in ("version", "current_profile_id", "compute_hint"):
            if k in incoming:
                cfg[k] = incoming[k]
        # ★ v29.23.s4：未配主密钥时，绝不允许用公开硬编码串加密新的 API Key。
        # 非敏感写入（档位、URL、模型名等）照常放行，不影响既有功能与旧镜像升级。
        if not master_configured() and _has_secret(cfg):
            raise SecretNotConfigured(
                "未配置 XINGHE_COMPUTE_SECRET：拒绝在弱密钥下保存 API Key。"
                "请在后端环境变量中配置主密钥后重试（其它非敏感设置仍可正常保存）。"
            )
        cfg["updated_at"] = time.time()
        self.storage.tenant_config_set(
            tenant_id, KEY,
            {"enc": _seal(json.dumps(cfg, ensure_ascii=False).encode("utf-8"))},
        )
        return cfg

    def clear(self, tenant_id: str) -> None:
        self.storage.tenant_config_delete(tenant_id, KEY)
