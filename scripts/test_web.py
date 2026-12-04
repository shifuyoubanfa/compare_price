"""Exercise the running demo from a browser. Requires requirements-collector.txt and Chromium."""
import argparse
import asyncio
from pathlib import Path

from playwright.async_api import async_playwright, expect


async def verify(browser, base_url, viewport):
    page = await browser.new_page(viewport=viewport)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    await page.goto(base_url, wait_until="domcontentloaded")
    await page.get_by_role("link", name="搜索商品，如 MacBook").click()
    search = page.get_by_role("searchbox")
    await expect(search).to_be_focused()
    await search.fill("MacBook")
    await search.press("Enter")
    await expect(page.locator(".series-card")).to_have_count(2)
    await expect(page.locator(".quote")).to_have_count(0)
    await page.locator(".series-card").filter(has_text="MacBook Air").click()

    async def choose(dimension, value):
        await page.locator(f'button[data-dimension="{dimension}"][data-value="{value}"]').click()

    await choose("size", "13 英寸")
    await choose("chip", "M4")
    await choose("memory", "16GB")
    await expect(page.locator(".quote")).to_have_count(0)
    await choose("storage", "256GB")
    await expect(page.locator(".quote")).to_contain_text("6,299")

    # Delay an older observation while a new selection completes.
    await choose("storage", "512GB")
    await expect(page.locator(".quote")).to_contain_text("7,099")
    slow_started = asyncio.Event()
    unblock = asyncio.Event()

    async def delayed(route):
        response = await route.fetch()
        slow_started.set()
        await unblock.wait()
        await route.fulfill(response=response)

    url_glob = "**/api/variants/*256*/offers"
    await page.route(url_glob, delayed)
    await choose("storage", "256GB")
    await asyncio.wait_for(slow_started.wait(), 6)
    await choose("storage", "512GB")
    await expect(page.locator(".quote")).to_contain_text("7,099")
    unblock.set()
    await page.unroute_all(behavior="wait")
    await expect(page.locator(".quote")).to_contain_text("7,099")

    await page.get_by_role("button", name="去京东购买").click()
    await page.get_by_role("button", name="取消").click()
    await expect(page.locator(".quote")).to_contain_text("7,099")
    await page.get_by_role("button", name="去京东购买").click()
    await page.get_by_role("button", name="打开商品页", exact=True).click()
    await expect(page.locator(".merchant-card")).to_contain_text("演示商品页")
    await expect(page.locator(".merchant-card")).to_contain_text("512GB")
    await expect(page.locator(".merchant-card")).to_contain_text("京东五星电器旗舰店")
    await page.go_back()
    await expect(page.locator(".quote")).to_contain_text("7,099")
    await page.locator("summary").click()
    await page.locator(".alt-line").first.click()
    await page.get_by_role("button", name="打开商品页", exact=True).click()
    await expect(page.locator(".merchant-card")).to_contain_text("7,399")
    await page.go_back()

    async def expired(route):
        await route.fulfill(status=409, json={"error": "报价已变更"})

    await page.route("**/api/offers/*/destination?*", expired)
    await page.get_by_role("button", name="去京东购买").click()
    await page.get_by_role("button", name="打开商品页", exact=True).click()
    await expect(page.locator(".alert")).to_contain_text("报价已变更")
    await expect(page.locator(".quote")).to_contain_text("7,099")
    await page.unroute_all(behavior="wait")

    await page.goto(base_url + "/#series?q=unmatchedsearch")
    await expect(page.locator(".status-box")).to_contain_text("没有找到")
    assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors, errors
    await page.close()


async def verify_live_contract(browser, base_url):
    """Exercise states unavailable in the demo seed using intercepted local responses."""
    page = await browser.new_page(viewport={"width": 390, "height": 844})
    series = {"id": "air", "name": "MacBook Air", "image": "air", "color": "", "note": ""}
    first = {"id": "v1", "attrs": {"size": "13 英寸", "chip": "M4", "memory": "16GB", "storage": "256GB"},
             "color": "天蓝色", "details": "8 核图形处理器"}
    second = dict(first, id="v2", color="银色", details="10 核图形处理器")
    offer = {"id": 123, "price_fen": 630050, "platform": "jd", "shop": "测试店铺",
             "version": 8, "observed_at": "2026-04-21T12:00:00+08:00"}
    target = "https://item.jd.com/123.html"

    async def route_api(route):
        url = route.request.url
        if "/destination" in url:
            body = {"kind": "external", "url": target, "offer": offer, "variant": second, "series": series}
        elif "/variants/v1/" in url:
            body = {"variant": first, "items": [], "empty_scope": "variant"}
        elif "/variants/v2/" in url:
            body = {"variant": second, "items": [offer]}
        else:
            body = {"series": series, "items": [first, second]}
        await route.fulfill(json={"mode": "live", **body})

    await page.route("**/api/**", route_api)
    await page.route(target, lambda route: route.fulfill(content_type="text/plain", body="已打开测试商品"))
    await page.goto(base_url + "/#config?series=air&q=MacBook")
    await expect(page.locator(".await")).to_contain_text("选好配置")
    await expect(page.locator(".quote")).to_have_count(0)
    await page.get_by_role("button", name="天蓝色 · 8 核图形处理器").click()
    await expect(page.locator("#quotePanel")).to_contain_text("这套配置暂无已核实的店铺报价")
    await expect(page.locator("#quotePanel button")).to_have_count(0)
    await page.get_by_role("button", name="银色 · 10 核图形处理器").click()
    await expect(page.locator(".quote")).to_contain_text("6,300.50")
    await expect(page.locator(".quote")).to_contain_text("列表展示价")
    await expect(page.locator("#mode")).to_be_hidden()
    await page.get_by_role("button", name="去京东购买").click()
    await expect(page.locator("#dialog-note")).to_contain_text("默认规格")
    await page.get_by_role("button", name="打开商品页", exact=True).click()
    await page.wait_for_url(target)
    await page.close()


async def main():
    parser = argparse.ArgumentParser(description="验证本地网页与演示 API 的交互")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--browser-executable", type=Path)
    args = parser.parse_args()
    async with async_playwright() as driver:
        browser = await driver.chromium.launch(executable_path=args.browser_executable)
        try:
            for viewport in [{"width": 1280, "height": 820}, {"width": 390, "height": 844}]:
                await verify(browser, args.url.rstrip("/"), viewport)
                print(f"{viewport['width']}×{viewport['height']} 流程与错误状态通过")
            await verify_live_contract(browser, args.url.rstrip("/"))
            print("同规格可选版本、无报价与确认后外链通过")
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
