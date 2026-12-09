"""Click every lab and variant of the built site at 1366 and 360 px; report JS errors and overflow.

Run after `kedi-course build`: `.venv/bin/python tests/browser_smoke.py` (needs `playwright install chromium-headless-shell`).
"""
import asyncio, sys
from pathlib import Path
from playwright.async_api import async_playwright
SITE = Path("site").resolve()
async def drive(page, url, width):
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    await page.goto(url)
    labs = page.locator("section.lab[id^='lab-']")
    n = await labs.count()
    variants = 0
    for i in range(n):
        lab = labs.nth(i)
        if not await lab.is_visible():
            await page.locator("details.more > summary").first.click()
        await lab.get_by_role("button", name="Skip and show me").click()
        chips = lab.locator(".chip[data-id]")
        for k in range(await chips.count()):
            await chips.nth(k).click()
            guess = lab.get_by_role("button", name="A different result")
            if await guess.count():
                await guess.click()
            variants += 1
            if not await lab.locator(".change-note .verdict").count():
                errors.append(f"lab {i} chip {k}: no verdict")
    rev = page.locator("section[aria-labelledby='reverse-title'] .choice")
    if await rev.count():
        await rev.first.click()
    overflow = await page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
    return n, variants, overflow, errors
async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch()
        for width in (1366, 360):
            for d in sorted(SITE.glob("L*/index.html"), key=lambda x: int(x.parent.name[1:])):
                page = await b.new_page(viewport={"width": width, "height": 900})
                n, v, over, errs = await drive(page, d.as_uri(), width)
                print(f"{width} {d.parent.name}: labs={n} variants={v} overflow={over}px errors={errs[:2]}")
                await page.close()
        await b.close()
asyncio.run(main())
