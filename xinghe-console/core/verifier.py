"""质量门禁：每个工位产出后自动验收，不达标不让下游继续。

设计原则：
- 规则可解释：失败时说清哪个工位、缺了什么。
- 失败分两级：critical 直接中断整单；warn 记入 quality.degraded，发布工位会拒绝执行。
- 不写死行业：按 pack_id + step 注册规则，其他包可以加自己的 verifier。
"""
from __future__ import annotations

from typing import Callable


class QualityGateError(RuntimeError):
    """工位产出未达到继续下游的门槛。"""


def _count_for_shots(state: dict, key: str) -> tuple[int, int]:
    shots = state.get("shots") or []
    items = state.get(key) or []
    expected = 0
    for shot in shots:
        if key == "audios":
            if str((shot or {}).get("line") or "").strip():
                expected += 1
        else:
            expected += 1
    return len(items), expected


def _verify_script(state: dict, run_dir, options: dict) -> tuple[list[str], list[str]]:
    shots = state.get("shots") or []
    if not shots:
        raise QualityGateError("剧本没有产出任何镜头")
    missing = [s.get("id") for s in shots if not str(s.get("visual") or "").strip()]
    if missing:
        raise QualityGateError(f"剧本镜头缺少画面描述：{missing[:5]}")
    return [], []


def _verify_render(state: dict, run_dir, options: dict) -> tuple[list[str], list[str]]:
    got, expected = _count_for_shots(state, "images")
    notes = [n for n in (state.get("notes") or []) if "图片生成" in str(n)]
    if got == 0:
        raise QualityGateError("图片生成工位没有产出任何图片")
    if got < expected:
        return [], [f"图片生成缺 {expected - got} 张（{notes[:2]}）"]
    return [], []


def _verify_voice(state: dict, run_dir, options: dict) -> tuple[list[str], list[str]]:
    got, expected = _count_for_shots(state, "audios")
    if expected and got == 0:
        raise QualityGateError("配音工位没有产出任何音轨")
    if got < expected:
        return [], [f"配音缺 {expected - got} 条"]
    return [], []


def _verify_video(state: dict, run_dir, options: dict) -> tuple[list[str], list[str]]:
    if not bool(options.get("video")):
        return [], []
    got, expected = _count_for_shots(state, "videos")
    if got < expected:
        return [], [f"视频生成缺 {expected - got} 条（未配置工作流时允许跳过）"]
    return [], []


def _verify_publish(state: dict, run_dir, options: dict) -> tuple[list[str], list[str]]:
    quality = state.get("quality") or {}
    degraded = quality.get("degraded") or []
    if degraded:
        raise QualityGateError("上游存在未达标产物，已阻断发布：" + "；".join(str(d) for d in degraded[:3]))
    return [], []


def _verify_apparel_design(state: dict, run_dir, options: dict) -> tuple[list[str], list[str]]:
    if not (state.get("design") or state.get("style_brief")):
        raise QualityGateError("设计说明为空")
    return [], []


RULES: dict[tuple[str, str], Callable[[dict, object, dict], tuple[list[str], list[str]]]] = {
    ("manju", "script"): _verify_script,
    ("manju", "render"): _verify_render,
    ("manju", "voice"): _verify_voice,
    ("manju", "video"): _verify_video,
    ("manju", "publish"): _verify_publish,
    ("apparel", "design"): _verify_apparel_design,
    ("apparel", "publish"): _verify_publish,
}


def verify_step(pack_id: str, step: str, state: dict, run_dir, options: dict) -> dict:
    """返回 {'ok': bool, 'degraded': [...], 'warnings': [...]}；critical 抛 QualityGateError。"""
    fn = RULES.get((pack_id, step))
    if fn is None:
        return {"ok": True, "degraded": [], "warnings": []}
    warnings, degraded = fn(state, run_dir, options)
    return {"ok": not degraded, "degraded": degraded, "warnings": warnings}
