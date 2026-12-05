"""服装包节点：证明「换行业只换包，不动底座」。

流程：brief（设计说明） → render（款式图） → spec（工艺单） → publish（推仓储）
没有 TTS，但底座照样跑，因为 requires/节点由包自己决定。
"""
from __future__ import annotations

import csv
import json

from core.decorators import step
from core.runtime import RunContext

NEGATIVE = "变形, 多手多脚, 褶皱错乱, 颜色溢出, 文字水印, 低清"

MOCK_DESIGN = {
    "style_name": "新中式立领短款风衣",
    "target": "25-35 岁都市女性，通勤",
    "season": "秋冬",
    "fabric": "双层棉锦混纺，防泼水",
    "colors": ["雾霭灰", "墨绿"],
    "selling_points": ["立领修饰脖颈", "短款拉高腰线", "双面可穿"],
    "prompt": "新中式立领短款风衣，雾霭灰，双面呢质感，立领盘扣，直筒袖口，通勤风格，纯色背景，服装平铺展示，正面全身，高清面料纹理",
    "cost": {"fabric": 86, "labor": 42, "packaging": 6},
}

SIZES = ["S", "M", "L", "XL"]


def _opt(state: dict, key: str, default):
    return (state.get("options") or {}).get(key, default)


def brief(ctx: RunContext):
    @step(ctx, "brief", pool="gpu")
    async def _run(state: dict) -> dict:
        data = await ctx.llm.chat_json(
            [
                {
                    "role": "user",
                    "content": (
                        "你是服装商品企划。根据需求输出款式设计说明，严格 JSON：\n"
                        '{"style_name":"","target":"","season":"","fabric":"","colors":[],'
                        '"selling_points":[],"prompt":"用于AI出图的画面描述","cost":{"fabric":0,"labor":0,"packaging":0}}\n'
                        f"需求：{state.get('user_prompt','')}"
                    ),
                }
            ],
            example=MOCK_DESIGN,
        )
        path = ctx.out_path("design.json")
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"design": data, "artifacts": [ctx.artifact("design", path, name="设计说明")]}

    return _run


def render(ctx: RunContext):
    @step(ctx, "render", pool="gpu")
    async def _run(state: dict) -> dict:
        d = state.get("design") or MOCK_DESIGN
        out = ctx.out_path("images", "style.png")
        res = await ctx.generate_image(
            positive=d.get("prompt", ""),
            negative=NEGATIVE,
            width=int(_opt(state, "image_width", 832)),
            height=int(_opt(state, "image_height", 1216)),
            out_path=out,
            tag="style",
        )
        art = ctx.artifact("image", res["path"], name="款式图", meta={"seed": res.get("seed")})
        return {"images": [art], "artifacts": [art]}

    return _run


def spec(ctx: RunContext):
    @step(ctx, "spec")
    async def _run(state: dict) -> dict:
        d = state.get("design") or MOCK_DESIGN
        cost = d.get("cost") or {}
        total = sum(int(v or 0) for v in cost.values())
        rows = []
        for i, size in enumerate(SIZES):
            rows.append(
                {
                    "款式": d.get("style_name", ""),
                    "尺码": size,
                    "胸围": 96 + i * 4,
                    "衣长": 68 + i * 2,
                    "建议零售价": int(total * 4.2),
                    "成本": total,
                }
            )
        json_path = ctx.out_path("process_sheet.json")
        csv_path = ctx.out_path("process_sheet.csv")
        json_path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        return {
            "spec": {"rows": rows, "total_cost": total},
            "artifacts": [
                ctx.artifact("spec", json_path, name="工艺单JSON"),
                ctx.artifact("spec", csv_path, name="工艺单CSV"),
            ],
        }

    return _run


def publish(ctx: RunContext):
    @step(ctx, "publish", pool="net")
    async def _run(state: dict) -> dict:
        payload = {
            "run_id": state.get("run_id"),
            "tenant_id": state.get("tenant_id"),
            "pack_id": state.get("pack_id"),
            "type": "apparel_spec",
            "design": state.get("design"),
            "spec": (state.get("spec") or {}).get("rows"),
            "artifacts": state.get("artifacts") or [],
        }
        res = await ctx.sink.push(payload)
        receipt = ctx.out_path("publish.json")
        receipt.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"artifacts": [ctx.artifact("publish", receipt, name="推送回执", meta=res)]}

    return _run
