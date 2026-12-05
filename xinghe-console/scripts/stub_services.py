#!/usr/bin/env python3
"""本地联调桩服务：一个端口同时扮演 Strata/llama-server、ComfyUI、TTS。

用途：在没有真机（或真机还没开）的时候，先把「底座 → 模型 → 生图 → 配音」整条链路跑通。
真机就绪后，把总控台「参数设置」里的地址改成真端口即可，代码一行不用动。

启动：
    python3 scripts/stub_services.py --port 8000

协议覆盖：
    POST /v1/chat/completions      OpenAI 兼容（llama-server / Strata / vLLM 同一套）
    GET  /v1/models                模型列表
    POST /v1/audio/speech          OpenAI 兼容 TTS（Piper / AllTalk 同一套）
    POST /prompt                   ComfyUI 提交工作流
    GET  /history/<prompt_id>      ComfyUI 查询结果
    GET  /view?filename=...        ComfyUI 取图
    GET  /system_stats             ComfyUI 健康检查
"""
from __future__ import annotations

import argparse
import io
import json
import struct
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

SCRIPT = {
    "title": "青瓷复仇（桩服务）",
    "style": "国风工笔重彩，冷青色主调，电影级光影，精致五官，细腻衣纹",
    "shots": [
        {"id": i + 1, "shot_type": t, "visual": v, "line": l, "duration": 3}
        for i, (t, v, l) in enumerate([
            ("全景", "雨夜青石长街，素白衣女子撑伞立在灯笼下，背影孤绝", "这座城，欠我一条命。"),
            ("特写", "女子抬眼，雨水顺睫毛滑落，眼底一片寒潭", "七年了，我回来了。"),
            ("中景", "厅堂之上，锦衣男子端坐主位，手中茶盏停在半空", "你是谁家的姑娘？"),
            ("过肩", "女子将一枚碎裂的青瓷片放在案上，指尖压在裂纹处", "这块瓷，你认得吧。"),
            ("近景", "男子脸色骤变，茶盏跌落，碎在地砖上溅起水花", "不可能……那件事没人活着。"),
            ("特写", "女子唇角微扬，烛火在她瞳孔里跳动", "现在，有了。"),
            ("中景", "门外雨幕中，黑衣人影一字排开，刀锋泛冷光", "一个都别放走。"),
            ("全景", "长街尽头，女子转身没入雨里，伞面血迹晕开", "这才刚开始。"),
        ])
    ],
}

# ComfyUI 取图：用标准库现画一张带渐变和格线的 PNG，肉眼能看出"出了张图"
PNG_64 = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000040000000400806000000aa6971de000000"
    "1949444154789c63fcffff3f0313301a05230b8c92c028309a0000d0e2018b7d1f7a5a00"
    "00000049454e44ae426082"
)


def make_png(width: int = 640, height: int = 640, seed: int = 0) -> bytes:
    """纯标准库生成一张渐变+格线占位图（不依赖 PIL）。"""
    import struct
    import zlib

    palettes = [
        ((18, 46, 60), (86, 208, 190)),
        ((46, 28, 52), (214, 128, 190)),
        ((38, 40, 22), (196, 190, 96)),
        ((22, 34, 58), (110, 158, 236)),
    ]
    c0, c1 = palettes[seed % len(palettes)]
    rows = []
    for y in range(height):
        row = bytearray([0])  # filter type 0
        for x in range(width):
            t = (x / max(1, width - 1) * 0.6 + y / max(1, height - 1) * 0.4)
            r = int(c0[0] + (c1[0] - c0[0]) * t)
            g = int(c0[1] + (c1[1] - c0[1]) * t)
            b = int(c0[2] + (c1[2] - c0[2]) * t)
            if (x // 60 + y // 60) % 2 == 0:  # 棋盘格，看着像画面分区
                r = min(255, r + 12)
                g = min(255, g + 12)
                b = min(255, b + 12)
            if abs(x - y) < 3 or abs((width - x) - y) < 3:  # 对角线，方便确认没缩放错
                r = g = b = min(255, r + 60)
            row += bytes((r, g, b))
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def wav_bytes(seconds: float = 0.8, rate: int = 22050) -> bytes:
    frames = int(rate * seconds)
    data = b"\x00\x00" * frames
    buf = io.BytesIO()
    buf.write(b"RIFF")
    buf.write(struct.pack("<I", 36 + len(data)))
    buf.write(b"WAVEfmt ")
    buf.write(struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16))
    buf.write(b"data")
    buf.write(struct.pack("<I", len(data)))
    buf.write(data)
    return buf.getvalue()


PROMPTS: dict[str, float] = {}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 静一点
        line = str(fmt % args) if args else str(fmt)
        if "system_stats" in line or "/health" in line:
            return
        print("  ·", line)

    # ---------- 工具 ----------
    def _json(self, obj, code: int = 200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _bytes(self, data: bytes, ctype: str = "application/octet-stream"):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            return json.loads(raw or b"{}")
        except Exception:
            return {}

    # ---------- 路由 ----------
    def do_GET(self):
        u = urlparse(self.path)
        p = u.path
        q = parse_qs(u.query)
        if p in ("/v1/models", "/models"):
            return self._json({"object": "list", "data": [
                {"id": "strata-local", "object": "model", "owned_by": "strata"}]})
        if p.startswith("/history/"):
            pid = p.rsplit("/", 1)[-1]
            if pid not in PROMPTS:
                return self._json({})
            return self._json({pid: {
                "status": {"status_str": "success", "completed": True},
                "outputs": {"9": {"images": [{"filename": f"{pid}.png", "subfolder": "", "type": "output"}]}},
            }})
        if p == "/view":
            fn = (q.get("filename", [""])[0]) or ""
            seed = 0
            for part in fn.replace(".", "_").split("_"):
                if part.isdigit():
                    seed = int(part)
                    break
            try:
                img = make_png(640, 640, seed)
            except Exception:
                img = PNG_64
            return self._bytes(img, "image/png")
        if p == "/system_stats":
            return self._json({"system": {"os": "stub", "python_version": "3.12"},
                               "devices": [{"name": "stub-gpu", "vram_total": 12 * 1024 ** 3}]})
        if p in ("/health", "/"):
            return self._json({"ok": True, "service": "xinghe-stub"})
        return self._json({"error": "not found", "path": p}, 404)

    def do_POST(self):
        p = urlparse(self.path).path
        raw = self._body()  # 先把请求体吃干净，否则 keep-alive 连接会把残包当成下一个请求
        if p in ("/v1/chat/completions", "/chat/completions"):
            body = raw
            n = 6
            try:  # 提示词里写「最多 N 个镜头」，桩服务照着给
                import re
                m = re.search(r"(\d+)\s*个?镜头", json.dumps(body, ensure_ascii=False))
                if m:
                    n = max(1, min(12, int(m.group(1))))
            except Exception:
                pass
            script = dict(SCRIPT)
            script["shots"] = SCRIPT["shots"][:n]
            time.sleep(0.2)
            return self._json({
                "id": f"chatcmpl-{uuid.uuid4().hex[:10]}",
                "object": "chat.completion",
                "model": body.get("model") or "strata-local",
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": json.dumps(script, ensure_ascii=False)},
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": 800, "completion_tokens": 600, "total_tokens": 1400},
            })
        if p in ("/v1/audio/speech", "/audio/speech"):
            return self._bytes(wav_bytes(), "audio/wav")
        if p == "/prompt":
            pid = uuid.uuid4().hex
            PROMPTS[pid] = time.time()
            time.sleep(0.15)
            return self._json({"prompt_id": pid, "number": len(PROMPTS), "node_errors": {}})
        return self._json({"error": "not found", "path": p}, 404)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--host", default="127.0.0.1")
    a = ap.parse_args()
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    print(f"桩服务已起：http://{a.host}:{a.port}")
    print("  LLM  → /v1/chat/completions   （Strata / llama-server 同协议）")
    print("  生图 → /prompt /history /view （ComfyUI 同协议）")
    print("  配音 → /v1/audio/speech       （Piper / AllTalk 同协议）")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")


if __name__ == "__main__":
    main()
