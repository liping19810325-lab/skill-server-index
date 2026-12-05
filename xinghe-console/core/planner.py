"""总控规划器：一句话 → 结构化任务单 + 可执行计划。

mock 模式用关键词规则，保证离线可演示；
真实模式把行业包清单交给 LLM，让它选包、定步骤、定审核策略，输出严格 JSON。
规划结果只是「计划」，执行权仍在 Engine；人可以在大屏上看一眼再放行。
"""
from __future__ import annotations

import json
from typing import Any

KEYWORDS = {
    "manju": ("漫剧", "短剧", "分镜", "视频", "台词", "复仇", "古风", "剧本"),
    "apparel": ("服装", "衣", "风衣", "款式", "工艺单", "面料", "穿搭"),
}


def _mock_plan(prompt: str, packs: list[dict], options: dict | None = None) -> dict:
    text = str(prompt or "")
    chosen = None
    for pack in packs:
        words = KEYWORDS.get(pack.get("id"), ())
        if any(w in text for w in words):
            chosen = pack
            break
    chosen = chosen or next((p for p in packs if p.get("is_default")), None) or (packs[0] if packs else None)
    if not chosen:
        raise ValueError("没有可用行业包")
    stations = [s.get("id") for s in (chosen.get("stations") or [])]
    review_steps = stations[:1] if (options or {}).get("human_review") else []
    return {
        "version": 1,
        "mode": "mock",
        "pack_id": chosen.get("id"),
        "pack_name": chosen.get("name"),
        "goal": text,
        "options": dict(options or {}),
        "review_steps": review_steps,
        "steps": [
            {"id": s.get("id"), "name": s.get("name", s.get("id")),
             "group": s.get("group", ""), "review": s.get("id") in review_steps}
            for s in (chosen.get("stations") or [])
        ],
        "rationale": "离线关键词匹配：按需求里的行业词选包，套用该包的默认工位链。",
    }


async def build_plan(prompt: str, packs: list[dict], *, cfg: Any = None, llm: Any = None,
                     tenant_id: str = "demo", options: dict | None = None) -> dict:
    mock = bool(getattr(getattr(cfg, "app", None), "mock", True)) if cfg is not None else True
    if mock or llm is None:
        return _mock_plan(prompt, packs, options)

    brief = [
        {"id": p.get("id"), "name": p.get("name"), "description": p.get("description", ""),
         "stations": [s.get("id") for s in (p.get("stations") or [])]}
        for p in packs
    ]
    example = {
        "pack_id": packs[0]["id"] if packs else "",
        "goal": prompt,
        "options": {},
        "review_steps": [],
        "steps": [{"id": "script", "name": "剧本创作", "group": "前期", "review": False}],
        "rationale": "为什么选这个包、为什么这样排步骤",
    }
    messages = [
        {"role": "system", "content": "你是 AI 自动化总控台的规划器。根据用户需求，从可用行业包里选一个，"
                                      "复用它的工位定义，输出 JSON。review_steps 指出需要人工审核的工位 id，"
                                      "高风险工序（发布、付款、外发）必须标出来。"},
        {"role": "user", "content": "需求：" + str(prompt) + "\n可用包：" + json.dumps(brief, ensure_ascii=False)},
    ]
    try:
        data = await llm.chat_json(messages, example=example, temperature=0.2)
    except Exception as e:
        fallback = _mock_plan(prompt, packs, options)
        fallback["rationale"] = f"LLM 规划失败（{type(e).__name__}），已退回规则规划"
        return fallback
    data.setdefault("goal", prompt)
    data.setdefault("options", dict(options or {}))
    data.setdefault("review_steps", [])
    data.setdefault("steps", [])
    data.setdefault("mode", "llm")
    data.setdefault("rationale", "")
    if data.get("pack_id") not in {p["id"] for p in packs}:
        return _mock_plan(prompt, packs, options)
    return data
