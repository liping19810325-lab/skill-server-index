"""补两张图：等审核时的「打断」、没有配工作台的行业包。"""
import asyncio, sys
from pathlib import Path
from playwright.async_api import async_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8102"
ROOT = Path(__file__).parent.parent / "data"
CHROME = "/usr/local/bin/chromium"


async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path=CHROME, args=["--no-sandbox", "--disable-dev-shm-usage"])
        pg = await b.new_page(viewport={"width": 1600, "height": 900})
        await pg.goto(BASE + "/dashboard", wait_until="load")
        await pg.wait_for_timeout(2200)
        await pg.click('.stn[data-stn="review"]')
        await pg.wait_for_timeout(1500)
        await pg.screenshot(path=str(ROOT / "console-review-hold.png"))
        print("  ✓ console-review-hold")
        await pg.keyboard.press("Escape")
        await pg.wait_for_timeout(400)
        await pg.select_option("#flowPackSel", "apparel")
        await pg.wait_for_timeout(900)
        await pg.screenshot(path=str(ROOT / "console-noapps.png"))
        print("  ✓ console-noapps")
        await b.close()


asyncio.run(main())
