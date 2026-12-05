"""漫流自动化包 v0.7 十个 AI 员工工位。

文本工位 → Strata；生图 → ComfyUI Qwen-Image 2.1；生视频 → ComfyUI H3 r2v（可插拔）。
"""
from __future__ import annotations

import json
import random
import re
from pathlib import Path

from core.decorators import step


def _save(ctx, name: str, content: str):
    p = ctx.out_path(name)
    p.write_text(content, encoding="utf-8")
    return p


def _dump(ctx, name: str, obj):
    return _save(ctx, name, json.dumps(obj, ensure_ascii=False, indent=2))


def _sys(role: str) -> dict:
    return {"role": "system", "content": (
        "你是漫流短剧自动化流水线里的专业AI员工。严格按要求输出，不要客套话，不要markdown代码块。"
        "你产出的每一段都会直接被下一个AI工位读取，务必结构化、信息完整。" + role
    )}


def _asset_code(category: str, idx: int) -> str:
    prefix = {"人物": "C", "场景": "S", "道具": "P"}.get(category, "A")
    return f"{prefix}{idx:02d}"


# ---------------------------------------------------------------- 文本工位
def premise(ctx):
    @step(ctx, "premise", pool="gpu", timeout=900)
    async def _node(state):
        obj = await ctx.llm.chat_json([
            _sys("当前工位：总纲。写全剧分季主线、世界观、核心冲突、人物弧光。"),
            {"role": "user", "content": (
                f"创作需求：{state.get('user_prompt') or ''}\n\n输出 JSON：\n"
                '{"title":"剧名","logline":"一句话梗概","world":"世界观设定",'
                '"conflict":"核心冲突","seasons":[{"n":1,"theme":"本季主题","arc":"人物弧光"}]}'
            )},
        ], example={"title": "", "logline": "", "world": "", "conflict": "", "seasons": []}, max_tokens=3000)
        p = _dump(ctx, "01_premise.json", obj)
        return {"title": obj.get("title", ""), "premise": obj,
                "artifacts": [ctx.artifact("premise", p, name="总纲")]}
    return _node


def outline(ctx):
    @step(ctx, "outline", pool="gpu", timeout=900)
    async def _node(state):
        obj = await ctx.llm.chat_json([
            _sys("当前工位：大纲。把总纲拆成单季节奏，标出起承转合与高潮分布。"),
            {"role": "user", "content": (
                f"剧名：{state.get('title','')}\n总纲：{json.dumps(state.get('premise') or {}, ensure_ascii=False)}\n\n"
                '输出 JSON：{"season":1,"acts":[{"name":"开端","episodes":"1-3","beat":"关键事件"}],"climax":"高潮"}'
            )},
        ], example={"season": 1, "acts": [], "climax": ""}, max_tokens=3000)
        p = _dump(ctx, "02_outline.json", obj)
        return {"outline": obj, "artifacts": [ctx.artifact("outline", p, name="大纲")]}
    return _node


def setting(ctx):
    @step(ctx, "setting", pool="gpu", timeout=900)
    async def _node(state):
        obj = await ctx.llm.chat_json([
            _sys("当前工位：设定。人物/场景/道具逐项列出并编号：人物C01起、场景S01起、道具P01起。每项给完整可生图的外观描述。"),
            {"role": "user", "content": (
                f"剧名：{state.get('title','')}\n大纲：{json.dumps(state.get('outline') or {}, ensure_ascii=False)}\n\n"
                '输出 JSON：{"characters":[{"code":"C01","name":"姓名","look":"外貌服装细节"}],'
                '"scenes":[{"code":"S01","name":"场景名","look":"环境光线陈设"}],'
                '"props":[{"code":"P01","name":"道具名","look":"外形材质"}]}'
                "\n至少 1 个人物、1 个场景；编号严格按 C01/S01/P01 递增。"
            )},
        ], example={"characters": [], "scenes": [], "props": []}, max_tokens=4000)
        p = _dump(ctx, "03_setting.json", obj)
        return {"setting": obj, "artifacts": [ctx.artifact("setting", p, name="设定表")]}
    return _node


def episode(ctx):
    @step(ctx, "episode", pool="gpu", timeout=900)
    async def _node(state):
        opts = state.get("options") or {}
        count = int(opts.get("episode_count") or 1)
        seconds = int(opts.get("episode_seconds") or 60)
        obj = await ctx.llm.chat_json([
            _sys(f"当前工位：分集大纲。写 {count} 集，每集约 {seconds} 秒，每集给场景列表和钩子。"),
            {"role": "user", "content": (
                f"剧名：{state.get('title','')}\n设定：{json.dumps(state.get('setting') or {}, ensure_ascii=False)}\n\n"
                '输出 JSON：{"episodes":[{"n":1,"title":"本集标题","hook":"开场钩子",'
                '"scenes":[{"n":1,"summary":"本场梗概","duration":15}]}]}'
                "\n本集所有场景 duration 合计约等于每集秒数。"
            )},
        ], example={"episodes": []}, max_tokens=4000)
        p = _dump(ctx, "04_episode.json", obj)
        return {"episodes": obj.get("episodes") or [],
                "artifacts": [ctx.artifact("episode", p, name="分集大纲")]}
    return _node


def script(ctx):
    @step(ctx, "script", pool="gpu", timeout=900)
    async def _node(state):
        obj = await ctx.llm.chat_json([
            _sys("当前工位：剧本正文。按分集大纲逐场写正文，每场拆成若干分镜，每镜给画面描述、台词、运镜。"),
            {"role": "user", "content": (
                f"剧名：{state.get('title','')}\n设定：{json.dumps(state.get('setting') or {}, ensure_ascii=False)}\n"
                f"分集：{json.dumps(state.get('episodes') or [], ensure_ascii=False)}\n\n"
                '输出 JSON：{"title":"剧名","scenes":[{"episode":1,"n":1,"summary":"本场梗概",'
                '"shots":[{"n":1,"visual":"画面描述（含参考的人物/场景名）","line":"台词","motion":"运镜"}]}]}'
                "\n每场 1-2 个分镜。visual 里务必写出涉及的人物名、场景名、道具名，后面要据此匹配资产图。"
            )},
        ], example={"title": "", "scenes": []}, max_tokens=6000)
        p = _dump(ctx, "05_script.json", obj)
        md = _save(ctx, "05_script.md", _script_md(obj))
        return {"script": obj,
                "artifacts": [ctx.artifact("script", p, name="剧本正文JSON"),
                              ctx.artifact("script", md, name="剧本正文")]}
    return _node


def _script_md(obj: dict) -> str:
    lines = [f"# {obj.get('title','剧本')}", ""]
    for sc in obj.get("scenes") or []:
        lines += [f"## 第{sc.get('episode',1)}集 · 场{sc.get('n',1)}", sc.get("summary", ""), ""]
        for sh in sc.get("shots") or []:
            lines += [f"### 镜{sh.get('n',1)}", f"- 画面：{sh.get('visual','')}",
                      f"- 台词：{sh.get('line','')}", f"- 运镜：{sh.get('motion','')}", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------- 资产生图提示词
def asset_prompt(ctx):
    @step(ctx, "asset_prompt", pool="gpu", timeout=900)
    async def _node(state):
        mode = str((state.get("options") or {}).get("asset_prompt_mode") or "general")
        st = state.get("setting") or {}
        style_note = ("Midjourney 风格参数 --ar 16:9 --style raw" if mode == "midjourney"
                      else "通用生图提示词，写实国风电影感，细节丰富")
        obj = await ctx.llm.chat_json([
            _sys(f"当前工位：资产生图提示词。给设定表里每个编号资产写一条可直接生图的提示词。风格：{style_note}。"),
            {"role": "user", "content": (
                f"设定表：{json.dumps(st, ensure_ascii=False)}\n\n"
                '输出 JSON：{"items":[{"code":"C01","category":"人物","name":"姓名",'
                '"prompt":"完整生图正向提示词","negative":"负向提示词"}]}'
                "\n每个 code 必须与设定表一致，一条资产一条提示词，不得遗漏。"
            )},
        ], example={"items": []}, max_tokens=5000)
        items = obj.get("items") or []
        have = {str(i.get("code")) for i in items}
        for cat, key in (("人物", "characters"), ("场景", "scenes"), ("道具", "props")):
            for i, a in enumerate((st.get(key) or []), 1):
                code = str(a.get("code") or _asset_code(cat, i))
                if code in have:
                    continue
                items.append({"code": code, "category": cat, "name": a.get("name", ""),
                              "prompt": f"{a.get('name','')}，{a.get('look','')}，国风电影质感，细节丰富",
                              "negative": "低清, 模糊, 畸形, 文字水印"})
                have.add(code)
        obj["items"] = items
        p = _dump(ctx, "06_asset_prompts.json", obj)
        md = _save(ctx, "06_asset_prompts.md", _asset_md(items))
        notes = []
        if mode == "midjourney":
            notes = ["资产生图提示词为 Midjourney 专用格式：已出词，生图工位跳过（需另接 MJ API）"]
        return {"asset_prompt_mode": mode, "asset_prompts": items, "notes": notes,
                "artifacts": [ctx.artifact("asset_prompt", p, name="资产生图提示词"),
                              ctx.artifact("asset_prompt", md, name="提示词清单")]}
    return _node


def _asset_md(items: list) -> str:
    lines = ["# 资产生图提示词", ""]
    for it in items:
        lines += [f"## {it.get('code')} · {it.get('category')} · {it.get('name','')}",
                  f"- 正向：{it.get('prompt','')}", f"- 负向：{it.get('negative','')}", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------- 资产生图（真机）
def asset_image(ctx):
    @step(ctx, "asset_image", pool="gpu", timeout=3600)
    async def _node(state):
        mode = str((state.get("options") or {}).get("asset_prompt_mode") or "general")
        items = state.get("asset_prompts") or []
        limit = int((state.get("options") or {}).get("max_assets") or 99)
        if mode == "midjourney":
            return {"assets": [], "notes": ["MJ 专用词只出词，生图跳过"]}
        out = []
        opts = state.get("options") or {}
        width = int(opts.get("image_width") or 1024)
        height = int(opts.get("image_height") or 1024)
        for it in items[:limit]:
            code = str(it.get("code") or "A")
            if not str(it.get("prompt") or "").strip():
                continue
            suffix = re.sub(r"[^\w\u4e00-\u9fa5]+", "_", str(it.get("name", "")))[:12]
            path = ctx.out_path("assets", f"{code}_{suffix}.png")
            ctx.log("asset.generate", code=code, name=it.get("name", ""), prompt=str(it.get("prompt"))[:80])
            try:
                r = await ctx.comfy.txt2img(
                    positive=str(it.get("prompt")), negative=str(it.get("negative") or ""),
                    width=width, height=height, seed=random.randint(1, 2**31-1),
                    out_path=path, tag=code)
                out.append(ctx.artifact("asset_image", path, name=f"{code} {it.get('name','')}",
                                        meta={"code": code, "category": it.get("category", "")}))
                ctx.log("asset.done", code=code, path=r["path"])
            except Exception as e:
                ctx.log("asset.fail", code=code, error=str(e)[:200])
                ctx.alert("warn", f"资产 {code} 生图失败：{str(e)[:120]}")
        return {"assets": out, "notes": [f"资产生图完成 {len(out)}/{min(len(items),limit)}"]}
    return _node


# ---------------------------------------------------------------- 生视频提示词
def video_prompt(ctx):
    @step(ctx, "video_prompt", pool="gpu", timeout=900)
    async def _node(state):
        assets = state.get("asset_prompts") or []
        codes = [str(a.get("code")) for a in assets]
        names = {str(a.get("code")): a.get("name", "") for a in assets}
        shots = []
        for sc in (state.get("script") or {}).get("scenes") or []:
            for sh in (sc.get("shots") or []):
                shots.append({"episode": sc.get("episode", 1), "scene": sc.get("n", 1),
                              "shot": sh.get("n", 1), "visual": sh.get("visual", ""),
                              "line": sh.get("line", ""), "motion": sh.get("motion", "")})
        obj = await ctx.llm.chat_json([
            _sys("当前工位：生视频提示词拆分。按集/场/分镜编号逐条写 H3 参考生视频词；"
                 "素材清单里每张参考图必须带 [资产:类别/资产code] 锚点，code 只能从给定列表选。"),
            {"role": "user", "content": (
                f"可用资产（code→名称）：{json.dumps(names, ensure_ascii=False)}\n"
                f"分镜清单：{json.dumps(shots[:12], ensure_ascii=False)}\n\n"
                '输出 JSON：{"items":[{"code":"E01S01T01","episode":1,"scene":1,"shot":1,'
                '"prompt":"H3视频词：画面动作+运镜+台词",'
                '"refs":["C01","S01"],"duration":5}]}'
                "\nrefs 里只能填给定 code；每条至少 1 个人物或场景资产。"
            )},
        ], example={"items": []}, max_tokens=5000)
        items = obj.get("items") or []
        if not items and shots:
            for sh in shots[:12]:
                ref = codes[0] if codes else ""
                items.append({"code": f"E{sh['episode']:02d}S{sh['scene']:02d}T{sh['shot']:02d}",
                              "episode": sh["episode"], "scene": sh["scene"], "shot": sh["shot"],
                              "prompt": f"{sh['visual']}，{sh['motion']}。{sh['line']}",
                              "refs": [ref] if ref else [], "duration": 5})
        for it in items:
            it["refs"] = [str(r) for r in (it.get("refs") or []) if str(r) in codes]
            it["duration"] = float(it.get("duration") or 5)
        p = _dump(ctx, "07_video_prompts.json", obj)
        md = _save(ctx, "07_video_prompts.md", _video_md(items))
        return {"video_prompts": items,
                "artifacts": [ctx.artifact("video_prompt", p, name="生视频提示词"),
                              ctx.artifact("video_prompt", md, name="视频词清单")]}
    return _node


def _video_md(items: list) -> str:
    lines = ["# 生视频提示词（按集/场/分镜编号）", ""]
    for it in items:
        lines += [f"## {it.get('code')}", f"- 提示词：{it.get('prompt','')}",
                  f"- 资产锚点：{', '.join('[资产:'+str(r)+']' for r in (it.get('refs') or []))}",
                  f"- 时长：{it.get('duration',5)} 秒", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------- 参考生视频（真机）
def video(ctx):
    @step(ctx, "video", pool="gpu", timeout=7200)
    async def _node(state):
        items = state.get("video_prompts") or []
        by_code = {str(a.get("meta", {}).get("code")): a.get("path") for a in (state.get("assets") or [])}
        opts = state.get("options") or {}
        limit = int(opts.get("max_videos") or 99)
        wf = str(opts.get("video_workflow") or "packs/manju/workflows/h3_ref2v.json")
        out = []
        for it in items[:limit]:
            code = str(it.get("code") or "V")
            refs = [by_code[r] for r in (it.get("refs") or []) if r in by_code and by_code[r]]
            prompt = str(it.get("prompt") or "")
            if not prompt:
                continue
            path = ctx.out_path("videos", f"{code}.mp4")
            ctx.log("video.generate", code=code, refs=it.get("refs") or [], prompt=prompt[:80])
            try:
                r = await ctx.comfy.ref2video(
                    prompt=prompt, images=refs, duration=float(it.get("duration") or 5),
                    out_path=path, workflow_path=wf, prefix=f"xinghe_{code}", log=ctx.log)
                out.append(ctx.artifact("video", path, name=f"{code} 镜头视频",
                                        meta={"code": code, "prompt_id": r.get("prompt_id"),
                                              "refs": it.get("refs") or []}))
                ctx.log("video.done", code=code, path=r["path"], prompt_id=r.get("prompt_id"))
            except Exception as e:
                ctx.log("video.fail", code=code, error=str(e)[:300])
                ctx.alert("warn", f"视频 {code} 生成失败：{str(e)[:150]}")
        return {"videos": out, "notes": [f"参考生视频完成 {len(out)}/{min(len(items),limit)}"]}
    return _node


# ---------------------------------------------------------------- 成品打包
def publish(ctx):
    @step(ctx, "publish", pool="", timeout=120, verify=False)
    async def _node(state):
        assets = state.get("assets") or []
        videos = state.get("videos") or []
        pkg = {
            "title": state.get("title", ""),
            "prompt": state.get("user_prompt", ""),
            "station_outputs": {
                "premise": state.get("premise"), "outline": state.get("outline"),
                "setting": state.get("setting"), "episode": state.get("episodes"),
                "script": state.get("script"), "asset_prompts": state.get("asset_prompts"),
                "video_prompts": state.get("video_prompts"),
            },
            "assets": [{"code": a.get("meta", {}).get("code"), "path": a.get("path")} for a in assets],
            "videos": [{"code": v.get("meta", {}).get("code"), "path": v.get("path")} for v in videos],
            "notes": state.get("notes") or [],
        }
        p = _dump(ctx, "result.json", pkg)
        html = ctx.out_path("preview.html")
        html.write_text(_preview_html(pkg), encoding="utf-8")
        return {"package": pkg,
                "artifacts": [ctx.artifact("publish", p, name="成品清单"),
                              ctx.artifact("publish", html, name="预览页")]}
    return _node


def _preview_html(pkg: dict) -> str:
    assets = "".join(f'<li><a href="{a["path"]}">{a["code"]}</a></li>' for a in pkg["assets"])
    vids = "".join(f'<li><a href="{v["path"]}">{v["code"]}</a></li>' for v in pkg["videos"])
    return ("<html><meta charset='utf-8'><title>" + str(pkg["title"]) + "</title><body>"
            "<h1>" + str(pkg["title"]) + "</h1><p>指令：" + str(pkg["prompt"]) + "</p>"
            "<h2>资产图</h2><ul>" + assets + "</ul><h2>镜头视频</h2><ul>" + vids + "</ul>"
            "</body></html>")
