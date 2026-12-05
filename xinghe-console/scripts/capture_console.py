"""总控台截图脚本（开发自检用）。

    .venv/bin/python scripts/capture_console.py            # 默认 http://127.0.0.1:8100
    .venv/bin/python scripts/capture_console.py http://127.0.0.1:8102

依次拍：工位矩阵 → 人工审核工位 → 出图工位 → 配音工位 → 内嵌创作台 → 内嵌导演画布 → 参数面板。
依赖：playwright + 本机 chromium（executable_path 按需改）。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from playwright.async_api import async_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8100"
ROOT = Path(__file__).parent.parent / "data"
CHROME = "/usr/local/bin/chromium"


async def main() -> None:
    async with async_playwright() as p:
        b = await p.chromium.launch(
            executable_path=CHROME, args=["--no-sandbox", "--disable-dev-shm-usage"]
        )
        pg = await b.new_page(viewport={"width": 1600, "height": 900})

        async def shot(name: str) -> None:
            await pg.screenshot(path=str(ROOT / f"{name}.png"))
            print("  ✓", name)

        await pg.goto(BASE + "/dashboard", wait_until="load")
        await pg.wait_for_timeout(1600)
        await pg.select_option("#flowPackSel", "manju")
        await pg.wait_for_timeout(1500)
        await shot("console-flow")

        async def open_stn(sid: str) -> None:
            await pg.keyboard.press("Escape")
            await pg.wait_for_timeout(250)
            await pg.click(f'.stn[data-stn="{sid}"]')
            await pg.wait_for_timeout(1400)

        for sid, name in (("review", "console-station"), ("render", "console-render"),
                          ("voice", "console-voice")):
            try:
                await open_stn(sid)
                await shot(name)
            except Exception as e:
                print(f"  {sid}: {e}")

        try:
            await pg.click('#stnFoot button[data-act="app"][data-url*="index.html"]')
            await pg.wait_for_timeout(3200)
            await shot("console-creative")
        except Exception as e:
            print("  创作台:", e)
        await pg.click("#frameClose")
        await pg.wait_for_timeout(600)

        try:
            if not await pg.locator("#stnDw").evaluate("e=>e.classList.contains('on')"):
                await open_stn("video_prompt")
            await pg.click('#stnFoot button[data-act="app"][data-url*="canvas.html"]')
            await pg.wait_for_timeout(7000)
            await shot("console-canvas")
        except Exception as e:
            print("  画布:", e)
        await pg.click("#frameClose")
        await pg.wait_for_timeout(500)

        # ---- 算力来源浮窗：三档 + 已存预设 ----
        try:
            await pg.keyboard.press("Escape")
            await pg.wait_for_timeout(300)
            await pg.click("#srcBtn")
            await pg.wait_for_timeout(1200)
            await shot("console-sources")
            await pg.click('#srcTabs .mTab:nth-child(2)')
            await pg.wait_for_timeout(600)
            await pg.click("#srcNew")
            await pg.wait_for_timeout(500)
            await pg.fill("#pnName", "客户机房 A")
            await pg.fill("#pnNote", "华东客户，反代出公网")
            await pg.fill("#pnLlm", "https://a.manflows.cn/v1")
            await pg.fill("#pnModel", "qwen3-32b")
            await pg.fill("#pnComfy", "https://comfy-a.manflows.cn")
            await pg.fill("#pnTts", "https://tts-a.manflows.cn")
            await pg.fill("#pnVoice", "zh_female_shuangkuai")
            await pg.wait_for_timeout(400)
            await shot("console-preset")
            await pg.click("#srcClose")
            await pg.wait_for_timeout(500)
        except Exception as e:
            print("  算力浮窗:", e)

        # ---- 基座后台：运行与并发 / 连接器 ----
        try:
            await pg.click("#gearBtn")
            await pg.wait_for_timeout(900)
            await pg.click("#dwTest")
            await pg.wait_for_timeout(2200)
            await shot("console-config")
            await pg.click('#cfgTabs .mTab[data-tab="conn"]')
            await pg.wait_for_timeout(500)
            await shot("console-conn")
            await pg.click('#cfgTabs .mTab[data-tab="source"]')
            await pg.wait_for_timeout(500)
            await shot("console-source-tab")
            await pg.click("#dwClose")
            await pg.wait_for_timeout(400)
        except Exception as e:
            print("  基座后台:", e)

        # ---- 工位底部：打断 / 重做 ----
        try:
            await open_stn("render")
            await shot("console-station-actions")
        except Exception as e:
            print("  工位按钮:", e)

        await b.close()
        print("完成，图在", ROOT)


asyncio.run(main())
