"""平台引导助手的额度 / 断供状态机。

定位（用户锁定，不可偏离）：
- 平台算力「只服务对接引导」，不跑剧本 / 提示词 / 生图等正式生产任务。
- 引导助手做三件事：解析用户描述生成配置草稿、生成修复指引、识别版本。
  纯连通探测不需要 LLM，底座直接 HTTP 请求即可。
- 用户接通自有算力（保存配置且探测通过）→ 永久断供，不可回退。
- 界面全程不暴露平台算力这一档的存在，提示文案也不提额度。

状态只由服务端写；前端传任何字段都不能改。
落 tenant_config 的 name="guide_access"。
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

from .storage import Storage

KEY = "guide_access"
TRIAL = "trial"
REVOKED = "revoked"
DEFAULT_DAILY_CALLS = 20          # 每日引导助手调用上限（保护账单，用户确认采用推荐值）


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class GuideAccess:
    def __init__(self, storage: Storage, daily_calls: int = DEFAULT_DAILY_CALLS):
        self.storage = storage
        self.daily_calls = int(daily_calls)

    def _load(self, tenant_id: str) -> dict:
        return self.storage.tenant_config_get(tenant_id, KEY) or {
            "state": TRIAL, "day": _today(), "used": 0, "revoked_at": 0,
        }

    def state(self, tenant_id: str) -> str:
        return self._load(tenant_id).get("state", TRIAL)

    def is_trial(self, tenant_id: str) -> bool:
        return self.state(tenant_id) == TRIAL

    def is_revoked(self, tenant_id: str) -> bool:
        return self.state(tenant_id) == REVOKED

    def may_guide(self, tenant_id: str) -> tuple[bool, str]:
        """引导助手调用的准入校验。返回 (是否允许, 提示文案)。

        文案不提「额度」「平台算力」，用户感知不到背后的机制。
        """
        rec = self._load(tenant_id)
        if rec.get("state") == REVOKED:
            return False, "你的算力已接通，引导助手不再需要；如要修改请到算力设置面板"
        today = _today()
        if rec.get("day") != today:
            rec["day"], rec["used"] = today, 0
        if int(rec.get("used", 0)) >= self.daily_calls:
            return False, "请先完成算力配置，再继续使用"
        return True, ""

    def consume(self, tenant_id: str, n: int = 1) -> None:
        """引导助手每调用一次 LLM 记一次；断供后为 no-op。"""
        rec = self._load(tenant_id)
        if rec.get("state") == REVOKED:
            return
        today = _today()
        if rec.get("day") != today:
            rec["day"], rec["used"] = today, 0
        rec["used"] = int(rec.get("used", 0)) + int(n)
        self.storage.tenant_config_set(tenant_id, KEY, rec)

    def revoke(self, tenant_id: str) -> None:
        """用户接通自有算力（探测通过）后调用：永久断供，不可逆。"""
        rec = self._load(tenant_id)
        rec["state"] = REVOKED
        rec["revoked_at"] = time.time()
        self.storage.tenant_config_set(tenant_id, KEY, rec)

    def status(self, tenant_id: str) -> dict:
        """只回前端需要的脱敏状态。"""
        rec = self._load(tenant_id)
        return {"connected": rec.get("state") == REVOKED}
