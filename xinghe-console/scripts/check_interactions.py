"""交互自检：预设浮窗保存、切包隐藏工作台、等待审核时出现打断。"""
import asyncio, json, sys, urllib.request
from pathlib import Path
from playwright.async_api import async_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8102"
ROOT = Path(__file__).parent.parent / "data"
CHROME = "/usr/local/bin/chromium"


def api(path, data=None, method=None):
    req = urllib.request.Request(BASE + path, method=method or ("POST" if data else "GET"))
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, body, timeout=20) as r:
        return json.loads(r.read().decode())


async def main():
    # 造一单等人工审核的，用来看「打断」
    rid = api("/runs", {"pack_id": "manju", "prompt": "青瓷复仇短剧，冷青色国风，雨夜长街",
                        "options": {"max_shots": 3, "human_review": True}, "tenant_id": "manflow"})["run_id"]
    print("waiting run", rid)
    await asyncio.sleep(9)

    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox", "--disable-dev-shm-usage"])
        pg = await b.new_page(viewport={"width": 1600, "height": 900})
        errs = []
        pg.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
        await pg.goto(BASE + "/dashboard", wait_until="load")
        await pg.wait_for_timeout(2000)

        # 1) 预设浮窗里保存一套，看列表是否出现
        await pg.click("#srcBtn")
        await pg.wait_for_timeout(900)
        await pg.click('#srcTabs .mTab:nth-child(2)')
        await pg.wait_for_timeout(400)
        await pg.click("#srcNew")
        await pg.wait_for_timeout(300)
        await pg.fill("#pnName", "客户机房 A")
        await pg.fill("#pnNote", "华东客户，反代出公网")
        await pg.fill("#pnLlm", "https://a.manflows.cn/v1")
        await pg.fill("#pnModel", "qwen3-32b")
        await pg.fill("#pnComfy", "https://comfy-a.manflows.cn")
        await pg.fill("#pnTts", "https://tts-a.manflows.cn")
        await pg.fill("#pnVoice", "zh_female_shuangkuai")
        await pg.click("#pnSave")
        await pg.wait_for_timeout(1200)
        n = await pg.locator("#srcBody .pItem").count()
        txt = await pg.inner_text("#srcBody")
        print("preset items:", n, "| has 客户机房 A:", "客户机房 A" in txt)
        await pg.screenshot(path=str(ROOT / "console-preset-saved.png"))

        # 2) 用它
        await pg.locator("#srcBody .pItem").nth(1).click()
        await pg.click("#srcApply")
        await pg.wait_for_timeout(1400)
        cfg = api("/config")
        print("applied source:", cfg["app"]["compute_source"], "preset:", cfg["compute_preset"],
              "llm:", cfg["connectors"]["llm"]["base_url"])
        await pg.screenshot(path=str(ROOT / "console-flow.png"))

        # 3) 切到没有工作台的包，顶栏按钮应消失
        await pg.select_option("#flowPackSel", "apparel")
        await pg.wait_for_timeout(800)
        apps_vis = await pg.locator("#appsBar button").count()
        print("apps buttons on apparel:", apps_vis)
        await pg.screenshot(path=str(ROOT / "console-noapps.png"))
        await pg.select_option("#flowPackSel", "manju")
        await pg.wait_for_timeout(800)
        print("apps buttons on manju:", await pg.locator("#appsBar button").count())

        # 4) 等审核的那单：工位上应有「打断」
        await pg.click('.stn[data-stn="review"]')
        await pg.wait_for_timeout(1400)
        foot = await pg.inner_text("#stnFoot")
        print("foot(running/waiting):", foot.replace("\n", " | "))
        await pg.screenshot(path=str(ROOT / "console-review-hold.png"))
        print("console errors:", errs[:3])
        await b.close()


asyncio.run(main())
