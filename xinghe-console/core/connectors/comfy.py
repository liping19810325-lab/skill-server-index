"""ComfyUI 连接器：标准 /prompt → /history → /view 三段式。

行业包不写工作流细节，只传「提示词 + 尺寸 + 随机种子」，
具体工作流用 ComfyUI 导出的 API 格式 JSON 模板，占位符替换后提交。
模板占位符：{{positive}} {{negative}} {{seed}} {{width}} {{height}} {{prefix}}
"""
from __future__ import annotations

import asyncio
import json
import random
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

from .base import BaseConnector


class VideoNotConfigured(RuntimeError):
    """没配生视频工作流 / 当前模式产不了视频——工位记一笔跳过，不算失败。"""


def _fill(obj: Any, mapping: dict[str, Any]) -> Any:
    if isinstance(obj, dict):
        return {k: _fill(v, mapping) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_fill(v, mapping) for v in obj]
    if isinstance(obj, str):
        s = obj
        for k, v in mapping.items():
            s = s.replace("{{" + k + "}}", str(v))
        # 纯数字占位符要还原成数字类型，否则 ComfyUI 校验失败
        if s.isdigit() and len(s) < 10 and obj.startswith("{{") and obj.endswith("}}"):
            return int(s)
        return s
    return obj


class ComfyClient(BaseConnector):
    name = "comfy"

    def __init__(self, cfg, *, mock: bool = False, pool=None, root: Path | None = None):
        super().__init__(cfg, mock=mock, pool=pool)
        self.root = root or Path(".")
        self._client = httpx.AsyncClient(timeout=float(cfg.timeout or 600))
        self._template: dict | None = None

    def _video_base(self) -> str:
        """生视频地址：视频预设可自带独立 ComfyUI 地址，未填则回退生图地址。"""
        return str(getattr(self.cfg, "video_base_url", "") or self.cfg.base_url or "").rstrip("/")

    async def close(self) -> None:
        await self._client.aclose()

    def _load_template(self) -> dict:
        if self._template is not None:
            return self._template
        path = Path(self.cfg.workflow or "")
        if not path.is_absolute():
            path = self.root / path
        if not path.exists():
            raise FileNotFoundError(f"找不到 ComfyUI 工作流模板：{path}")
        self._template = json.loads(path.read_text(encoding="utf-8"))
        return self._template

    async def txt2img(
        self,
        *,
        positive: str,
        negative: str = "",
        width: int = 1024,
        height: int = 1024,
        seed: int | None = None,
        out_path: Path,
        tag: str = "",
    ) -> dict:
        seed = seed if seed is not None else random.randint(1, 2**31 - 1)
        out_path.parent.mkdir(parents=True, exist_ok=True)

        if self.mock:
            await self._mock_image(out_path, tag or positive[:20], width, height)
            return {"path": str(out_path), "seed": seed, "prompt_id": "mock"}

        if (getattr(self.cfg, "provider", "") or "").lower() == "openai":
            return await self._openai_image(
                positive=positive, negative=negative, width=width, height=height,
                seed=seed, out_path=out_path,
            )

        wf = _fill(
            self._load_template(),
            {
                "positive": positive,
                "negative": negative,
                "seed": seed,
                "width": width,
                "height": height,
                "prefix": f"xinghe_{int(time.time())}",
            },
        )
        base = self.cfg.base_url.rstrip("/")
        client_id = uuid.uuid4().hex

        async with self.pool.acquire("gpu") if self.pool else _null():
            r = await self._client.post(f"{base}/prompt", json={"prompt": wf, "client_id": client_id})
            r.raise_for_status()
            prompt_id = r.json()["prompt_id"]

            deadline = time.time() + float(self.cfg.timeout or 600)
            image_info = None
            while time.time() < deadline:
                h = await self._client.get(f"{base}/history/{prompt_id}")
                if h.status_code == 200:
                    hist = h.json() or {}
                    entry = hist.get(prompt_id)
                    if entry:
                        for node_out in (entry.get("outputs") or {}).values():
                            imgs = node_out.get("images") or []
                            if imgs:
                                image_info = imgs[0]
                                break
                        if image_info:
                            break
                        status = (entry.get("status") or {}).get("status_str")
                        if status == "error":
                            raise RuntimeError(f"ComfyUI 执行失败：{entry.get('status')}")
                await asyncio.sleep(1.5)

            if not image_info:
                raise TimeoutError(f"ComfyUI 出图超时（prompt_id={prompt_id}）")

            v = await self._client.get(
                f"{base}/view",
                params={
                    "filename": image_info["filename"],
                    "subfolder": image_info.get("subfolder", ""),
                    "type": image_info.get("type", "output"),
                },
            )
            v.raise_for_status()
            out_path.write_bytes(v.content)

        return {"path": str(out_path), "seed": seed, "prompt_id": prompt_id}

    # ---- 文生视频（ComfyUI 视频工作流 / 图生视频） ----
    async def txt2video(
        self,
        *,
        prompt: str,
        image: str = "",
        duration: float = 4.0,
        out_path: Path,
        tag: str = "",
    ) -> dict:
        """模板占位符：{{prompt}} {{image}} {{duration}} {{prefix}} {{seed}}"""
        if self.mock:
            raise VideoNotConfigured("离线模拟模式不产出视频")
        wf_path = (getattr(self.cfg, "video_workflow", "") or "").strip()
        if not wf_path:
            raise VideoNotConfigured("未配置生视频工作流（参数设置 → 生图通道 → 视频工作流模板）")
        if (getattr(self.cfg, "provider", "") or "").lower() == "openai":
            raise VideoNotConfigured("第三方生视频请用导演画布的 Seedance，或改填 ComfyUI 视频工作流")

        path = Path(wf_path)
        if not path.is_absolute():
            path = self.root / path
        if not path.exists():
            raise VideoNotConfigured(f"找不到视频工作流模板：{path}")
        wf = _fill(
            json.loads(path.read_text(encoding="utf-8")),
            {
                "prompt": prompt,
                "image": image,
                "duration": duration,
                "prefix": f"xinghe_v_{int(time.time())}",
                "seed": random.randint(1, 2**31 - 1),
            },
        )
        base = self._video_base()
        client_id = uuid.uuid4().hex
        out_path.parent.mkdir(parents=True, exist_ok=True)

        async with self.pool.acquire("gpu") if self.pool else _null():
            r = await self._client.post(f"{base}/prompt", json={"prompt": wf, "client_id": client_id})
            r.raise_for_status()
            prompt_id = r.json()["prompt_id"]

            deadline = time.time() + float(self.cfg.timeout or 1800)
            info = None
            while time.time() < deadline:
                h = await self._client.get(f"{base}/history/{prompt_id}")
                if h.status_code == 200:
                    entry = (h.json() or {}).get(prompt_id)
                    if entry:
                        for node_out in (entry.get("outputs") or {}).values():
                            for key in ("gifs", "videos", "images"):
                                items = node_out.get(key) or []
                                if items:
                                    info = items[0]
                                    break
                            if info:
                                break
                        if info:
                            break
                        if (entry.get("status") or {}).get("status_str") == "error":
                            raise RuntimeError(f"ComfyUI 视频执行失败：{entry.get('status')}")
                await asyncio.sleep(3)

            if not info:
                raise TimeoutError(f"ComfyUI 生视频超时（prompt_id={prompt_id}）")

            v = await self._client.get(
                f"{base}/view",
                params={
                    "filename": info["filename"],
                    "subfolder": info.get("subfolder", ""),
                    "type": info.get("type", "output"),
                },
            )
            v.raise_for_status()
            out_path.write_bytes(v.content)

        return {"path": str(out_path), "prompt_id": prompt_id}

    # ---- 通用可插拔参考生视频（按 class_type 装配，不认节点 ID） ----
    async def ref2video(
        self, *, prompt: str, images: list | None = None, duration: float = 5.0,
        out_path: Path, workflow_path: str | Path | None = None, prefix: str = "xinghe", log=None,
    ) -> dict:
        from .workflow import describe, inject, submit, upload_image

        if self.mock:
            raise VideoNotConfigured("离线模拟模式不产出视频")
        wf_path = Path(workflow_path or getattr(self.cfg, "video_workflow", "") or "")
        if not wf_path.is_absolute():
            wf_path = self.root / wf_path
        if not wf_path.exists():
            raise VideoNotConfigured(f"找不到生视频工作流：{wf_path}")

        wf = json.loads(wf_path.read_text(encoding="utf-8"))
        spec = describe(wf)
        if spec["kind"] != "video":
            raise VideoNotConfigured(f"这份工作流没有 SaveVideo 输出节点：{spec['classes']}")

        video_base = self._video_base()
        names: list[str] = []
        for p in (images or []):
            p = Path(p)
            if p.exists():
                names.append(await upload_image(self._client, video_base, p))

        built = inject(wf, prompt=prompt, images=names, duration=duration,
                       seed=random.randint(1, 2**31 - 1), prefix=prefix)
        return await submit(self._client, video_base, built, out_path=out_path, kind="video",
                            timeout=float(getattr(self.cfg, "timeout", 0) or 1800), pool=self.pool, log=log)

    # ---- 第三方生图接口（OpenAI 兼容 /images/generations） ----
    async def _openai_image(
        self, *, positive: str, negative: str, width: int, height: int,
        seed: int, out_path: Path,
    ) -> dict:
        base = self.cfg.base_url.rstrip("/")
        if not base:
            raise RuntimeError("第三方生图接口没配 base_url，去总控台「参数设置 → 连接器」里填")
        headers = {"Content-Type": "application/json"}
        if self.cfg.api_key:
            headers["Authorization"] = f"Bearer {self.cfg.api_key}"
        body = {
            "model": self.cfg.model or "doubao-seedream-4-0-250828",
            "prompt": positive + (f"\n负向：{negative}" if negative else ""),
            "size": f"{width}x{height}",
            "response_format": "b64_json",
            "seed": seed,
        }
        async with self.pool.acquire("net") if self.pool else _null():
            r = await self._client.post(f"{base}/images/generations", json=body, headers=headers)
            if r.status_code >= 400:
                raise RuntimeError(f"第三方生图失败 {r.status_code}：{r.text[:200]}")
            data = (r.json() or {}).get("data") or []
            if not data:
                raise RuntimeError("第三方生图返回空数据")
            item = data[0]
            if item.get("b64_json"):
                import base64

                out_path.write_bytes(base64.b64decode(item["b64_json"]))
            elif item.get("url"):
                img = await self._client.get(item["url"])
                img.raise_for_status()
                out_path.write_bytes(img.content)
            else:
                raise RuntimeError("第三方生图返回既没有 b64_json 也没有 url")
        return {"path": str(out_path), "seed": seed, "prompt_id": "api"}

    # ---- 离线占位图 ----
    async def _mock_image(self, out_path: Path, text: str, width: int, height: int) -> None:
        try:
            from PIL import Image, ImageDraw

            w, h = 768, max(512, int(768 * height / max(width, 1)))
            img = Image.new("RGB", (w, h), (24, 26, 32))
            d = ImageDraw.Draw(img)
            d.rectangle([12, 12, w - 12, h - 12], outline=(90, 200, 180), width=3)
            d.text((36, 40), "MOCK SHOT", fill=(90, 200, 180))
            d.text((36, 70), f"seed-frame {random.randint(1000,9999)}", fill=(200, 200, 200))
            # 中文可能无字体，用矩形条模拟排版占位
            for i in range(4):
                y = 110 + i * 26
                d.rectangle([36, y, 36 + random.randint(120, w - 90), y + 12], fill=(70, 74, 86))
            img.save(out_path, "PNG")
        except Exception:
            # 兜底：1x1 PNG
            out_path.write_bytes(
                bytes.fromhex(
                    "89504e470d0a1a0a0000000d494844520000000100000001080600000"
                    "01f15c4890000000d4944415478da63f8cfc0f01f0005fb02fe2f7e1"
                    "b1e0000000049454e44ae426082"
                )
            )


class _null:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *a):
        return False
