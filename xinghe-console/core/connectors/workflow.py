"""通用 ComfyUI 工作流装配器：按 class_type 识别角色，不认节点 ID。

用户的工作流是 ComfyUI「保存 API 格式」导出的，节点 ID 每次导出都不同，
所以按节点类型识别提示词/参考图/时长/输出角色，用户可增删改换工作流。
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from pathlib import Path

import httpx

PROMPT_TYPES = {"PrimitiveStringMultiline", "CLIPTextEncode", "TextEncodeQwenImage21", "StringLiteral", "PrimitiveString"}
IMAGE_LOAD_TYPES = {"LoadImage", "LoadImageOutput"}
DURATION_TYPES = {"PrimitiveFloat", "PrimitiveInt"}
SEED_TYPES = {"PrimitiveInt", "RandomNoise"}
VIDEO_SAVE_TYPES = {"SaveVideo", "SaveVideoWebM"}


def probe(wf: dict) -> dict:
    roles = {"prompt_nodes": [], "image_nodes": [], "duration_nodes": [], "seed_nodes": [],
             "video_outputs": [], "autogrow_keys": [], "video_core": []}
    for nid, node in wf.items():
        if not isinstance(node, dict):
            continue
        ct = node.get("class_type", "")
        ins = node.get("inputs", {}) or {}
        if ct in PROMPT_TYPES and ("value" in ins or "text" in ins):
            roles["prompt_nodes"].append(nid)
        if ct in IMAGE_LOAD_TYPES:
            roles["image_nodes"].append(nid)
        if ct in DURATION_TYPES and "value" in ins:
            roles["duration_nodes"].append(nid)
        if ct in SEED_TYPES and ("noise_seed" in ins or "value" in ins):
            roles["seed_nodes"].append(nid)
        if ct in VIDEO_SAVE_TYPES:
            roles["video_outputs"].append(nid)
        if "Video" in ct and any("ref_image" in str(k) for k in ins):
            roles["video_core"].append(nid)
        for k in ins:
            if "ref_image_" in str(k):
                roles["autogrow_keys"].append((nid, k))
    return roles


def describe(wf: dict) -> dict:
    r = probe(wf)
    classes = sorted({n.get("class_type", "") for n in wf.values() if isinstance(n, dict)})
    kind = "video" if r["video_outputs"] or r["video_core"] else "image"
    return {"kind": kind, "prompt_slots": len(r["prompt_nodes"]), "image_slots": len(r["image_nodes"]),
            "duration_slots": len(r["duration_nodes"]), "supports_multi_reference": bool(r["autogrow_keys"]),
            "node_count": len([n for n in wf.values() if isinstance(n, dict) and "class_type" in n]),
            "classes": classes}


def inject(wf: dict, *, prompt: str, images: list[str] | None = None,
           duration: float | None = None, seed: int | None = None, prefix: str = "xinghe") -> dict:
    out = json.loads(json.dumps(wf, ensure_ascii=False))
    r = probe(out)
    images = images or []

    target = None
    for nid in r["prompt_nodes"]:
        if out[nid].get("class_type") in {"PrimitiveStringMultiline", "StringLiteral", "PrimitiveString"}:
            target = nid
            break
    if target is None and r["prompt_nodes"]:
        target = r["prompt_nodes"][0]
    if target:
        node = out[target]
        key = "value" if "value" in node["inputs"] else "text"
        node["inputs"][key] = prompt

    load_nodes = list(r["image_nodes"])
    for i, nid in enumerate(load_nodes):
        if i < len(images):
            out[nid]["inputs"]["image"] = images[i]

    # 多参考图：克隆 LoadImage 及其下游 resize 链，接到自动增长槽
    if len(images) > len(load_nodes) and r["autogrow_keys"] and load_nodes:
        seed_nid = load_nodes[0]
        core_nid, grow_key = r["autogrow_keys"][0]
        prefix_key = grow_key.split(".", 1)[0]
        field = grow_key.split(".")[-1]
        downstream = []
        for nid, node in out.items():
            if not isinstance(node, dict):
                continue
            for v in (node.get("inputs") or {}).values():
                if isinstance(v, list) and v and v[0] == seed_nid:
                    downstream.append(nid)
        for extra in images[len(load_nodes):]:
            new_ids = {}
            for old_nid in [seed_nid] + downstream:
                if old_nid not in out:
                    continue
                new_id = str(max(int(x) for x in out.keys() if str(x).isdigit()) + 1)
                new_ids[old_nid] = new_id
                out[new_id] = json.loads(json.dumps(out[old_nid], ensure_ascii=False))
            if seed_nid in new_ids:
                out[new_ids[seed_nid]]["inputs"]["image"] = extra
            for old_nid, new_id in new_ids.items():
                for nid, node in out.items():
                    if not isinstance(node, dict) or nid in new_ids:
                        continue
                    for k, v in (node.get("inputs") or {}).items():
                        if isinstance(v, list) and v and v[0] == old_nid:
                            node["inputs"][k] = [new_id] + list(v[1:])
            idx = sum(1 for k in out[core_nid]["inputs"] if str(k).startswith(prefix_key + "."))
            tail = new_ids.get(downstream[0]) if downstream else new_ids.get(seed_nid)
            if tail:
                out[core_nid]["inputs"][f"{prefix_key}.{field[:-1]}{idx}"] = [tail, 0]

    if duration is not None:
        for nid in r["duration_nodes"]:
            cur = out[nid]["inputs"].get("value")
            if isinstance(cur, (int, float)) and cur > 10:
                continue
            out[nid]["inputs"]["value"] = float(duration)
            break

    if seed is not None:
        for nid in r["seed_nodes"]:
            for k in ("noise_seed", "seed", "value"):
                if k in out[nid]["inputs"]:
                    out[nid]["inputs"][k] = int(seed)
                    break
            break

    for nid in r["video_outputs"]:
        if "filename_prefix" in out[nid]["inputs"]:
            out[nid]["inputs"]["filename_prefix"] = prefix
    return out


async def submit(client: httpx.AsyncClient, base_url: str, wf: dict, *, out_path: Path,
                 kind: str = "video", timeout: float = 1800, pool=None, log=None) -> dict:
    base = base_url.rstrip("/")
    cid = uuid.uuid4().hex
    out_path.parent.mkdir(parents=True, exist_ok=True)

    async def _do():
        r = await client.post(f"{base}/prompt", json={"prompt": wf, "client_id": cid})
        if r.status_code != 200:
            raise RuntimeError(f"ComfyUI 提交失败 {r.status_code}: {r.text[:400]}")
        pid = r.json()["prompt_id"]
        if log:
            log("comfy.submit", prompt_id=pid, kind=kind)
        deadline = time.time() + timeout
        last_report = 0
        while time.time() < deadline:
            h = await client.get(f"{base}/history/{pid}")
            entry = (h.json() or {}).get(pid) if h.status_code == 200 else None
            if entry:
                st = (entry.get("status") or {}).get("status_str")
                if st == "error":
                    msgs = entry.get("status", {}).get("messages", [])
                    detail = next((m[1].get("exception_message") for m in msgs
                                   if isinstance(m, list) and m[0] == "execution_error"), str(entry.get("status"))[:300])
                    raise RuntimeError(f"ComfyUI 执行失败: {detail}")
                for node_out in (entry.get("outputs") or {}).values():
                    for key in ("gifs", "videos", "images"):
                        items = node_out.get(key) or []
                        if items and items[0].get("filename"):
                            info = items[0]
                            v = await client.get(f"{base}/view", params={
                                "filename": info["filename"], "subfolder": info.get("subfolder", ""),
                                "type": info.get("type", "output")})
                            v.raise_for_status()
                            out_path.write_bytes(v.content)
                            return {"path": str(out_path), "prompt_id": pid, "meta": info.get("metadata") or {}}
            elapsed = int(time.time())
            if log and elapsed - last_report >= 30:
                log("comfy.waiting", prompt_id=pid, elapsed=elapsed)
                last_report = elapsed
            await asyncio.sleep(3)
        raise TimeoutError(f"ComfyUI 超时（prompt_id={pid}）")

    if pool:
        async with pool.acquire("gpu"):
            return await _do()
    return await _do()


async def upload_image(client: httpx.AsyncClient, base_url: str, path: Path) -> str:
    path = Path(path)
    with path.open("rb") as f:
        files = {"image": (path.name, f, "image/png")}
        r = await client.post(f"{base_url.rstrip('/')}/upload/image",
                              files=files, data={"type": "input", "overwrite": "true"})
    if r.status_code != 200:
        raise RuntimeError(f"上传参考图失败 {r.status_code}: {r.text[:300]}")
    return r.json().get("name", path.name)


__all__ = ["probe", "describe", "inject", "submit", "upload_image"]
