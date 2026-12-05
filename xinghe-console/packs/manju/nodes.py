"""漫剧包节点：一个工位一个节点，一件活。

工位顺序与 pack.yaml 的 stations 一一对应：
  script 剧本创作 → review 人工审核 → image_prompt 图片提示词 → render 图片生成
  → video_prompt 视频提示词 → video 视频生成 → voice 配音 → assemble 合成 → publish 发布

每个节点只做一件事，稳定性（超时/重试/资源池/日志）交给 @step。
任一可选工位失败不拖垮整单：写进 notes，继续往下走，人能在工位上看到原因。
"""
from __future__ import annotations

import json
from pathlib import Path

from langgraph.types import interrupt

from core.decorators import step
from core.runtime import RunContext

PROMPT_DIR = Path(__file__).parent / "prompts"
DEFAULT_SHOTS = 6

NEGATIVE = "低清, 模糊, 多余手指, 畸形手, 文字水印, 面部崩坏, 过度锐化"

MOCK_SCRIPT = {
    "title": "青瓷复仇",
    "style": "国风工笔重彩，冷青色主调，电影级光影，精致五官，细腻衣纹",
    "shots": [
        {"id": 1, "shot_type": "全景", "visual": "雨夜青石长街，一身素白衣的女子撑伞立在灯笼下，背影孤绝", "line": "这座城，欠我一条命。", "duration": 3},
        {"id": 2, "shot_type": "特写", "visual": "女子抬眼，雨水顺睫毛滑落，眼底一片寒潭", "line": "七年了，我回来了。", "duration": 3},
        {"id": 3, "shot_type": "中景", "visual": "厅堂之上，锦衣男子端坐主位，手中茶盏停在半空", "line": "你是谁家的姑娘？", "duration": 3},
        {"id": 4, "shot_type": "过肩", "visual": "女子将一枚碎裂的青瓷片放在案上，指尖压在裂纹处", "line": "这块瓷，你认得吧。", "duration": 3},
        {"id": 5, "shot_type": "近景", "visual": "男子脸色骤变，茶盏跌落，碎在地砖上溅起水花", "line": "不可能……那件事没人活着。", "duration": 3},
        {"id": 6, "shot_type": "特写", "visual": "女子唇角微扬，烛火在她瞳孔里跳动", "line": "现在，有了。", "duration": 3},
    ],
}

MOCK_CAMERA = ["缓慢推近", "定机位微推", "横移跟拍", "下摇到手上", "快速推近", "极慢推近"]


def _opt(state: dict, key: str, default):
    return (state.get("options") or {}).get(key, default)


def _filled(name: str, **kw) -> str:
    """占位符替换，不用 str.format —— 模板里本身有 JSON 花括号。"""
    s = (PROMPT_DIR / name).read_text(encoding="utf-8")
    for k, v in kw.items():
        s = s.replace("{{" + k + "}}", v if isinstance(v, str) else json.dumps(v, ensure_ascii=False))
    return s


# ============================ 1 剧本创作 ============================
def script(ctx: RunContext):
    @step(ctx, "script", pool="gpu")
    async def _run(state: dict) -> dict:
        max_shots = int(_opt(state, "max_shots", DEFAULT_SHOTS))
        example = json.loads(json.dumps(MOCK_SCRIPT))
        example["shots"] = example["shots"][:max_shots]

        data = await ctx.llm.chat_json(
            [{"role": "user", "content": _filled(
                "script.md", user_prompt=str(state.get("user_prompt", "")), max_shots=str(max_shots))}],
            example=example,
        )
        shots = (data.get("shots") or example["shots"])[:max_shots]
        ctx.out_path("script.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        art = ctx.artifact("script", ctx.out_path("script.json"), name="剧本分镜",
                           meta={"title": data.get("title"), "shots": len(shots)})
        return {
            "title": data.get("title", ""),
            "style": data.get("style", ""),
            "shots": shots,
            "cursor": 0,
            "images": [],
            "videos": [],
            "audios": [],
            "artifacts": [art],
        }

    return _run


# ============================ 2 人工审核 ============================
def review(ctx: RunContext):
    @step(ctx, "review")
    async def _run(state: dict) -> dict:
        if not bool(_opt(state, "human_review", False)):
            return {"notes": ["人工审核：未开启，剧本直接下楼"]}
        payload = interrupt({
            "reason": "剧本分镜待确认",
            "title": state.get("title"),
            "style": state.get("style"),
            "shots": state.get("shots"),
        })
        out: dict = {"needs_review": True, "review_note": str((payload or {}).get("note", ""))}
        if isinstance(payload, dict) and payload.get("shots"):
            out["shots"] = payload["shots"]
            out["cursor"] = 0
        return out

    return _run


# ============================ 3 图片提示词 ============================
def image_prompt(ctx: RunContext):
    @step(ctx, "image_prompt", pool="gpu")
    async def _run(state: dict) -> dict:
        shots = state.get("shots") or []
        style = state.get("style", "")
        example = {"shots": [
            {"id": s.get("id"), "positive": f"{style}，{s.get('shot_type','')}，{s.get('visual','')}",
             "negative": NEGATIVE}
            for s in shots
        ]}
        items: list = []
        note = ""
        try:
            data = await ctx.llm.chat_json(
                [{"role": "user", "content": _filled("image_prompt.md", style=style, shots=shots)}],
                example=example,
            )
            items = data.get("shots") or []
        except Exception as e:  # 模型不听话就退回规则拼装，不让整单停在这
            note = f"图片提示词：模型返回异常（{type(e).__name__}），已用规则拼装兜底"
        by_id = {int(it.get("id") or 0): it for it in items if isinstance(it, dict)}
        out = []
        for s in shots:
            it = by_id.get(int(s.get("id") or 0), {})
            pos = str(it.get("positive") or "").strip() or f"{style}，{s.get('shot_type','')}，{s.get('visual','')}"
            out.append({
                "id": s.get("id"),
                "positive": pos,
                "negative": str(it.get("negative") or NEGATIVE),
            })
        p = ctx.out_path("image_prompts.json")
        p.write_text(json.dumps({"shots": out}, ensure_ascii=False, indent=2), encoding="utf-8")
        art = ctx.artifact("prompts", p, name="图片提示词表", meta={"shots": len(out)})
        res: dict = {"image_prompts": out, "artifacts": [art]}
        if note:
            res["notes"] = [note]
        return res

    return _run


# ============================ 4 图片生成 ============================
def render(ctx: RunContext):
    @step(ctx, "render", pool="gpu")
    async def _run(state: dict) -> dict:
        shots = state.get("shots") or []
        prompts = {int(p.get("id") or 0): p for p in (state.get("image_prompts") or [])}
        style = state.get("style", "")
        images, notes = [], []
        for i, shot in enumerate(shots):
            sid = int(shot.get("id") or i + 1)
            pf = prompts.get(sid) or {}
            positive = pf.get("positive") or f"{style}，{shot.get('shot_type','')}，{shot.get('visual','')}"
            negative = pf.get("negative") or NEGATIVE
            out = ctx.out_path("images", f"shot_{sid:02d}.png")
            try:
                res = await ctx.generate_image(
                    positive=positive, negative=negative,
                    width=int(_opt(state, "image_width", 1024)),
                    height=int(_opt(state, "image_height", 1024)),
                    out_path=out, tag=f"shot{sid}",
                )
            except Exception as e:
                notes.append(f"图片生成：镜头{sid} 失败（{type(e).__name__}: {e}）")
                continue
            art = ctx.artifact("image", res["path"], name=f"镜头{sid}",
                               meta={"shot": sid, "prompt": positive, "seed": res.get("seed")})
            images.append(art)
        out_res: dict = {"images": images, "artifacts": images}
        if notes:
            out_res["notes"] = notes
        return out_res

    return _run


# ============================ 5 视频提示词 ============================
def video_prompt(ctx: RunContext):
    @step(ctx, "video_prompt", pool="gpu")
    async def _run(state: dict) -> dict:
        shots = state.get("shots") or []
        example = {"shots": [
            {"id": s.get("id"), "camera": MOCK_CAMERA[i % len(MOCK_CAMERA)],
             "motion": f"{s.get('shot_type','')}主体动作自然延续",
             "duration": s.get("duration", 3),
             "prompt": f"{MOCK_CAMERA[i % len(MOCK_CAMERA)]}，{s.get('visual','')}，电影级运镜"}
            for i, s in enumerate(shots)
        ]}
        items: list = []
        note = ""
        try:
            data = await ctx.llm.chat_json(
                [{"role": "user", "content": _filled("video_prompt.md", shots=shots)}], example=example)
            items = data.get("shots") or []
        except Exception as e:
            note = f"视频提示词：模型返回异常（{type(e).__name__}），已用规则拼装兜底"
        by_id = {int(it.get("id") or 0): it for it in items if isinstance(it, dict)}
        out = []
        for i, s in enumerate(shots):
            sid = int(s.get("id") or i + 1)
            it = by_id.get(sid) or example["shots"][i]
            out.append({
                "id": sid,
                "camera": it.get("camera", ""),
                "motion": it.get("motion", ""),
                "duration": it.get("duration", s.get("duration", 3)),
                "prompt": it.get("prompt", ""),
            })
        p = ctx.out_path("video_prompts.json")
        p.write_text(json.dumps({"shots": out}, ensure_ascii=False, indent=2), encoding="utf-8")
        art = ctx.artifact("prompts", p, name="视频提示词表", meta={"shots": len(out)})
        res: dict = {"video_prompts": out, "artifacts": [art]}
        if note:
            res["notes"] = [note]
        return res

    return _run


# ============================ 6 视频生成 ============================
def video(ctx: RunContext):
    @step(ctx, "video", pool="gpu")
    async def _run(state: dict) -> dict:
        if not bool(_opt(state, "video", False)):
            return {"notes": ["视频生成：未开启（options.video=false），运镜表已出，可到导演画布续跑"]}
        shots = state.get("shots") or []
        prompts = {int(p.get("id") or 0): p for p in (state.get("video_prompts") or [])}
        images = {int(a["meta"].get("shot") or 0): a for a in (state.get("images") or [])}
        videos, notes = [], []
        for i, shot in enumerate(shots):
            sid = int(shot.get("id") or i + 1)
            pf = prompts.get(sid) or {}
            prompt = pf.get("prompt") or f"{shot.get('visual','')}"
            out = ctx.out_path("videos", f"shot_{sid:02d}.mp4")
            try:
                res = await ctx.comfy.txt2video(
                    prompt=prompt,
                    image=(images.get(sid) or {}).get("path") or "",
                    duration=float(pf.get("duration") or shot.get("duration") or 4),
                    out_path=out, tag=f"shot{sid}",
                )
            except Exception as e:
                notes.append(f"视频生成：镜头{sid} 跳过（{type(e).__name__}: {e}）")
                continue
            art = ctx.artifact("video", res["path"], name=f"镜头{sid}视频",
                               meta={"shot": sid, "prompt": prompt})
            videos.append(art)
        res_out: dict = {"videos": videos, "artifacts": videos}
        if notes:
            res_out["notes"] = notes
        return res_out

    return _run


# ============================ 7 配音 ============================
def voice(ctx: RunContext):
    @step(ctx, "voice", pool="cpu")
    async def _run(state: dict) -> dict:
        shots = state.get("shots") or []
        audios, notes = [], []
        for i, shot in enumerate(shots):
            sid = int(shot.get("id") or i + 1)
            line = (shot.get("line") or "").strip()
            if not line:
                continue
            out = ctx.out_path("audio", f"shot_{sid:02d}.wav")
            try:
                res = await ctx.tts.synth(line, out)
            except Exception as e:
                notes.append(f"配音：镜头{sid} 失败（{type(e).__name__}: {e}）")
                continue
            art = ctx.artifact("audio", res["path"], name=f"台词{sid}",
                               meta={"shot": sid, "line": line, "voice": res.get("voice")})
            audios.append(art)
        res_out: dict = {"audios": audios, "artifacts": audios}
        if notes:
            res_out["notes"] = notes
        return res_out

    return _run


# ============================ 8 合成 ============================
def assemble(ctx: RunContext):
    @step(ctx, "assemble")
    async def _run(state: dict) -> dict:
        shots = state.get("shots") or []
        images = {a["meta"].get("shot"): a for a in (state.get("images") or [])}
        audios = {a["meta"].get("shot"): a for a in (state.get("audios") or [])}
        videos = {a["meta"].get("shot"): a for a in (state.get("videos") or [])}
        prompts = {p.get("id"): p for p in (state.get("image_prompts") or [])}

        manifest = {
            "title": state.get("title"),
            "style": state.get("style"),
            "prompt": state.get("user_prompt"),
            "shots": [
                {
                    "id": s.get("id"),
                    "shot_type": s.get("shot_type"),
                    "visual": s.get("visual"),
                    "line": s.get("line"),
                    "duration": s.get("duration"),
                    "image_prompt": (prompts.get(s.get("id")) or {}).get("positive", ""),
                    "image": (images.get(s.get("id")) or {}).get("rel", ""),
                    "video": (videos.get(s.get("id")) or {}).get("rel", ""),
                    "audio": (audios.get(s.get("id")) or {}).get("rel", ""),
                }
                for s in shots
            ],
            "notes": list(state.get("notes") or []),
        }
        mpath = ctx.out_path("manifest.json")
        mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

        rows = []
        for s in manifest["shots"]:
            if s["video"]:
                media = f'<video src="{s["video"]}" controls playsinline></video>'
            elif s["image"]:
                media = f'<img src="{s["image"]}" />'
            else:
                media = '<p class="miss">本镜没有图（看出图工位的记录）</p>'
            aud = f'<audio controls src="{s["audio"]}"></audio>' if s["audio"] else ""
            rows.append(
                f'<section><h3>#{s["id"]} {s.get("shot_type","")}</h3>{media}'
                f'<p class="v">{s.get("visual","")}</p>'
                f'<p class="l">{s.get("line","")}</p>{aud}'
                f'<p class="p">{s.get("image_prompt","")}</p></section>'
            )
        notes_html = ""
        if manifest["notes"]:
            notes_html = "<h2>工位记录</h2><ul>" + "".join(f"<li>{n}</li>" for n in manifest["notes"]) + "</ul>"
        html = f"""<!doctype html><meta charset="utf-8"><title>{manifest['title']}</title>
<style>body{{background:#12141a;color:#ddd;font-family:system-ui;max-width:1000px;margin:24px auto;padding:0 16px}}
section{{border:1px solid #2a2e38;border-radius:10px;padding:14px;margin:14px 0;background:#181b22}}
img,video{{max-width:100%;border-radius:8px}}h1{{font-size:22px}}.v{{color:#9aa4b2}}.l{{color:#5ac8b0;font-weight:600;font-size:15px}}
.p{{color:#5c6b7a;font-size:12px}}.miss{{color:#c98}}</style>
<h1>{manifest['title']}</h1><p>{manifest['style']}</p>{''.join(rows)}{notes_html}"""
        hpath = ctx.out_path("preview.html")
        hpath.write_text(html, encoding="utf-8")

        return {
            "package": manifest,
            "artifacts": [
                ctx.artifact("manifest", mpath, name="分镜清单"),
                ctx.artifact("html", hpath, name="预览页"),
            ],
        }

    return _run


# ============================ 9 发布 ============================
def publish(ctx: RunContext):
    @step(ctx, "publish", pool="net")
    async def _run(state: dict) -> dict:
        payload = {
            "run_id": state.get("run_id"),
            "tenant_id": state.get("tenant_id"),
            "pack_id": state.get("pack_id"),
            "title": state.get("title"),
            "style": state.get("style"),
            "prompt": state.get("user_prompt"),
            "shots": (state.get("package") or {}).get("shots", []),
            "artifacts": state.get("artifacts") or [],
        }
        res = await ctx.sink.push(payload)
        receipt = ctx.out_path("publish.json")
        receipt.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"artifacts": [ctx.artifact("publish", receipt, name="推送回执", meta=res)]}

    return _run
